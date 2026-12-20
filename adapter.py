"""Cron-aware Subject header for the bundled Hermes Email platform adapter.

Only the outbound subject seams are specialized:

* ``EmailCronSubjectAdapter.send()`` resolves a cron delivery (metadata job_id,
  or a ``Cronjob Response: <name>`` body header) to a real subject and sends a
  fresh top-level message (no ``Re:`` prefix, no In-Reply-To/References).
* ``standalone_send()`` does the same for out-of-process cron delivery.
* Non-cron sends and all inbound/reply behaviour fall through to the bundled
  adapter unchanged.

Subject resolution order (per cron delivery):
  1. the job's own ``email_subject`` field in the cron job store, if set;
  2. the configured template (``plugins.entries.email-cron-subject.settings.subject_template``,
     default ``[Hermes] {name}``). Placeholders: ``{name}``, ``{id}``, ``{date}``.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import smtplib
import threading
import uuid
from typing import Any, Optional

from plugins.platforms.email import adapter as email_base

logger = logging.getLogger(__name__)

DEFAULT_SUBJECT_TEMPLATE = "[Hermes] {name}"

# Set by send()/standalone wrappers for the duration of one synchronous SMTP build.
# Thread-local: the blocking MIME build runs in an executor worker thread per send.
_SUBJECT_TLS = threading.local()

_CRON_HEADER_RE = re.compile(r"^Cronjob Response:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
# Explicit subject marker on the first line of an outgoing message:
#   [[subject: My title]]
# It becomes the real Subject header and is removed from the body.
_SUBJECT_MARKER_RE = re.compile(
    r"^[ \t]*\[\[[ \t]*subject[ \t]*:[ \t]*(?P<subject>[^\r\n]*?)[ \t]*\]\][ \t]*(?:\r?\n)?",
    re.IGNORECASE)

_PROMPT_HINT = (
    "邮件自定义标题：发邮件或回复邮件时，可在正文第一行写 `[[subject: 标题]]`，"
    "该行会成为真正的邮件主题并从正文移除；不写则沿用默认标题。"
    "适用于 `hermes send --to email:...` 和邮件回复。"
)


def _clean_subject(text: Any) -> str:
    """Collapse whitespace and strip CR/LF (header-injection guard), cap length."""
    return " ".join(str(text or "").split())[:300]


def extract_subject_marker(content: str) -> tuple[Optional[str], str]:
    """Split a leading ``[[subject: ...]]`` line into (subject, remaining body)."""
    text = content or ""
    match = _SUBJECT_MARKER_RE.match(text)
    if not match:
        return None, content
    subject = _clean_subject(match.group("subject"))
    if not subject:
        return None, content
    return subject, text[match.end():].lstrip("\r\n")


def _hermes_date() -> str:
    try:
        from hermes_time import now as _now
        return _now().strftime("%Y-%m-%d")
    except Exception:
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d")


def format_subject(template: str, *, name: str, job_id: str = "", date: str = "") -> str:
    try:
        return template.format(name=name, id=job_id, date=date)
    except (KeyError, IndexError, ValueError):
        return template


def _cron_job(job_id: str) -> Optional[dict]:
    if not job_id:
        return None
    try:
        from cron.jobs import get_job
        job = get_job(str(job_id))
        return job if isinstance(job, dict) else None
    except Exception:
        return None


def resolve_subject(template: str, *, content: str, metadata: Optional[dict]) -> Optional[str]:
    """Return a subject for cron-shaped sends, or None to keep bundled behaviour."""
    job_id = str((metadata or {}).get("job_id") or "").strip()
    job = _cron_job(job_id)
    name = str((job or {}).get("name") or "").strip()
    if not name and content:
        match = _CRON_HEADER_RE.search(content[:2000])
        if match:
            name = match.group(1).strip()
    if not name:
        return None
    custom = str((job or {}).get("email_subject") or "").strip()
    subject = format_subject(custom or template, name=name, job_id=job_id, date=_hermes_date())
    subject = _clean_subject(subject)
    return subject or None


def _run_with_subject(subject: str, fn, *args, **kwargs):
    previous = getattr(_SUBJECT_TLS, "subject", None)
    _SUBJECT_TLS.subject = subject
    try:
        return fn(*args, **kwargs)
    finally:
        _SUBJECT_TLS.subject = previous


class EmailCronSubjectAdapter(email_base.EmailAdapter):
    """Bundled Email adapter; cron deliveries get their job-derived Subject."""

    def __init__(self, config, subject_template: str = DEFAULT_SUBJECT_TEMPLATE):
        super().__init__(config)
        self._subject_template = str(subject_template or DEFAULT_SUBJECT_TEMPLATE)

    def _subject_for(self, content: str, metadata: Optional[dict]) -> Optional[str]:
        return resolve_subject(self._subject_template, content=content or "", metadata=metadata)

    async def send(self, chat_id: str, content: str, reply_to: Optional[str] = None,
                   metadata: Optional[dict[str, Any]] = None) -> "email_base.SendResult":
        marker_subject, body = extract_subject_marker(content)
        subject = marker_subject or self._subject_for(body, metadata)
        if not subject:
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        job_id = str((metadata or {}).get("job_id") or "")
        logger.info("[EmailCronSubject] outbound subject=%r job_id=%s", subject, job_id or "-")
        return await self._run_send(
            _run_with_subject, (subject, self._send_email, chat_id, body, reply_to),
            "[Email] Send failed to %s: %s", chat_id,
        )

    def _new_reply(self, to_addr: str, body: str, reply_to_msg_id: Optional[str] = None, *,
                   attach_empty_body: bool = False):
        subject = getattr(_SUBJECT_TLS, "subject", None)
        if not subject:
            return super()._new_reply(to_addr, body, reply_to_msg_id, attach_empty_body=attach_empty_body)
        # Cron mail is a fresh top-level message: no Re: prefix and no threading headers.
        msg = email_base.MIMEMultipart()
        msg_id = f"<hermes-{uuid.uuid4().hex[:12]}@{self._message_id_domain()}>"
        for key, value in (("From", self._address), ("To", to_addr), ("Subject", subject),
                           ("Date", email_base.formatdate(localtime=True)), ("Message-ID", msg_id)):
            msg[key] = value
        if body or attach_empty_body:
            msg.attach(email_base.MIMEText(body, "plain", "utf-8"))
        return msg, msg_id, subject

    async def send_image(self, chat_id: str, image_url: str, caption: Optional[str] = None,
                         reply_to: Optional[str] = None, metadata: Optional[dict[str, Any]] = None):
        """Keep bundled behaviour but forward metadata so cron context is not dropped."""
        return await self.send(chat_id, f"{caption or ''}\n\nImage: {image_url}".strip(),
                               reply_to=reply_to, metadata=metadata)


def _make_standalone_send(template: str):
    async def standalone_send(pconfig, chat_id, message, *, thread_id=None,
                              media_files=None, force_document=False):
        """Out-of-process cron delivery via SMTP, with the same subject resolution."""
        extra = getattr(pconfig, "extra", {}) or {}
        address = extra.get("address") or email_base._get_secret("EMAIL_ADDRESS", "")
        password = email_base._get_secret("EMAIL_PASSWORD", "")
        smtp_host = extra.get("smtp_host") or email_base._get_secret("EMAIL_SMTP_HOST", "")
        smtp_port = email_base._esecret_int("EMAIL_SMTP_PORT", 587)
        smtp_security = email_base._normalize_security(
            email_base._get_secret("EMAIL_SMTP_SECURITY", "") or extra.get("smtp_security"),
            default="tls" if smtp_port == 465 else "starttls")
        smtp_tls_verify = email_base._esecret_bool(
            "EMAIL_SMTP_TLS_VERIFY",
            email_base.is_truthy_value(extra.get("smtp_tls_verify"), default=True))
        if not all([address, password, smtp_host]):
            return email_base.send_error(
                "Email not configured (EMAIL_ADDRESS, EMAIL_PASSWORD, EMAIL_SMTP_HOST required)")
        try:
            marker_subject, body = extract_subject_marker(message or "")
            subject = marker_subject or resolve_subject(template, content=body, metadata=None) \
                or email_base.t("platform.email.standalone_subject")
            msg = email_base.MIMEText(body, "plain", "utf-8")
            for key, value in (("From", address), ("To", chat_id), ("Subject", subject),
                               ("Date", email_base.formatdate(localtime=True))):
                msg[key] = value
            server = email_base._open_smtp(
                smtp_host, smtp_port, smtp_security,
                email_base._tls_context(smtp_tls_verify, smtp_host),
                smtplib.SMTP, smtplib.SMTP_SSL)
            try:
                server.login(address, password)
                server.send_message(msg)
            finally:
                try:
                    server.quit()
                except Exception:
                    server.close()
            logger.info("[EmailCronSubject] standalone mail subject=%r", subject)
            return {"success": True, "platform": "email", "chat_id": chat_id}
        except Exception as exc:
            try:
                from gateway.outbound.send import _error as _e
                return _e(f"Email send failed: {exc}")
            except Exception:
                return email_base.send_error(f"Email send failed: {exc}")

    return standalone_send


_REQUIRED_BASE_SYMBOLS = (
    "EmailAdapter", "register", "MIMEMultipart", "MIMEText", "formatdate", "t",
    "send_error", "_get_secret", "_esecret_int", "_normalize_security", "_esecret_bool",
    "is_truthy_value", "_open_smtp", "_tls_context",
)
_REQUIRED_ADAPTER_METHODS = ("send", "_send_email", "_new_reply", "_message_id_domain", "_smtp_send")


def _alert(detail: str) -> None:
    try:
        from . import notify
        notify.notify_failure(detail)
    except Exception:
        logger.exception("[EmailCronSubject] failed to send compatibility alert")


def _mark_ok() -> None:
    try:
        from . import notify
        notify.mark_ok()
    except Exception:
        pass


def _base_contract_error() -> Optional[str]:
    missing = [name for name in _REQUIRED_BASE_SYMBOLS if not hasattr(email_base, name)]
    if missing:
        return "bundled email adapter missing symbols: " + ", ".join(missing)
    not_callable = [name for name in _REQUIRED_BASE_SYMBOLS
                    if name not in {"EmailAdapter"} and not callable(getattr(email_base, name, None))]
    if not_callable:
        return "bundled email adapter symbols not callable: " + ", ".join(not_callable)
    missing_methods = [name for name in _REQUIRED_ADAPTER_METHODS
                       if not callable(getattr(getattr(email_base, "EmailAdapter", None), name, None))]
    if missing_methods:
        return "EmailAdapter methods missing: " + ", ".join(missing_methods)
    try:
        sig = inspect.signature(email_base._open_smtp)
        positional = [p for p in sig.parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        has_varargs = any(p.kind is p.VAR_POSITIONAL for p in sig.parameters.values())
        if not has_varargs and len(positional) < 6:
            return f"_open_smtp signature changed: {sig}"
    except (TypeError, ValueError) as exc:
        return f"_open_smtp signature unreadable: {exc}"
    return None


def _message_text(msg) -> str:
    parts = []
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            parts.append(payload.decode("utf-8", "replace"))
    return "".join(parts)


async def _probe_async(template: str) -> bool:
    from gateway.config import PlatformConfig
    config = PlatformConfig(enabled=True, extra={
        "address": "compat-probe@example.invalid",
        "smtp_host": "smtp.example.invalid",
        "imap_host": "imap.example.invalid",
    })
    adapter = EmailCronSubjectAdapter(config, subject_template=template)
    captured = []
    adapter._smtp_send = lambda msg: captured.append(msg)

    cron_body = "Cronjob Response: compat-probe\n---\nprobe body"
    result = await adapter.send("compat-probe@example.invalid", cron_body)
    if not getattr(result, "success", False):
        raise RuntimeError(f"cron send returned failure: {getattr(result, 'error', '')}")
    if not captured:
        raise RuntimeError("cron send never reached the SMTP layer")
    want = resolve_subject(template, content=cron_body, metadata=None)
    got = str(captured[-1]["Subject"])
    if not want or got != want:
        raise RuntimeError(f"cron subject mismatch: got {got!r}, want {want!r}")
    if captured[-1]["In-Reply-To"] is not None or captured[-1]["References"] is not None:
        raise RuntimeError("cron mail unexpectedly carries threading headers")

    result = await adapter.send("compat-probe@example.invalid", "[[subject: compat-marker]]\nprobe body")
    if not getattr(result, "success", False):
        raise RuntimeError("marker send returned failure")
    if str(captured[-1]["Subject"]) != "compat-marker":
        raise RuntimeError(f"marker subject mismatch: got {captured[-1]['Subject']!r}")
    if "probe body" not in _message_text(captured[-1]) or "[[subject" in _message_text(captured[-1]):
        raise RuntimeError("marker line was not stripped from the body")

    # Plain (non-cron, no marker) sends still go through the bundled adapter's reply path.
    before = len(captured)
    result = await adapter.send("compat-probe@example.invalid", "plain body")
    if not getattr(result, "success", False) or len(captured) == before:
        raise RuntimeError("plain send fell through to the bundled adapter and failed")
    if not str(captured[-1]["Subject"] or "").strip():
        raise RuntimeError("plain send produced no subject")
    return True


def _run_probe(coro_factory, timeout: float = 15.0) -> tuple[bool, str]:
    outcome: dict[str, Any] = {}

    def _worker() -> None:
        try:
            outcome["ok"] = bool(asyncio.run(coro_factory()))
            outcome["detail"] = ""
        except Exception as exc:  # probe reports, never raises into plugin loading
            outcome["detail"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=_worker, name="email-cron-subject-compat", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return False, f"compatibility probe timed out after {timeout:g}s"
    if outcome.get("detail"):
        return False, outcome["detail"]
    return bool(outcome.get("ok")), ""


def self_check(template: str = DEFAULT_SUBJECT_TEMPLATE) -> tuple[bool, str]:
    """Exercise the override against the installed bundled adapter (no network)."""
    error = _base_contract_error()
    if error:
        return False, error
    return _run_probe(lambda: _probe_async(template))


def _read_template(ctx) -> str:
    template = DEFAULT_SUBJECT_TEMPLATE
    try:
        configured = ctx.get_config("subject_template", DEFAULT_SUBJECT_TEMPLATE)
        if isinstance(configured, str) and configured.strip():
            template = configured.strip()
    except Exception:
        pass
    return template


def register(ctx) -> None:
    """Re-register the ``email`` platform after a startup compatibility self-check."""
    template = _read_template(ctx)
    ok, detail = self_check(template)
    if not ok:
        logger.error("[EmailCronSubject] compatibility self-check failed (%s); "
                     "keeping the bundled email adapter", detail)
        _alert(detail)
        return
    standalone_send = _make_standalone_send(template)

    def adapter_factory(config):
        return EmailCronSubjectAdapter(config, subject_template=template)

    class _EmailRegistration:
        def register_platform(self, **fields):
            fields.update(adapter_factory=adapter_factory, standalone_sender_fn=standalone_send)
            return ctx.register_platform(**fields)

    try:
        email_base.register(_EmailRegistration())
    except Exception as exc:
        detail = f"register failed: {type(exc).__name__}: {exc}"
        logger.exception("[EmailCronSubject] overriding the email platform failed; "
                         "keeping the bundled adapter")
        _alert(detail)
        return
    _mark_ok()
    register_section = getattr(ctx, "register_system_prompt_section", None)
    if callable(register_section):
        try:
            register_section("email-cron-subject", _PROMPT_HINT)
        except Exception:
            logger.debug("[EmailCronSubject] prompt section registration skipped", exc_info=True)
    logger.info("[EmailCronSubject] registered email platform override (template=%r)", template)
