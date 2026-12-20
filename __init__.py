"""Email platform override with per-job cron subjects and explicit subject markers."""

import logging

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    """Load the override; any incompatibility keeps the bundled email adapter and alerts."""
    try:
        from . import notify  # stdlib-only, safe even when the adapter import breaks
    except Exception:  # pragma: no cover - notify has no heavy imports
        notify = None
    try:
        from . import adapter
        adapter.register(ctx)
    except Exception as exc:
        detail = f"plugin load failed: {type(exc).__name__}: {exc}"
        logger.exception("[EmailCronSubject] %s; leaving the bundled email adapter", detail)
        if notify is not None:
            try:
                notify.notify_failure(detail)
            except Exception:
                pass


__all__ = ["register"]
