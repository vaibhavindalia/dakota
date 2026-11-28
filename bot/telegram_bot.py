"""
Dakota — Telegram Tip Intake Bot
=================================

Two intake paths:

1. Direct/private message
2. Automatic Telegram channel post

Current phase:
Telegram channel
    -> receive post
    -> privacy scrub
    -> parse
    -> investigation record

The investigation/evidence pipeline will be connected later.

IMPORTANT:
The bot only receives channel posts from channels that Telegram
makes available to the bot. It does not scrape arbitrary Telegram.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# Project path
# --------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


# --------------------------------------------------------------------------
# Dakota intake
# --------------------------------------------------------------------------

from src.connectors.config import telegram_bot_token
from src.intake.tip_intake import (
    intake_tip,
    load_records,
)
from src.security.config_guard import is_telegram_enabled, load_project_env
from src.security.redaction import install_log_redaction, redact_secrets

load_project_env()
install_log_redaction()


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("dakota.bot")


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def _active_bot_token() -> str:
    return telegram_bot_token()


def _allowed_user_ids() -> set[int]:
    raw = os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "").strip()
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.lstrip("-").isdigit():
            ids.add(int(cleaned))
    return ids


async def _enforce_user_auth(update: Update) -> bool:
    allowed = _allowed_user_ids()
    if not allowed:
        return True
    user = update.effective_user
    if user is not None and user.id in allowed:
        return True
    if update.effective_message is not None:
        await update.effective_message.reply_text("Unauthorized Telegram user.")
    return False


MIN_TIP_LENGTH = 12


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------

WELCOME = (
    "*Dakota*\n\n"
    "Forward or paste a stock tip here and Dakota will "
    "create an investigation record.\n\n"
    "Dakota can also receive new posts automatically "
    "from monitored Telegram channels."
)

DISCLAIMER = (
    "_Dakota reports risk indicators only. "
    "Not investment advice, not an accusation of fraud._"
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _extract_message_text(
    message,
) -> str:

    if message is None:
        return ""

    return (
        message.text
        or message.caption
        or ""
    ).strip()


def _channel_name(
    message,
) -> str:

    if message is None:
        return "unknown"

    chat = message.chat

    if chat is None:
        return "unknown"

    if chat.title:
        return chat.title

    if chat.username:
        return f"@{chat.username}"

    return str(chat.id)


def _channel_id(
    message,
) -> int | None:

    if message is None:
        return None

    if message.chat is None:
        return None

    return message.chat.id


# --------------------------------------------------------------------------
# Intake
# --------------------------------------------------------------------------

async def process_tip(
    text: str,
    source: str,
    channel_name: str | None = None,
    channel_id: int | None = None,
) -> None:

    if len(text.strip()) < MIN_TIP_LENGTH:

        log.info(
            "ignored short message | source=%s | channel=%s",
            source,
            channel_name or "-",
        )

        return

    record = intake_tip(
        text,
        source=source,
    )

    log.info(
        "TIP RECEIVED | source=%s | channel=%s | channel_id=%s | "
        "investigation_id=%s | ticker=%s | target=%s | markers=%s",
        source,
        channel_name or "-",
        channel_id if channel_id is not None else "-",
        record.investigation_id,
        record.primary_ticker or "-",
        record.price_target
        if record.price_target is not None
        else "-",
        record.n_scam_markers,
    )


# --------------------------------------------------------------------------
# Direct/private Telegram messages
# --------------------------------------------------------------------------

async def on_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    if not await _enforce_user_auth(update):
        return

    message = update.effective_message

    if message is None:
        return

    text = _extract_message_text(
        message
    )

    if len(text) < MIN_TIP_LENGTH:

        await message.reply_text(
            "Forward me a stock tip and "
            "I'll create an investigation record."
        )

        return

    await process_tip(
        text=text,
        source="telegram",
    )

    await message.reply_text(
        "Tip received. Dakota created an "
        "investigation record.\n\n"
        + DISCLAIMER
    )


# --------------------------------------------------------------------------
# Automatic channel posts
# --------------------------------------------------------------------------

async def on_channel_post(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:

    message = update.channel_post

    if message is None:
        return

    text = _extract_message_text(
        message
    )

    channel_name = _channel_name(
        message
    )

    channel_id = _channel_id(
        message
    )

    log.info(
        "CHANNEL POST RECEIVED | channel=%s | channel_id=%s | "
        "message_id=%s",
        channel_name,
        channel_id,
        message.message_id,
    )

    if len(text) < MIN_TIP_LENGTH:

        log.info(
            "channel post ignored because it is too short | "
            "channel=%s | message_id=%s",
            channel_name,
            message.message_id,
        )

        return

    await process_tip(
        text=text,
        source="telegram",
        channel_name=channel_name,
        channel_id=channel_id,
    )


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

async def cmd_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:

    if update.message is None or not await _enforce_user_auth(update):
        return

    await update.message.reply_text(
        WELCOME
    )


async def cmd_help(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:

    if update.message is None or not await _enforce_user_auth(update):
        return

    await update.message.reply_text(
        (
            "Dakota currently accepts:\n\n"
            "1. stock tips sent directly to the bot\n"
            "2. automatic posts from Telegram channels "
            "available to the bot\n\n"
            "Each tip is scrubbed, parsed and stored as "
            "an investigation record.\n\n"
            + DISCLAIMER
        )
    )


async def cmd_recent(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:

    if update.message is None or not await _enforce_user_auth(update):
        return

    records = load_records(
        limit=10
    )

    if not records:

        await update.message.reply_text(
            "No tips received yet."
        )

        return

    lines = [
        "Recent Dakota tips:",
        "",
    ]

    for record in reversed(records):

        investigation_id = record.get(
            "investigation_id",
            "unknown",
        )

        ticker = record.get(
            "primary_ticker"
        ) or "unknown"

        source = record.get(
            "source",
            "unknown",
        )

        created_at = record.get(
            "created_at",
            "",
        )

        lines.append(
            f"{investigation_id} | "
            f"{ticker} | "
            f"{source} | "
            f"{created_at[:16]}"
        )

    await update.message.reply_text(
        "\n".join(lines)
    )


async def cmd_intel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    if update.message is None or not await _enforce_user_auth(update):
        return

    query = " ".join(context.args) if context.args else ""
    if not query:
        await update.message.reply_text(
            "Please provide a question, e.g.:\n"
            "/intel What are the key risk factors for VARANIUM?"
        )
        return

    await update.message.reply_text(
        f"🔍 Querying Dakota Intelligence Core for: \"{query}\"..."
    )

    try:
        from src.intelligence.engine import IntelligenceEngine
        from src.intelligence.models import IntelligenceQuery

        engine = IntelligenceEngine()
        answer = engine.process_query(
            IntelligenceQuery(query=query)
        )

        reply_parts = [
            "🧠 *DAKOTA INTELLIGENCE BRIEF*",
            f"*{answer.summary}*",
            "",
        ]

        if answer.findings:
            reply_parts.append("📋 *Key Findings:*")
            for f in answer.findings[:3]:
                reply_parts.append(f"• {f.claim}")
            reply_parts.append("")

        if answer.citations:
            reply_parts.append("🔗 *Sources:*")
            for c in answer.citations[:3]:
                reply_parts.append(f"• {c.label} {c.source_name}")
            reply_parts.append("")

        reply_parts.append(DISCLAIMER)
        await update.message.reply_text("\n".join(reply_parts), parse_mode="Markdown")
    except Exception as exc:
        safe_err = redact_secrets(str(exc))
        log.error("Telegram intel command error: %s", safe_err)
        await update.message.reply_text("Dakota Intelligence error. Please retry shortly.")


async def cmd_report(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    if update.message is None or not await _enforce_user_auth(update):
        return

    ticker = (context.args[0] if context.args else "").upper().strip()
    if not ticker:
        await update.message.reply_text(
            "Please specify a ticker, e.g.:\n/report VARANIUM"
        )
        return

    await update.message.reply_text(
        f"📊 Generating Dakota Intelligence Brief for {ticker}..."
    )

    try:
        from src.intelligence.reporter import ReportGenerator
        gen = ReportGenerator()
        rep = gen.generate_report(ticker=ticker)

        parts = [
            f"📄 *{rep.title}*",
            f"ID: `{rep.id}` | {rep.generated_at[:10]}",
            "",
            f"*{rep.executive_summary}*",
            "",
            "🔍 *Key Findings:*",
        ]
        for f in rep.key_findings[:3]:
            parts.append(f"• {f.claim}")

        parts.append("")
        parts.append(DISCLAIMER)
        await update.message.reply_text("\n".join(parts), parse_mode="Markdown")
    except Exception as exc:
        safe_err = redact_secrets(str(exc))
        log.error("Telegram report command error: %s", safe_err)
        await update.message.reply_text("Report generation failed safely.")


async def cmd_status(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    if update.message is None or not await _enforce_user_auth(update):
        return

    try:
        from src.connectors.config import public_status
        from src.intelligence.provider import get_ai_provider

        conn_status = public_status()
        prov_status = get_ai_provider().get_status()

        parts = [
            "⚡ *DAKOTA SYSTEM & INTELLIGENCE HEALTH*",
            f"• AI Provider: `{prov_status.get('provider')}` ({prov_status.get('status')})",
            f"• X / DDGS: `{conn_status.get('x')}`",
            f"• Reddit: `{conn_status.get('reddit')}`",
            f"• Instagram: `{conn_status.get('instagram')}`",
            f"• News RSS: `{conn_status.get('news')}`",
            "",
            "Status normal. Intelligence Core online.",
        ]
        await update.message.reply_text("\n".join(parts), parse_mode="Markdown")
    except Exception as exc:
        await update.message.reply_text(f"Status check error: {redact_secrets(str(exc))}")


# --------------------------------------------------------------------------
# Error handler
# --------------------------------------------------------------------------

async def on_error(
    update: object,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:

    log.error(
        "handler error",
        exc_info=context.error,
    )


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main() -> None:
    load_project_env()
    if not is_telegram_enabled():
        log.info("Telegram bot is disabled by default (TELEGRAM_ENABLED=false). Skipping startup.")
        return

    token = _active_bot_token()
    if not token:
        print("TELEGRAM_BOT_TOKEN / DAKOTA_BOT_TOKEN is not set.")
        raise SystemExit(1)

    app = (
        Application
        .builder()
        .token(token)
        .build()
    )

    # Commands
    app.add_handler(
        CommandHandler(
            "start",
            cmd_start,
        )
    )

    app.add_handler(
        CommandHandler(
            "help",
            cmd_help,
        )
    )

    app.add_handler(
        CommandHandler(
            "recent",
            cmd_recent,
        )
    )

    app.add_handler(
        CommandHandler(
            "intel",
            cmd_intel,
        )
    )

    app.add_handler(
        CommandHandler(
            "ask",
            cmd_intel,
        )
    )

    app.add_handler(
        CommandHandler(
            "report",
            cmd_report,
        )
    )

    app.add_handler(
        CommandHandler(
            "status",
            cmd_status,
        )
    )

    # Direct/private messages
    app.add_handler(
        MessageHandler(
            filters.TEXT
            & ~filters.COMMAND,
            on_message,
        )
    )

    # Automatic Telegram channel posts
    app.add_handler(
        MessageHandler(
            filters.UpdateType.CHANNEL_POST,
            on_channel_post,
        )
    )

    app.add_error_handler(
        on_error
    )

    log.info(
        "Dakota Telegram collector starting..."
    )

    log.info(
        "Waiting for direct messages and channel posts."
    )

    app.run_polling(
        allowed_updates=[
            "message",
            "channel_post",
        ]
    )


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

if __name__ == "__main__":
    main()