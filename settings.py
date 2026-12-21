"""Live settings, render log and backup helpers for email-plus.

Pure stdlib so the adapter, the template module and the dashboard backend can
all load it by path. Settings live under
``plugins.entries.email-plus.settings`` in config.yaml and are re-read on every
send, so edits apply to the next email without reloading the plugin.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Optional

PLUGIN_ID = "email-plus"

DEFAULT_SUBJECT_TEMPLATE = "[Hermes] {icon} {name}"

TEMPLATE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

DEFAULTS: dict[str, Any] = {
    "subject_template": DEFAULT_SUBJECT_TEMPLATE,
    "template": "",
    "template_dir": "",
    "success_icon": "\u2705",
    "failed_icon": "\u274c",
    "success_title": "任务成功",
    "failed_title": "任务失败",
    "default_title": "通知",
    "link_prompt_label": "点此打开预填对话",
    "link_default_label": "打开链接",
    "link_label_max": 28,
    "footer_text": "由 Hermes Agent 发送",
}

# Field metadata for the settings page (order = display order) and validation.
FIELDS: list[dict[str, Any]] = [
    {"key": "subject_template", "group": "标题", "label": "任务邮件标题模板", "type": "text",
     "max": 200, "hint": "占位符：{name} 任务名、{id} 编号、{date} 日期、{icon} 状态图标"},
    {"key": "success_icon", "group": "标题", "label": "成功图标", "type": "text", "max": 8,
     "hint": "定时任务成功时显示在标题和页头；留空不显示图标"},
    {"key": "failed_icon", "group": "标题", "label": "失败图标", "type": "text", "max": 8,
     "hint": "定时任务失败时显示在标题和页头；留空不显示图标"},
    {"key": "success_title", "group": "标题", "label": "成功页标题", "type": "text", "max": 40,
     "hint": "状态模板页头的文字"},
    {"key": "failed_title", "group": "标题", "label": "失败页标题", "type": "text", "max": 40,
     "hint": "状态模板页头的文字"},
    {"key": "default_title", "group": "标题", "label": "普通邮件页标题", "type": "text", "max": 40,
     "hint": "没有主题时用这段文字"},
    {"key": "template", "group": "模板", "label": "默认模板", "type": "template",
     "hint": "留空按状态自动选（成功 job-success、失败 job-failed、其余 default）"},
    {"key": "template_dir", "group": "模板", "label": "额外模板目录", "type": "text", "max": 255,
     "hint": "留空只用默认目录；目录里的模板优先于内置模板"},
    {"key": "link_prompt_label", "group": "链接", "label": "对话深链显示文字", "type": "text",
     "max": 40, "hint": "正文里裸写的 hermes:// 链接显示成这段文字"},
    {"key": "link_default_label", "group": "链接", "label": "普通链接显示文字", "type": "text",
     "max": 40, "hint": "网址没有文件名时显示成这段文字"},
    {"key": "link_label_max", "group": "链接", "label": "文件名显示长度上限", "type": "int",
     "min": 4, "max": 120, "hint": "超出的部分用省略号截断"},
    {"key": "footer_text", "group": "页脚", "label": "页脚署名", "type": "text", "max": 80,
     "hint": "模板变量 footer_text 的值；自带模板用它做页脚"},
]

STRING_LIMITS = {
    "subject_template": 200,
    "template": 64,
    "template_dir": 255,
    "success_icon": 8,
    "failed_icon": 8,
    "success_title": 40,
    "failed_title": 40,
    "default_title": 40,
    "link_prompt_label": 40,
    "link_default_label": 40,
    "footer_text": 80,
}

_INT_RANGES = {"link_label_max": (4, 120)}

_REQUIRED_TEXT = {"subject_template", "link_prompt_label", "link_default_label"}


def hermes_home() -> Path:
    """Active Hermes data directory (same resolution as template_dirs)."""
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path.home() / ".hermes"


def clean_template_name(value: Any) -> str:
    name = " ".join(str(value or "").split()).strip()
    if name.lower().endswith(".html"):
        name = name[:-5]
    if not name or not TEMPLATE_NAME_RE.match(name):
        return ""
    return name


def normalize_setting(key: str, value: Any) -> Any:
    """Validate and normalize one setting; raises ValueError with a Chinese hint."""
    if key not in DEFAULTS:
        raise ValueError(f"未知设置项：{key}")
    if key in _INT_RANGES:
        low, high = _INT_RANGES[key]
        if isinstance(value, bool):
            raise ValueError(f"{key} 必须是整数")
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是整数") from None
        if not low <= number <= high:
            raise ValueError(f"{key} 必须在 {low} 到 {high} 之间")
        return number
    if not isinstance(value, str):
        raise ValueError(f"{key} 必须是文字")
    text = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    limit = STRING_LIMITS.get(key, 200)
    if len(text) > limit:
        raise ValueError(f"{key} 不能超过 {limit} 个字")
    if key in _REQUIRED_TEXT and not text:
        raise ValueError(f"{key} 不能为空")
    if key in ("template", "template_dir") and text:
        cleaned = clean_template_name(text) if key == "template" else text
        if key == "template" and not cleaned:
            raise ValueError("模板名只能用字母、数字、下划线、点和短横线")
        return cleaned
    return text


def _raw_plugin_settings() -> dict[str, Any]:
    """plugins.entries.email-plus.settings (legacy ``config`` subtree fallback)."""
    try:
        from hermes_cli.config import load_config_readonly  # type: ignore
        cfg = load_config_readonly() or {}
        entry = ((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID)
        if isinstance(entry, dict):
            data = entry.get("settings")
            if not isinstance(data, dict):
                data = entry.get("config")
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    try:
        import yaml  # type: ignore
        raw = yaml.safe_load((hermes_home() / "config.yaml").read_text(encoding="utf-8")) or {}
        entry = ((raw.get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID)
        if isinstance(entry, dict):
            for branch in ("settings", "config"):
                data = entry.get(branch)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def load_settings() -> dict[str, Any]:
    """Effective settings: defaults overlaid with the configured values."""
    effective = dict(DEFAULTS)
    raw = _raw_plugin_settings()
    for key in DEFAULTS:
        if key not in raw:
            continue
        try:
            effective[key] = normalize_setting(key, raw[key])
        except ValueError:
            continue
    return effective


def save_setting(key: str, value: Any) -> Any:
    """Write one setting through Hermes' comment-preserving plugin-settings writer.

    A value equal to the built-in default removes the key instead, so
    config.yaml never accumulates redundant defaults.
    """
    cleaned = normalize_setting(key, value)
    if cleaned == DEFAULTS[key]:
        unset_setting(key)
        return cleaned
    from hermes_cli.plugins_state import save_plugin_setting  # type: ignore
    save_plugin_setting(PLUGIN_ID, (key,), cleaned)
    return cleaned


def unset_setting(key: str) -> None:
    """Remove one setting key from config.yaml (back to the built-in default)."""
    from hermes_cli.config import ConfigStore, load_config_readonly  # type: ignore
    dotted = f"plugins.entries.{PLUGIN_ID}.settings.{key}"
    store = ConfigStore.active()
    store.unset_key(dotted)
    # Drop an emptied settings mapping so config.yaml keeps no empty shell.
    try:
        cfg = load_config_readonly() or {}
        entry = ((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {}
        settings = entry.get("settings") if isinstance(entry, dict) else None
        if isinstance(settings, dict) and not settings:
            store.unset_key(f"plugins.entries.{PLUGIN_ID}.settings")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Render log (ring buffer of the latest outbound renders)
# ---------------------------------------------------------------------------

_RENDER_LOG_LIMIT = 50


def render_log_path() -> Path:
    return hermes_home() / "plugin-data" / PLUGIN_ID / "render-log.json"


def _read_render_log(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def record_render(entry: dict[str, Any]) -> None:
    """Append one render record; failures never break an outgoing mail."""
    try:
        path = render_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        item = {"ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        for key, value in entry.items():
            if isinstance(value, str):
                item[key] = value[:300]
            else:
                item[key] = value
        records = _read_render_log(path)
        records.append(item)
        records = records[-_RENDER_LOG_LIMIT:]
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def recent_renders(limit: int = 30) -> list[dict[str, Any]]:
    """Newest-first render records."""
    records = _read_render_log(render_log_path())
    return list(reversed(records))[: max(1, int(limit))]


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------

def backup_file(path: Path, prefix: str = "") -> Optional[Path]:
    """Copy *path* into <HERMES_HOME>/backups/ as <prefix><name>.bak-<date>."""
    try:
        if not path.is_file():
            return None
        dest_dir = hermes_home() / "backups"
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d")
        dest = dest_dir / f"{prefix}{path.name}.bak-{stamp}"
        if dest.exists():
            dest = dest_dir / f"{prefix}{path.name}.bak-{stamp}-{time.strftime('%H%M%S')}"
        shutil.copy2(path, dest)
        return dest
    except OSError:
        return None
