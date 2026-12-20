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
from email import encoders as _email_encoders
from email.mime.base import MIMEBase as _MIMEBase
import html as _html
import inspect
import logging
import mimetypes
import re
import smtplib
import threading
import time
import uuid
from pathlib import Path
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

_URL_RE = re.compile(r"(?:https?|hermes)://[A-Za-z0-9\-._~:/?#@!$&()*+,;=%\[\]]+")
_TRAILING_PUNCT = ".,;:!?。，；：！？、"
_CLOSING_BRACKETS = {")": "(", "]": "[", "}": "{", ">": "<"}


def _split_url_trailing(url: str) -> tuple[str, str]:
    """Separate sentence punctuation from the end of a matched URL."""
    trailing: list[str] = []
    while url:
        ch = url[-1]
        if ch in _TRAILING_PUNCT:
            trailing.append(ch)
            url = url[:-1]
            continue
        if ch in _CLOSING_BRACKETS:
            opener = _CLOSING_BRACKETS[ch]
            if url.count(ch) > url.count(opener):
                trailing.append(ch)
                url = url[:-1]
                continue
        break
    return url, "".join(reversed(trailing))


def _linkify_line(line: str) -> str:
    out: list[str] = []
    pos = 0
    for match in _URL_RE.finditer(line):
        out.append(_html.escape(line[pos:match.start()], quote=False))
        url, trailing = _split_url_trailing(match.group(0))
        if url:
            href = _html.escape(url, quote=True)
            out.append(
                f'<a href="{href}" style="color:#1a73e8;text-decoration:underline;'
                f'word-break:break-all">{href}</a>'
            )
        out.append(_html.escape(trailing, quote=False))
        pos = match.end()
    out.append(_html.escape(line[pos:], quote=False))
    return "".join(out)


