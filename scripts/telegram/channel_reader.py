"""Dakota Telegram public-channel investigation reader."""
from __future__ import annotations

import logging
import os
import sys
from datetime import timezone
from pathlib import Path
from typing import Any

from telethon import TelegramClient, events

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json

from src.campaign.analyzer import analyze_tip_coordination
from src.campaign.store import TipStore
from src.classification.local_classifier import classify_message
from src.intake.live_store import save_live_investigation
from src.intake.tip_intake import intake_tip
from src.investigation.impact_mapper import map_impact
from src.investigation.universal_investigator import investigate_message
from src.security.config_guard import is_telegram_enabled, load_project_env
from src.security.redaction import install_log_redaction, redact_secrets

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
install_log_redaction()
log = logging.getLogger("dakota.telegram_reader")

load_project_env()

SESSION_PATH = ROOT / "data" / "telegram" / "dakota_reader"
DEFAULT_MONITORED_CHANNELS = [
    "markemahakelpredictions",
    "Market_Mahakal_predections",
    -1004330449525,
    "Stock_Burner_Offixal",
    "Growx_intraday_groww",
    "NIFTY50STOCKSSEBI",
    "Mystocksin",
    "MINISH_FAST",
    "mastertrustresearch",
]
client: TelegramClient | None = None


def _get_monitored_channels() -> list[str | int]:
    raw = os.environ.get("TELEGRAM_CHANNELS", "").strip()
    if not raw:
        return list(DEFAULT_MONITORED_CHANNELS)
    channels: list[str | int] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            channels.append(int(cleaned))
        except ValueError:
            channels.append(cleaned)
    return channels or list(DEFAULT_MONITORED_CHANNELS)


def _create_client() -> TelegramClient:
    load_project_env()
    api_id_raw = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id_raw:
        raise SystemExit("TELEGRAM_API_ID is not set.")
    if not api_hash:
        raise SystemExit("TELEGRAM_API_HASH is not set.")
    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise SystemExit("TELEGRAM_API_ID must be a number.") from exc

    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    return TelegramClient(str(SESSION_PATH), api_id, api_hash)


def _risk_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if getattr(value, "tzinfo", None) is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.isoformat(timespec="seconds") + "Z"
    except Exception:
        return None


def _source_label(username: str | None) -> str:
    return f"telegram:{username}" if username else "telegram"


