"""Standalone failure alert for email-cron-subject.

Deliberately stdlib-only: it must still be able to send a notification when the
bundled email adapter internals changed and the plugin's own code cannot load.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import smtplib
import ssl
import time
from email.mime.text import MIMEText
from email.utils import formatdate
from pathlib import Path

logger = logging.getLogger(__name__)

PLUGIN_ID = "email-cron-subject"
ALERT_SUBJECT = "[Hermes] email-cron-subject 不兼容，已回退内置邮件适配器"


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _read_env(name: str) -> str:
    value = os.environ.get(name)
    if value:
        return value.strip()
    try:
        lines = (_home() / ".env").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        if key.strip() == name:
            return raw.strip().strip('"').strip("'")
    return ""


def _state_path() -> Path:
    return _home() / "plugin-data" / PLUGIN_ID / "compat-alert.json"


def _load_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: dict) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("[EmailCronSubject] cannot write alert state %s: %s", path, exc)


def mark_ok() -> None:
    """Clear a previous failure marker so a later breakage notifies again."""
    state = _load_state()
    if state.get("last_key"):
        _save_state({"last_key": "", "last_ok_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})


def _send_smtp(to_addr: str, subject: str, body: str) -> None:
    address = _read_env("EMAIL_ADDRESS")
    password = _read_env("EMAIL_PASSWORD")
    host = _read_env("EMAIL_SMTP_HOST")
    if not all((address, password, host, to_addr)):
        raise RuntimeError("email SMTP settings or recipient missing")
    port_raw = _read_env("EMAIL_SMTP_PORT")
    port = int(port_raw) if port_raw.isdigit() else 587
    security = (_read_env("EMAIL_SMTP_SECURITY") or ("tls" if port == 465 else "starttls")).lower()
    context = ssl.create_default_context()
    if security in {"tls", "ssl", "implicit"}:
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    try:
        if security == "starttls":
            server.starttls(context=context)
        server.login(address, password)
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"] = address
        msg["To"] = to_addr
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            try:
                server.close()
            except Exception:
                pass


def notify_failure(detail: str) -> bool:
    """Email the operator once per distinct failure; never raises."""
    detail = str(detail or "unknown error")
    key = "check:" + hashlib.sha1(detail.encode("utf-8", "replace")).hexdigest()[:12]
    try:
        if _load_state().get("last_key") == key:
            return False
    except Exception:
        pass
    recipient = _read_env("EMAIL_HOME_ADDRESS") or _read_env("EMAIL_HOME_CHANNEL") or _read_env("EMAIL_ADDRESS")
    body = (
        "email-cron-subject 兼容性自检未通过，已自动跳过该插件并回退内置邮件适配器。\n"
        "定时任务邮件和 Agent 发信仍可正常发送，但标题恢复为默认值。\n\n"
        f"原因：\n{detail[:1500]}\n"
    )
    try:
        _send_smtp(recipient, ALERT_SUBJECT, body)
    except Exception as exc:
        logger.warning("[EmailCronSubject] compatibility alert email failed: %s", exc)
        return False
    _save_state({"last_key": key, "notified_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                 "detail": detail[:500]})
    return True
