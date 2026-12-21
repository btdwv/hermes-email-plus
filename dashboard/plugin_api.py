"""Email Plus backend — mounted at ``/api/plugins/email-plus/``.

Settings, template management, test sends, per-job overrides and the render log
for the Desktop settings page (``desktop/plugin.js``).

* ``GET  /health`` — mount probe.
* ``GET  /settings`` — effective settings, defaults and field metadata.
* ``PUT  /settings`` — write changed settings (comment-preserving, hot reload).
* ``GET  /templates`` — every template with its effective origin.
* ``GET  /templates/{name}`` — template source.
* ``POST /templates`` — create from a base template or a blank skeleton.
* ``POST /templates/upload`` — import an uploaded HTML file.
* ``PUT  /templates/{name}`` — validate and save (backs up the old copy).
* ``DELETE /templates/{name}`` — remove a user template (backed up first).
* ``POST /templates/validate`` — lint + Jinja2 parse + trial render.
* ``POST /templates/{name}/preview`` — render saved or unsaved template source.
* ``POST /test-send`` — send a real test mail through the plugin renderer.
* ``GET  /cron-jobs`` — cron jobs with their email overrides.
* ``PUT  /cron-jobs/{job_id}`` — update a job's email_subject / email_template.
* ``GET  /renders`` — newest-first render log records.
"""

from __future__ import annotations

import importlib.util as _importlib_util
import logging
import os
import smtplib
import ssl
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

PLUGIN_ID = "email-plus"
PLUGIN_DIR = Path(__file__).resolve().parent.parent

router = APIRouter()


def _load_local(name: str):
    """Import a sibling plugin module: dashboard/plugin_api.py -> <plugin>/<name>.py."""
    mod_name = f"email_plus_api_{name}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    try:
        spec = _importlib_util.spec_from_file_location(mod_name, PLUGIN_DIR / f"{name}.py")
        if spec is None or spec.loader is None:
            return None
        module = _importlib_util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        sys.modules.pop(mod_name, None)
        logger.warning("[EmailPlus] cannot load %s.py", name, exc_info=True)
        return None


settings_mod = _load_local("settings")
template_store = _load_local("template_store")
template_mod = _load_local("template")


def _require(module, label: str):
    if module is None:
        raise HTTPException(status_code=500, detail=f"插件模块 {label} 加载失败")
    return module


def _current_settings() -> dict[str, Any]:
    return _require(settings_mod, "settings").load_settings()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class SettingsPayload(BaseModel):
    settings: dict[str, Any]


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "plugin": PLUGIN_ID, "version": "0.5.0"}


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    mod = _require(settings_mod, "settings")
    return {"settings": mod.load_settings(), "defaults": dict(mod.DEFAULTS), "fields": mod.FIELDS}