async def process_channel_message(message: Any, chat: Any) -> None:
    text = (getattr(message, "raw_text", None) or getattr(message, "message", None) or "").strip()
    if not text:
        return

    channel_name = getattr(chat, "title", None) or getattr(chat, "username", None) or str(getattr(chat, "id", "unknown"))
    channel_username = getattr(chat, "username", None)
    channel_id = getattr(chat, "id", None)

    msg_id = f"{channel_id}_{message.id}"
    dedup_path = ROOT / "data" / "telegram" / "processed_messages.json"
    dedup_path.parent.mkdir(parents=True, exist_ok=True)

    processed = set()
    if dedup_path.exists():
        try:
            with open(dedup_path, "r", encoding="utf-8") as f:
                processed = set(json.load(f))
        except Exception:
            pass

    if msg_id in processed:
        return

    processed.add(msg_id)
    with open(dedup_path, "w", encoding="utf-8") as f:
        json.dump(list(processed), f)

    log.info(
        "TELEGRAM POST | channel=%s | username=%s | id=%s | message_id=%s",
        channel_name,
        f"@{channel_username}" if channel_username else "-",
        channel_id or "-",
        message.id,
    )

    record = intake_tip(text, source="telegram")
    risk_timestamp = _risk_timestamp(message.date)

    classification = classify_message(text)

    # Cross-sync ticker resolution between intake and classifier
    if not record.primary_ticker and classification.get("tickers"):
        record.primary_ticker = classification["tickers"][0]
        if not record.tickers:
            record.tickers = list(classification["tickers"])
    elif record.primary_ticker and not classification.get("tickers"):
        classification["tickers"] = [record.primary_ticker]

    log.info(
        "INTAKE | investigation_id=%s | ticker=%s | target=%s | markers=%s",
        record.investigation_id,
        record.primary_ticker or "-",
        record.price_target if record.price_target is not None else "-",
        record.n_scam_markers,
    )

    impact = map_impact(text, classification)

    log.info(
        "CLASSIFICATION | type=%s | domain=%s | topic=%s | tickers=%s | confidence=%s",
        classification.get("message_type") or classification.get("type") or "-",
        classification.get("market_domain") or classification.get("domain") or "-",
        classification.get("topic") or "-",
        classification.get("tickers") or "-",
        classification.get("confidence") or "-",
    )

    log.info(
        "IMPACT | status=%s | domain=%s | entity=%s | targets=%s",
        impact.get("status") or "-",
        impact.get("domain") or "-",
        impact.get("entity") or "-",
        impact.get("investigation_targets") or "-",
    )

    investigation = investigate_message(
        text,
        classification,
        data_root=str(ROOT / "data" / "raw"),
        source_label=_source_label(channel_username),
        timestamp=risk_timestamp,
    )

    campaign = None
    if record.primary_ticker:
        store = TipStore(str(ROOT / "data" / "dakota.db"))
        store.add(record.primary_ticker, text, _source_label(channel_username))
        campaign = analyze_tip_coordination(
            store, record.primary_ticker, text, _source_label(channel_username)
        )

    # Store only derived data — never raw Telegram text.
    live = {
        "investigation_id": record.investigation_id,
        "captured_at": record.created_at,
        "channel": channel_name,
        "channel_username": f"@{channel_username}" if channel_username else None,
        "channel_id": channel_id,
        "message_id": message.id,
        "telegram_timestamp": risk_timestamp,
        "ticker": record.primary_ticker,
        "tickers": record.tickers,
        "price_target": record.price_target,
        "urgency": record.urgency,
        "n_scam_markers": record.n_scam_markers,
        "markers_found": record.markers_found,
        "fingerprint": record.fingerprint,
        "classification": classification,
        "impact": impact,
        "investigation": investigation,
        "campaign": campaign,
        "status": investigation.get("status") or impact.get("status") or "classified",
        "risk": investigation.get("risk"),
        "disclaimer": investigation.get("disclaimer") or "Dakota reports risk indicators only. Not investment advice.",
    }
    save_live_investigation(live)

    risk = investigation.get("risk") or {}
    status_display = live["status"]
    if status_display == "classified_non_financial":
        status_display = "skipped_noise_or_spam"
    log.info(
        "INVESTIGATION COMPLETE | status=%s | entity=%s | score=%s | band=%s",
        status_display,
        impact.get("entity") or record.primary_ticker or "-",
        risk.get("score", "-"),
        risk.get("band", "-"),
    )


async def on_new_message(event) -> None:
    message = event.message
    if message is None or not getattr(message, "post", False):
        return

    chat = await event.get_chat()
    await process_channel_message(message, chat)


async def main() -> None:
    global client
    if not is_telegram_enabled():
        log.info("Telegram integration is disabled (TELEGRAM_ENABLED=false). Exiting cleanly.")
        return

    client = _create_client()
    monitored_channels = _get_monitored_channels()
    client.add_event_handler(on_new_message, events.NewMessage(chats=monitored_channels))

    log.info("Starting Dakota Telegram investigation collector...")
    log.info("Monitoring %d Telegram channels", len(monitored_channels))
    await client.start()
    me = await client.get_me()
    log.info(
        "Telegram account connected | username=%s | id=%s",
        f"@{getattr(me, 'username', '')}" if getattr(me, "username", None) else "-",
        getattr(me, "id", "-"),
    )

    # Sync and catch up on recent posts missed while collector was offline
    log.info("Catching up on recent posts across monitored channels...")
    synced_entity_ids = set()
    for target in monitored_channels:
        try:
            entity = await client.get_entity(target)
            eid = getattr(entity, "id", None)
            if eid and eid in synced_entity_ids:
                continue
            if eid:
                synced_entity_ids.add(eid)
            recent_msgs = await client.get_messages(entity, limit=5)
            for msg in reversed(recent_msgs):
                if msg and getattr(msg, "post", False) and (msg.raw_text or "").strip():
                    await process_channel_message(msg, entity)
        except Exception as exc:
            log.debug("Channel catch-up skipped for %s: %s", target, redact_secrets(str(exc)))

    log.info("Catch-up complete. Waiting for new real-time posts...")
    await client.run_until_disconnected()


if __name__ == "__main__":
    if not is_telegram_enabled():
        log.info("Telegram integration is disabled (TELEGRAM_ENABLED=false). Skipping listener startup.")
        raise SystemExit(0)
    import asyncio
    asyncio.run(main())