def render_html_body(text: str) -> str:
    """Render the outbound plain-text body as HTML; links stay clickable."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    body = "<br>".join(_linkify_line(line) for line in raw.split("\n"))
    return (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Arial,sans-serif;'
        f'font-size:14px;line-height:1.6;color:#222">{body}</div>'
    )


def build_alternative_body(body: str):
    """multipart/alternative with both the plain-text original and its HTML rendering."""
    alt = email_base.MIMEMultipart("alternative")
    alt.attach(email_base.MIMEText(str(body or ""), "plain", "utf-8"))
    alt.attach(email_base.MIMEText(render_html_body(body), "html", "utf-8"))
    return alt


def _attach_path(msg, path: Path, filename: Optional[str] = None) -> None:
    """Attach a file with a guessed MIME type and UTF-8-safe filename parameter."""
    name = filename or path.name
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    maintype, _, subtype = ctype.partition("/")
    if not maintype or not subtype:
        maintype, subtype = "application", "octet-stream"
    part = _MIMEBase(maintype, subtype)
    with open(path, "rb") as handle:
        part.set_payload(handle.read())
    _email_encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=name)
    msg.attach(part)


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


def _context_cron_job() -> Optional[dict]:
    """Job running in this context (cron delivery), usable when metadata omits job_id."""
    try:
        from cron.execution_identity import _current_cron_execution_job, current_cron_execution
        job = _current_cron_execution_job()
        if isinstance(job, dict) and (job.get("name") or job.get("id")):
            return job
        execution = current_cron_execution()
        if execution is not None:
            return {"id": execution.job_id, "name": execution.job_name}
    except Exception:
        pass
    return None


def resolve_subject(template: str, *, content: str, metadata: Optional[dict]) -> Optional[str]:
    """Return a subject for cron-shaped sends, or None to keep bundled behaviour."""
    job_id = str((metadata or {}).get("job_id") or "").strip()
    job = _cron_job(job_id)
    if job is None:
        ctx_job = _context_cron_job()
        if ctx_job is not None:
            job = ctx_job
            if not job_id:
                job_id = str(ctx_job.get("id") or ctx_job.get("job_id") or "").strip()
            if not job.get("name") and job_id:
                looked_up = _cron_job(job_id)
                if looked_up is not None:
                    job = looked_up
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


def _run_with_subject(subject: str, fn, *args, parent_msg_id: Optional[str] = None, **kwargs):
    previous = getattr(_SUBJECT_TLS, "subject", None)
    previous_parent = getattr(_SUBJECT_TLS, "parent_msg_id", None)
    _SUBJECT_TLS.subject = subject
    _SUBJECT_TLS.parent_msg_id = parent_msg_id
    try:
        return fn(*args, **kwargs)
    finally:
        _SUBJECT_TLS.subject = previous
        _SUBJECT_TLS.parent_msg_id = previous_parent


class EmailCronSubjectAdapter(email_base.EmailAdapter):
    """Bundled Email adapter; cron deliveries get their job-derived Subject."""

    def __init__(self, config, subject_template: str = DEFAULT_SUBJECT_TEMPLATE):
        super().__init__(config)
        self._subject_template = str(subject_template or DEFAULT_SUBJECT_TEMPLATE)
        # chat_id -> (subject, message_id, timestamp) of the last custom-subject mail.
        # Cron delivers attachments as separate adapter calls without job metadata;
        # the follow-up attachment mail reuses this subject and threads under it.
        self._recent_subjects: dict[str, tuple[str, Optional[str], float]] = {}
        self._recent_subject_ttl = 180.0

    def _subject_for(self, content: str, metadata: Optional[dict]) -> Optional[str]:
        return resolve_subject(self._subject_template, content=content or "", metadata=metadata)

    def _remember_subject(self, chat_id: str, subject: str, message_id: Optional[str]) -> None:
        now = time.time()
        self._recent_subjects[chat_id] = (subject, message_id, now)
        if len(self._recent_subjects) > 50:
            self._recent_subjects = {k: v for k, v in self._recent_subjects.items()
                                     if now - v[2] <= self._recent_subject_ttl}

    def _cached_subject(self, chat_id: str) -> tuple[Optional[str], Optional[str]]:
        entry = self._recent_subjects.get(chat_id)
        if not entry:
            return None, None
        subject, message_id, ts = entry
        if time.time() - ts > self._recent_subject_ttl:
            self._recent_subjects.pop(chat_id, None)
            return None, None
        return subject, message_id

    @staticmethod
    def _cache_allowed(metadata: Optional[dict]) -> bool:
        """Recent-subject cache is only for cron delivery media (it carries `notify`)."""
        return isinstance(metadata, dict) and ("notify" in metadata or "job_id" in metadata)

    def _media_subject(self, chat_id: str, content: str,
                       metadata: Optional[dict]) -> tuple[Optional[str], str, Optional[str]]:
        """Resolve subject for an attachment-bearing send (no cron body to inspect)."""
        marker_subject, body = extract_subject_marker(content or "")
        if marker_subject:
            return marker_subject, body, None
        subject = self._subject_for(body, metadata)
        if subject:
            return subject, body, None
        if self._cache_allowed(metadata):
            cached_subject, cached_message_id = self._cached_subject(chat_id)
            if cached_subject:
                return cached_subject, body, cached_message_id
        return None, body, None

    async def send(self, chat_id: str, content: str, reply_to: Optional[str] = None,
                   metadata: Optional[dict[str, Any]] = None) -> "email_base.SendResult":
        marker_subject, body = extract_subject_marker(content)
        subject = marker_subject or self._subject_for(body, metadata)
        if not subject:
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        job_id = str((metadata or {}).get("job_id") or "")
        logger.info("[EmailCronSubject] outbound subject=%r job_id=%s", subject, job_id or "-")
        result = await self._run_send(
            _run_with_subject, (subject, self._send_email, chat_id, body, reply_to),
            "[Email] Send failed to %s: %s", chat_id,
        )
        if getattr(result, "success", False):
            self._remember_subject(chat_id, subject, getattr(result, "message_id", None))
        return result

    def _new_reply(self, to_addr: str, body: str, reply_to_msg_id: Optional[str] = None, *,
                   attach_empty_body: bool = False):
        subject = getattr(_SUBJECT_TLS, "subject", None)
        if not subject:
            msg, msg_id, resolved_subject = super()._new_reply(
                to_addr, body, reply_to_msg_id, attach_empty_body=attach_empty_body)
            if body or attach_empty_body:
                parts = msg.get_payload()
                if isinstance(parts, list):
                    for index, part in enumerate(parts):
                        if getattr(part, "get_content_type", lambda: "")() == "text/plain":
                            parts[index] = build_alternative_body(body)
                            break
            return msg, msg_id, resolved_subject
        # Cron mail is a fresh message: no Re: prefix.  Attachment mails carry the same
        # subject and thread under the cron text mail via the cached parent Message-ID.
        msg = email_base.MIMEMultipart()
        msg_id = f"<hermes-{uuid.uuid4().hex[:12]}@{self._message_id_domain()}>"
        headers = [("From", self._address), ("To", to_addr), ("Subject", subject),
                   ("Date", email_base.formatdate(localtime=True)), ("Message-ID", msg_id)]
        parent_id = getattr(_SUBJECT_TLS, "parent_msg_id", None) or reply_to_msg_id
        if parent_id:
            headers += [("In-Reply-To", parent_id), ("References", parent_id)]
        for key, value in headers:
            msg[key] = value
        if body or attach_empty_body:
            msg.attach(build_alternative_body(body))
        return msg, msg_id, subject

    def _send_with_files(self, to_addr: str, body: str, files: list[tuple[Path, str]], *,
                         lenient: bool, reply_to_msg_id: Optional[str] = None) -> str:
        """Reply skeleton plus attachments with MIME type and RFC 2231 filename encoding."""
        msg, msg_id, _ = self._new_reply(to_addr, body, reply_to_msg_id, attach_empty_body=not files)
        for path, name in files:
            try:
                _attach_path(msg, Path(path), name)
            except Exception as exc:
                if not lenient:
                    raise
                logger.warning("[Email] Failed to attach %s: %s", path, exc)
        self._smtp_send(msg)
        return msg_id

    async def send_image(self, chat_id: str, image_url: str, caption: Optional[str] = None,
                         reply_to: Optional[str] = None, metadata: Optional[dict[str, Any]] = None):
        """Keep bundled behaviour but forward metadata so cron context is not dropped."""
        return await self.send(chat_id, f"{caption or ''}\n\nImage: {image_url}".strip(),
                               reply_to=reply_to, metadata=metadata)

    async def send_document(self, chat_id: str, file_path: str, caption: Optional[str] = None,
                            file_name: Optional[str] = None, reply_to: Optional[str] = None,
                            metadata: Optional[dict[str, Any]] = None, **kwargs):
        """Attachment mail: reuse the cron/custom subject and thread under the text mail."""
        subject, body, parent_id = self._media_subject(chat_id, caption or "", metadata)
        if not subject:
            return await super().send_document(chat_id, file_path, caption=caption, file_name=file_name,
                                               reply_to=reply_to, metadata=metadata, **kwargs)
        logger.info("[EmailCronSubject] attachment subject=%r file=%s", subject, Path(file_path).name)

        def _send():
            return _run_with_subject(subject, self._send_email_with_attachment,
                                     chat_id, body, file_path, file_name, reply_to,
                                     parent_msg_id=parent_id)

        return await self._run_send(_send, (), "[Email] Send document failed: %s")

    async def send_image_file(self, chat_id: str, image_path: str, caption: Optional[str] = None,
                              reply_to: Optional[str] = None, metadata: Optional[dict[str, Any]] = None,
                              **kwargs):
        """Local image attachment: the bundled email adapter has no native implementation."""
        return await self.send_document(chat_id=chat_id, file_path=image_path, caption=caption,
                                        reply_to=reply_to, metadata=metadata, **kwargs)

    async def send_multiple_images(self, chat_id: str, images: list[tuple[str, str]],
                                   metadata: Optional[dict[str, Any]] = None, human_delay: float = 0.0):
        """Bundled batching plus the same custom subject for image batches."""
        if not images:
            return email_base.SendResult(success=False, error="no images to send")
        subject, _, parent_id = self._media_subject(chat_id, "", metadata)
        if not subject:
            return await super().send_multiple_images(chat_id, images, metadata=metadata, human_delay=human_delay)
        from urllib.parse import unquote as _unquote
        body_parts, local_paths = [], []
        for image_url, alt_text in images:
            if alt_text:
                body_parts.append(alt_text)
            if not image_url.startswith("file://"):
                body_parts.append(email_base.t("platform.email.image_line", url=image_url))
            elif Path(local_path := _unquote(image_url[7:])).exists():
                local_paths.append(local_path)
            else:
                logger.warning("[Email] Skipping missing image: %s", local_path)
        if not local_paths and not body_parts:
            return email_base.SendResult(success=False, error="no valid images in batch")
        body = "\n\n".join(body_parts)

        def _send():
            return _run_with_subject(subject, self._send_email_with_attachments,
                                     chat_id, body, local_paths, parent_msg_id=parent_id)

        logger.info("[EmailCronSubject] images subject=%r count=%d", subject, len(local_paths))
        return await self._run_send(_send, (), "[Email] Multi-image send failed: %s")


def _attachable_paths(media_files) -> list[Path]:
    paths: list[Path] = []
    for item in media_files or []:
        raw = item[0] if isinstance(item, (tuple, list)) else item
        try:
            path = Path(str(raw))
        except Exception:
            continue
        if path.exists():
            paths.append(path)
        else:
            logger.warning("[EmailCronSubject] skipping missing attachment %s", raw)
    return paths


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
            attachments = _attachable_paths(media_files)
            if attachments:
                msg = email_base.MIMEMultipart("mixed")
                msg.attach(build_alternative_body(body))
                for path in attachments:
                    _attach_path(msg, path, path.name)
            else:
                msg = build_alternative_body(body)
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
            logger.info("[EmailCronSubject] standalone mail subject=%r attachments=%d",
                        subject, len(attachments))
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
        if part.get_content_type() in ("text/plain", "text/html"):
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
    types = [part.get_content_type() for part in captured[-1].walk()]
    if not {"multipart/alternative", "text/plain", "text/html"} <= set(types):
        raise RuntimeError(f"cron body must ship plain+html alternatives, got {types}")
    cron_message_id = getattr(result, "message_id", None)

    # Attachment follow-up: must reuse the cron subject and thread under the text mail.
    import os as _os
    import tempfile as _tempfile
    fd, tmp_path = _tempfile.mkstemp(prefix="ecs-probe-", suffix=".txt")
    _os.close(fd)
    try:
        Path(tmp_path).write_text("probe attachment", encoding="utf-8")
        before = len(captured)
        result = await adapter.send_document("compat-probe@example.invalid", tmp_path, caption="",
                                             metadata={"notify": True})
        if not getattr(result, "success", False) or len(captured) == before:
            raise RuntimeError("attachment send returned failure")
        attachment_msg = captured[-1]
        if str(attachment_msg["Subject"]) != want:
            raise RuntimeError(f"attachment subject mismatch: got {attachment_msg['Subject']!r}, want {want!r}")
        if cron_message_id and attachment_msg["In-Reply-To"] != cron_message_id:
            raise RuntimeError("attachment mail is not threaded under the cron text mail")
        attached_part = next((p for p in attachment_msg.walk() if p.get_filename()), None)
        if attached_part is None:
            raise RuntimeError("attachment missing from the MIME message")
        if attached_part.get_content_type() != "text/plain":
            raise RuntimeError(f"attachment MIME type not guessed from extension: {attached_part.get_content_type()}")
    finally:
        try:
            _os.unlink(tmp_path)
        except OSError:
            pass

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
            policy = fields.get("standalone_send")
            if policy is not None:
                try:
                    from dataclasses import replace as _replace
                    fields["standalone_send"] = _replace(policy, media=True)
                except Exception:
                    logger.debug("[EmailCronSubject] standalone media policy not updated", exc_info=True)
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