@router.put("/settings")
def put_settings(payload: SettingsPayload) -> dict[str, Any]:
    mod = _require(settings_mod, "settings")
    updates = payload.settings or {}
    if not isinstance(updates, dict) or not updates:
        raise HTTPException(status_code=400, detail="没有要保存的设置")
    unknown = [key for key in updates if key not in mod.DEFAULTS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"未知设置项：{', '.join(unknown)}")
    cleaned: dict[str, Any] = {}
    for key, value in updates.items():
        try:
            cleaned[key] = mod.normalize_setting(key, value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    try:
        for key, value in cleaned.items():
            mod.save_setting(key, value)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except Exception as exc:
        logger.warning("[EmailPlus] saving settings failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"保存设置失败：{exc}") from None
    return {"ok": True, "settings": mod.load_settings(), "saved": sorted(cleaned)}


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

class TemplateBody(BaseModel):
    html: str = ""
    overwrite: bool = False


class TemplateCreate(BaseModel):
    name: str
    base: str = "default"


class TemplateUpload(BaseModel):
    filename: str
    html: str = ""
    overwrite: bool = False


class TemplateValidate(BaseModel):
    name: str = ""
    html: str = ""


class PreviewBody(BaseModel):
    html: Optional[str] = None
    status: str = "unknown"
    body: Optional[str] = None


@router.get("/templates")
def list_templates() -> dict[str, Any]:
    store = _require(template_store, "template_store")
    settings = _current_settings()
    return {"templates": store.list_templates(settings),
            "default_template": settings.get("template", ""),
            "user_dir": str(store.user_template_dir())}


@router.get("/templates/{name}")
def get_template(name: str) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    item = store.read_template(name, _current_settings())
    if item is None:
        raise HTTPException(status_code=404, detail=f"找不到模板 {name}")
    return item


@router.put("/templates/{name}")
def put_template(name: str, payload: TemplateBody) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    return store.save_template(name, payload.html, _current_settings())


@router.delete("/templates/{name}")
def delete_template(name: str) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    result = store.delete_template(name)
    if not result.get("deleted"):
        raise HTTPException(status_code=404, detail=result.get("error") or "删除失败")
    return result


@router.post("/templates")
def create_template(payload: TemplateCreate) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    return store.create_template(payload.name, payload.base, _current_settings())


@router.post("/templates/upload")
def upload_template(payload: TemplateUpload) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    return store.upload_template(payload.filename, payload.html, payload.overwrite,
                                 _current_settings())


@router.post("/templates/validate")
def validate_template(payload: TemplateValidate) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    report = store.validate_template(payload.name, payload.html)
    return {"ok": not report["errors"], **report}


@router.post("/templates/{name}/preview")
def preview_template(name: str, payload: PreviewBody) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    return store.preview_template(name, payload.html, payload.status, payload.body,
                                  _current_settings())


# ---------------------------------------------------------------------------
# Test send
# ---------------------------------------------------------------------------

class TestSendBody(BaseModel):
    to: str = ""
    subject: str = "[Hermes] 模板测试"
    template: str = ""
    status: str = "unknown"
    body: str = ""


def _read_env(name: str) -> str:
    value = os.environ.get(name)
    if value:
        return value.strip()
    try:
        home = Path(settings_mod.hermes_home()) if settings_mod is not None else Path.home() / ".hermes"
        lines = (home / ".env").read_text(encoding="utf-8", errors="replace").splitlines()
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


def _default_recipient() -> str:
    raw = _read_env("EMAIL_HOME_ADDRESS") or _read_env("EMAIL_HOME_CHANNEL") or _read_env("EMAIL_ADDRESS")
    if raw.lower().startswith("email:"):
        raw = raw.split(":", 1)[1]
    return raw.strip()


def _smtp_send_message(to_addr: str, msg) -> None:
    address = _read_env("EMAIL_ADDRESS")
    password = _read_env("EMAIL_PASSWORD")
    host = _read_env("EMAIL_SMTP_HOST")
    if not all((address, password, host, to_addr)):
        raise RuntimeError("邮件账号没配置齐（EMAIL_ADDRESS、EMAIL_PASSWORD、EMAIL_SMTP_HOST）")
    port_raw = _read_env("EMAIL_SMTP_PORT")
    port = int(port_raw) if port_raw.isdigit() else 587
    security = (_read_env("EMAIL_SMTP_SECURITY") or ("tls" if port == 465 else "starttls")).lower()
    context = ssl.create_default_context()
    if security in {"tls", "ssl", "implicit"}:
        server = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    try:
        if security == "starttls":
            server.starttls(context=context)
        server.login(address, password)
        msg["From"] = address
        msg["To"] = to_addr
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


@router.post("/test-send")
def test_send(payload: TestSendBody) -> dict[str, Any]:
    store = _require(template_store, "template_store")
    template_ = _require(template_mod, "template")
    settings = _current_settings()
    to_addr = (payload.to or "").strip() or _default_recipient()
    if "@" not in to_addr:
        raise HTTPException(status_code=400, detail="收件地址不对")
    subject = " ".join((payload.subject or "").split()) or "[Hermes] 模板测试"
    body_md = payload.body if (payload.body or "").strip() else store.SAMPLE_BODY
    status = payload.status if payload.status in ("success", "failed", "unknown") else "unknown"
    template_name = (payload.template or "").strip() or settings.get("template", "")
    if template_name:
        path = store._find(template_name, settings)  # noqa: SLF001 - same package helper
        if path is None:
            raise HTTPException(status_code=404, detail=f"找不到模板 {template_name}")
    html = template_.render_email_html(
        body_md, template_name=template_name, status=status, subject=subject,
        job_name="模板测试", job_id="", template_dir=settings.get("template_dir") or None,
        settings=settings, log=True)
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg.attach(MIMEText(body_md, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    try:
        _smtp_send_message(to_addr, msg)
    except Exception as exc:
        logger.warning("[EmailPlus] test send failed: %s", exc)
        return {"ok": False, "to": to_addr, "subject": subject, "error": str(exc)}
    return {"ok": True, "to": to_addr, "subject": subject, "error": ""}


# ---------------------------------------------------------------------------
# Cron job overrides
# ---------------------------------------------------------------------------

class CronOverride(BaseModel):
    email_subject: str = ""
    email_template: str = ""


def _cron_jobs_mod():
    try:
        import cron.jobs as jobs_mod  # type: ignore
        return jobs_mod
    except Exception:
        logger.warning("[EmailPlus] cron jobs module unavailable", exc_info=True)
        return None


@router.get("/cron-jobs")
def cron_jobs() -> dict[str, Any]:
    jobs_mod = _cron_jobs_mod()
    if jobs_mod is None:
        raise HTTPException(status_code=500, detail="任务模块不可用")
    try:
        jobs = jobs_mod.list_jobs(include_disabled=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取任务失败：{exc}") from None
    rows = []
    for job in jobs:
        schedule = job.get("schedule") or {}
        rows.append({
            "id": job.get("id") or "",
            "name": job.get("name") or "",
            "state": job.get("state") or ("scheduled" if job.get("enabled") else "paused"),
            "schedule": schedule.get("display") or schedule.get("expr") or "",
            "next_run_at": job.get("next_run_at") or "",
            "email_subject": job.get("email_subject") or "",
            "email_template": job.get("email_template") or "",
        })
    return {"jobs": rows}


@router.put("/cron-jobs/{job_id}")
def update_cron_job(job_id: str, payload: CronOverride) -> dict[str, Any]:
    jobs_mod = _cron_jobs_mod()
    if jobs_mod is None:
        raise HTTPException(status_code=500, detail="任务模块不可用")
    subject = " ".join((payload.email_subject or "").replace("\r", " ").replace("\n", " ").split())
    if len(subject) > 200:
        raise HTTPException(status_code=400, detail="标题不能超过 200 个字")
    template_name = ""
    if (payload.email_template or "").strip():
        template_name = settings_mod.clean_template_name(payload.email_template)
        if not template_name:
            raise HTTPException(status_code=400, detail="模板名只能用字母、数字、下划线、点和短横线")
        store = _require(template_store, "template_store")
        if store._find(template_name, _current_settings()) is None:  # noqa: SLF001
            raise HTTPException(status_code=404, detail=f"找不到模板 {template_name}")
    try:
        updated = jobs_mod.update_job(job_id, {"email_subject": subject,
                                               "email_template": template_name})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存任务失败：{exc}") from None
    if updated is None:
        raise HTTPException(status_code=404, detail=f"找不到任务 {job_id}")
    return {"ok": True, "id": job_id, "email_subject": subject, "email_template": template_name}


# ---------------------------------------------------------------------------
# Render log
# ---------------------------------------------------------------------------

@router.get("/renders")
def renders() -> dict[str, Any]:
    mod = _require(settings_mod, "settings")
    return {"records": mod.recent_renders(50)}
