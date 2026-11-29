"""Safe, authorized outbound Telegram notifier for Dakota's Alert Engine."""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable

from src.alerts.models import AlertRecord, AlertSeverity
from src.connectors.config import env, telegram_bot_token
from src.connectors.telegram import send_message
from src.security.config_guard import is_telegram_enabled
from src.security.redaction import redact_secrets

logger = logging.getLogger("dakota.alerts.telegram")


class TelegramAlertNotifier:
    """Dispatches formatted alerts to authorized Telegram channels or recipients with retry and diagnostic handling."""

    def __init__(self, default_chat_id: str | None = None):
        self.default_chat_id = (
            default_chat_id
            or env("TELEGRAM_ALERT_CHAT_ID")
            or env("DAKOTA_ALERT_CHAT_ID")
            or os.getenv("TELEGRAM_CHAT_ID", "").strip()
        )

    def is_configured(self) -> bool:
        if not is_telegram_enabled():
            return False
        has_token = bool(telegram_bot_token())
        has_chat = bool(self.default_chat_id)
        return has_token and has_chat

    def get_diagnostic_status(self) -> dict[str, Any]:
        tg_enabled = is_telegram_enabled()
        has_token = bool(telegram_bot_token())
        has_chat = bool(self.default_chat_id)
        return {
            "enabled": tg_enabled,
            "configured": tg_enabled and has_token and has_chat,
            "has_bot_token": has_token,
            "has_alert_chat_id": has_chat,
            "chat_id_masked": f"***{self.default_chat_id[-4:]}" if has_chat and len(self.default_chat_id) > 4 else ("configured" if has_chat else None),
            "status": (
                "disabled"
                if not tg_enabled
                else ("ready" if (has_token and has_chat) else "missing_credentials")
            ),
        }

    def format_alert_message(self, alert: AlertRecord) -> str:
        """Construct a structured, informative, and honest notification message."""
        severity_emoji = {
            AlertSeverity.CRITICAL: "🚨",
            AlertSeverity.WARNING: "⚠️",
            AlertSeverity.INFO: "ℹ️",
        }.get(alert.severity, "🔔")

        lines = [
            f"{severity_emoji} *DAKOTA FORENSIC ALERT* [{alert.severity.value.upper()}]",
            f"*Security:* `{alert.ticker}` (NSE/BSE)",
            f"*Rule:* {alert.rule_name}",
            f"*Condition:* {alert.title}",
            "",
            f"*Observation Time:* `{alert.observation_timestamp or 'N/A'}`",
            f"*Retrieved At:* `{alert.retrieved_at or 'N/A'}`",
            f"*Data Freshness:* `{alert.data_freshness.upper()}` ({alert.feed_type})",
            "",
            f"*Summary:* {alert.message}",
        ]

        if alert.trigger_value is not None:
            threshold_disp = alert.threshold_value if alert.threshold_value is not None else alert.threshold_value_str
            lines.append(f"*Observed:* `{alert.trigger_value}` | *Threshold:* `{threshold_disp}`")

        # Include JEV Assessment summary if generated
        if alert.jev_assessment and isinstance(alert.jev_assessment, dict):
            jev_pred = alert.jev_assessment.get("prediction", {})
            jev_label = jev_pred.get("predicted_label") or "Analyzed"
            jev_summary = alert.jev_assessment.get("analysis", {}).get("executive_summary", "")
            lines.append("")
            lines.append(f"*JEV Intelligence:* [{jev_label}] {jev_summary[:200]}...")

        lines.append("")
        lines.append("⚠️ _Automated forensic intelligence alert. For investigative analysis only; not investment advice._")
        return "\n".join(lines)

    def dispatch(
        self,
        alert: AlertRecord,
        target_chat_id: str | int | None = None,
        *,
        max_retries: int = 2,
        backoff_sec: float = 0.25,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> dict[str, Any]:
        """Dispatch alert to authorized Telegram recipient with bounded retries on transient failures.

        Returns a delivery receipt dictionary without throwing unhandled exceptions or leaking secrets.
        """
        if not is_telegram_enabled():
            return {
                "status": "disabled",
                "attempt_count": 1,
                "error": "Telegram integration is disabled (TELEGRAM_ENABLED=false)",
            }

        chat_id = target_chat_id or self.default_chat_id
        if not chat_id:
            logger.info("Telegram notification skipped for alert %s: TELEGRAM_ALERT_CHAT_ID is not configured.", alert.alert_id)
            return {
                "status": "missing_credentials",
                "attempt_count": 1,
                "error": "TELEGRAM_ALERT_CHAT_ID is not configured",
            }

        bot_token = telegram_bot_token()
        if not bot_token:
            logger.info("Telegram notification skipped for alert %s: Bot token is not configured.", alert.alert_id)
            return {
                "status": "missing_credentials",
                "attempt_count": 1,
                "error": "TELEGRAM_BOT_TOKEN is not configured",
            }

        text = self.format_alert_message(alert)
        sleeper = sleep_fn or time.sleep
        total_attempts = max(1, 1 + max(0, int(max_retries)))
        last_err = "Unknown Telegram API error"

        for attempt in range(1, total_attempts + 1):
            try:
                res = send_message(chat_id=chat_id, text=text, timeout=8.0)
                if res.get("status") in ("disabled", "missing_credentials"):
                    return {**res, "attempt_count": attempt}

                if res.get("ok"):
                    msg_id = str(res.get("result", {}).get("message_id", ""))
                    logger.info(
                        "Telegram alert %s delivered successfully (attempt=%d, message_id=%s).",
                        alert.alert_id, attempt, msg_id,
                    )
                    return {
                        "status": "sent",
                        "message_id": msg_id,
                        "attempt_count": attempt,
                        "response": res,
                    }

                last_err = redact_secrets(
                    str(res.get("description", "Unknown Telegram API error")),
                    extra_secrets=[bot_token, str(chat_id)],
                )
                logger.warning(
                    "Telegram delivery attempt %d/%d failed for alert %s: %s",
                    attempt, total_attempts, alert.alert_id, last_err,
                )
            except Exception as exc:
                last_err = redact_secrets(str(exc), extra_secrets=[bot_token, str(chat_id)])
                logger.warning(
                    "Exception on Telegram attempt %d/%d for alert %s: %s",
                    attempt, total_attempts, alert.alert_id, last_err,
                )

            if attempt < total_attempts and backoff_sec > 0:
                sleeper(backoff_sec * attempt)

        return {
            "status": "failed",
            "attempt_count": total_attempts,
            "error": last_err,
        }


telegram_notifier = TelegramAlertNotifier()
