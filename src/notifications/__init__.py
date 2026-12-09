"""Telegram notification client, Indonesian HTML card formatter, and CLI helper."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.notifications.telegram_notifier import (
        MAX_TELEGRAM_HTML_LENGTH,
        TELEGRAM_CARD_BORDER,
        TelegramChatCandidate,
        TelegramNotifier,
        TelegramSendResult,
        build_sample_test_live_portfolio_result,
        build_sample_test_portfolio_result,
        format_live_alert_html,
        format_live_portfolio_telegram_html,
        format_prematch_alert_html,
        format_zeus_token_alert_html,
        validate_telegram_html,
    )

__all__ = [
    "MAX_TELEGRAM_HTML_LENGTH",
    "TELEGRAM_CARD_BORDER",
    "TelegramChatCandidate",
    "TelegramNotifier",
    "TelegramSendResult",
    "build_sample_test_live_portfolio_result",
    "build_sample_test_portfolio_result",
    "format_live_alert_html",
    "format_live_portfolio_telegram_html",
    "format_prematch_alert_html",
    "format_zeus_token_alert_html",
    "validate_telegram_html",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from src.notifications import telegram_notifier as _mod

        return getattr(_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
