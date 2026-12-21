"""Template management for email-plus: list, read, validate, preview, save.

Shared by the desktop settings backend (``dashboard/plugin_api.py``) and
tests. User templates live in ``<HERMES_HOME>/email-templates/<name>.html``
and always override the bundled templates shipped in the plugin's
``templates/`` folder.
"""

from __future__ import annotations

import importlib.util as _importlib_util
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
BUNDLED_DIR = PLUGIN_DIR / "templates"
MAX_TEMPLATE_CHARS = 400_000

SAMPLE_BODY = """## 周报样例

今晚共检查 **4 条域名记录**，其中 1 条不一致。

| 域名 | 类型 | 当前值 | 判定 |
|---|---|---|---|
| example.duckdns.org | A | 203.0.113.7 | ok 一致 |
| nas.example.com | AAAA | 2001:db8::1 | no 不一致 |

### 明细

- 解析器：阿里与 CF 结果相同
- 链接: https://example.com/docs 与 hermes://open/prompt-link?text=hi&k=key

```text
[2026-12-20 08:00:00] 检查完成
```
"""

BLANK_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{{ title }}</title>
</head>
<body style="margin:0;padding:0;background:#f8fafc;">
<div style="background:#f8fafc;padding:24px 16px;font-family:Arial,sans-serif;font-size:15px;color:#2d3748;line-height:1.6;">
  <div style="max-width:1080px;margin:0 auto;">
    <h1 style="margin:0 0 16px 0;font-size:22px;">{{ title }}</h1>
    <div style="background:#ffffff;border:1px solid #e9ecf0;border-radius:6px;padding:24px;">
      {{ content }}
    </div>
    <div style="margin-top:16px;font-size:12px;color:#a0aec0;">{{ footer_text }} · {{ datetime }}</div>
  </div>
</div>
</body>
</html>
"""


def _load_module(name: str, file_name: str):
    mod_name = f"email_plus_store_{name}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    try:
        spec = _importlib_util.spec_from_file_location(mod_name, PLUGIN_DIR / file_name)
        if spec is None or spec.loader is None:
            return None
        module = _importlib_util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        sys.modules.pop(mod_name, None)
        logger.warning("[EmailStore] cannot load %s", file_name, exc_info=True)
        return None


_settings_mod = _load_module("settings", "settings.py")
_template_mod = _load_module("template", "template.py")


def _settings() -> dict:
    if _settings_mod is not None:
        try:
            return _settings_mod.load_settings()
        except Exception:
            pass
    return {}


def _clean_name(value: Any) -> str:
    if _template_mod is not None:
        try:
            return _template_mod.clean_template_name(value)
        except Exception:
            pass
    name = " ".join(str(value or "").split()).strip()
    if name.lower().endswith(".html"):
        name = name[:-5]
    return name if re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", name) else ""


def user_template_dir() -> Path:
    home = Path(os.environ.get("HERMES_HOME", "").strip()) if os.environ.get("HERMES_HOME", "").strip() else None
    if home is None and _settings_mod is not None:
        try:
            home = Path(_settings_mod.hermes_home())
        except Exception:
            home = None
    if home is None:
        home = Path.home() / ".hermes"
    return home / "email-templates"


def template_dirs(settings: Optional[dict] = None) -> list[Path]:
    data = settings if isinstance(settings, dict) else _settings()
    extra = str(data.get("template_dir") or "")
    if _template_mod is not None:
        return _template_mod.template_dirs(extra or None)
    dirs = []
    if extra:
        dirs.append(Path(extra).expanduser())
    dirs.append(user_template_dir())
    dirs.append(BUNDLED_DIR)
    return dirs


def _origin(path: Path) -> str:
    if path.parent == user_template_dir():
        return "user"
    if path.parent == BUNDLED_DIR:
        return "builtin"
    return "extra"


def _source_label(origin: str) -> str:
    return {"user": "用户模板", "builtin": "内置模板", "extra": "额外目录"}.get(origin, origin)


def _find(name: str, settings: Optional[dict] = None) -> Optional[Path]:
    clean = _clean_name(name)
    if not clean:
        return None
    for directory in template_dirs(settings):
        candidate = directory / f"{clean}.html"
        if candidate.is_file():
            return candidate
    return None


def list_templates(settings: Optional[dict] = None) -> list[dict[str, Any]]:
    """Every template name across all dirs, with its effective origin."""
    data = settings if isinstance(settings, dict) else _settings()
    dirs = template_dirs(data)
    names: set[str] = set()
    for directory in dirs:
        try:
            for path in directory.glob("*.html"):
                clean = _clean_name(path.stem)
                if clean:
                    names.add(clean)
        except OSError:
            continue
    user_dir = user_template_dir()
    entries: list[dict[str, Any]] = []
    for name in sorted(names):
        path = _find(name, data)
        if path is None:
            continue
        origin = _origin(path)
        try:
            stat = path.stat()
            size, mtime = stat.st_size, stat.st_mtime
        except OSError:
            size, mtime = 0, 0
        entries.append({
            "name": name,
            "origin": origin,
            "source": _source_label(origin),
            "size": size,
            "mtime": _fmt_mtime(mtime),
            "editable": True,
            "user_file": (user_dir / f"{name}.html").is_file(),
            "builtin": (BUNDLED_DIR / f"{name}.html").is_file(),
        })
    return entries


def _fmt_mtime(stamp: float) -> str:
    try:
        import time
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))
    except Exception:
        return ""


def read_template(name: str, settings: Optional[dict] = None) -> Optional[dict[str, Any]]:
    path = _find(name, settings)
    if path is None:
        return None
    try:
        html = path.read_text(encoding="utf-8")
    except OSError:
        return None
    origin = _origin(path)
    return {"name": _clean_name(name), "html": html, "origin": origin,
            "source": _source_label(origin)}


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, max(0, index)) + 1


_LINE_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"<style\b", re.IGNORECASE), "warn",
     "Gmail 会剥掉 <style> 块，样式请写进标签的 style 属性"),
    (re.compile(r"<script\b", re.IGNORECASE), "warn",
     "邮件客户端不执行脚本，建议删掉 <script>"),
    (re.compile(r"<link\b[^>]*stylesheet", re.IGNORECASE), "warn",
     "外部样式表不会被邮件客户端加载，请改内联样式"),
    (re.compile(r"""(?:src\s*=\s*["']|url\(\s*["']?)(?:https?:)?//""", re.IGNORECASE), "warn",
     "引用了外部资源，邮箱默认不加载，会显示空白或占位"),
    (re.compile(r"position\s*:\s*fixed", re.IGNORECASE), "warn",
     "邮件客户端不支持 position:fixed"),
    (re.compile(r"@import\b", re.IGNORECASE), "warn",
     "邮件客户端不支持 @import"),
]


def validate_template(name: str, html_text: str) -> dict[str, list[dict[str, Any]]]:
    """Static lint plus Jinja2 parse and a trial render with sample values."""
    html = str(html_text or "")
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if not _clean_name(name):
        errors.append({"line": 0, "message": "模板名只能用字母、数字、下划线、点和短横线"})
    if not html.strip():
        errors.append({"line": 0, "message": "模板内容是空的"})
        return {"errors": errors, "warnings": warnings}
    if len(html) > MAX_TEMPLATE_CHARS:
        errors.append({"line": 0, "message": f"模板不能超过 {MAX_TEMPLATE_CHARS} 个字符"})

    for pattern, level, message in _LINE_PATTERNS:
        for match in pattern.finditer(html):
            bucket = errors if level == "error" else warnings
            bucket.append({"line": _line_of(html, match.start()), "message": message})

    if "{{ content" not in html and "{{content" not in html:
        warnings.append({"line": 0, "message": "模板里没写 {{ content }}，邮件正文不会显示"})

    try:
        from jinja2.sandbox import SandboxedEnvironment
    except Exception:
        errors.append({"line": 0, "message": "模板引擎不可用（缺少 jinja2）"})
        return {"errors": errors, "warnings": warnings}

    env = SandboxedEnvironment(autoescape=True)
    try:
        parsed = env.parse(html)
    except Exception as exc:
        lineno = int(getattr(exc, "lineno", 0) or 0)
        message = str(getattr(exc, "message", "") or exc)
        errors.append({"line": lineno, "message": f"模板语法错误：{message}"})
        return {"errors": errors, "warnings": warnings}
    if parsed is not None:
        try:
            sample_context = {
                "content": "<p>正文</p>",
                "content_text": "正文",
                "subject": "模板检查",
                "title": "任务成功",
                "status": "success",
                "icon": "✅",
                "job_name": "样例任务",
                "job_id": "check",
                "name": "样例任务",
                "date": "2026-01-01",
                "datetime": "2026-01-01 08:00",
                "time": "08:00",
                "template_name": _clean_name(name),
                "footer_text": "由 Hermes Agent 发送",
            }
            env.from_string(html).render(**sample_context)
        except Exception as exc:
            errors.append({"line": int(getattr(exc, "lineno", 0) or 0),
                           "message": f"试渲染失败：{type(exc).__name__}: {exc}"})
    return {"errors": errors, "warnings": warnings}


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _backup(path: Path) -> str:
    if _settings_mod is not None:
        try:
            dest = _settings_mod.backup_file(path, prefix="email-templates-")
            return str(dest) if dest else ""
        except Exception:
            pass
    return ""


def save_template(name: str, html_text: str, settings: Optional[dict] = None) -> dict[str, Any]:
    """Validate and write a user template (backs up any previous user copy)."""
    clean = _clean_name(name)
    report = validate_template(clean, html_text)
    if report["errors"]:
        return {"saved": False, "name": clean, "errors": report["errors"],
                "warnings": report["warnings"], "backup": ""}
    path = user_template_dir() / f"{clean}.html"
    backup = _backup(path) if path.is_file() else ""
    _atomic_write(path, str(html_text))
    return {"saved": True, "name": clean, "errors": [], "warnings": report["warnings"],
            "backup": backup}


def delete_template(name: str) -> dict[str, Any]:
    """Delete a user template after backing it up; bundled fallbacks stay."""
    clean = _clean_name(name)
    path = user_template_dir() / f"{clean}.html"
    if not clean or not path.is_file():
        return {"deleted": False, "name": clean, "error": "没有这个用户模板"}
    backup = _backup(path)
    path.unlink()
    return {"deleted": True, "name": clean, "backup": backup}


def create_template(name: str, base: str = "default",
                    settings: Optional[dict] = None) -> dict[str, Any]:
    """Create a new user template from an existing template or a blank skeleton."""
    clean = _clean_name(name)
    if not clean:
        return {"saved": False, "name": "", "errors": [{"line": 0, "message": "模板名只能用字母、数字、下划线、点和短横线"}],
                "warnings": [], "backup": ""}
    if _find(clean, settings) is not None:
        return {"saved": False, "name": clean, "conflict": True,
                "errors": [{"line": 0, "message": "同名模板已存在"}], "warnings": [], "backup": ""}
    base_name = _clean_name(base)
    source = read_template(base_name, settings) if base_name else None
    html_text = source["html"] if source else BLANK_TEMPLATE
    return save_template(clean, html_text, settings)


def upload_template(filename: str, html_text: str, overwrite: bool = False,
                    settings: Optional[dict] = None) -> dict[str, Any]:
    """Import an uploaded .html file as a user template."""
    raw = Path(str(filename or "")).name
    if raw.lower().endswith(".html"):
        raw = raw[:-5]
    clean = _clean_name(raw)
    if not clean:
        return {"saved": False, "name": "", "errors": [{"line": 0, "message": "文件名只能用字母、数字、下划线、点和短横线"}],
                "warnings": [], "backup": ""}
    existing = _find(clean, settings)
    if existing is not None and not overwrite:
        origin = _origin(existing)
        return {"saved": False, "name": clean, "conflict": True, "existing_source": _source_label(origin),
                "errors": [], "warnings": [], "backup": ""}
    return save_template(clean, html_text, settings)


def preview_template(name: str, html: Optional[str] = None, status: str = "unknown",
                     body: Optional[str] = None, settings: Optional[dict] = None) -> dict[str, Any]:
    """Render a template (saved file or unsaved source) with sample or given Markdown."""
    data = settings if isinstance(settings, dict) else _settings()
    body_md = body if isinstance(body, str) and body.strip() else SAMPLE_BODY
    if _template_mod is None:
        return {"html": "", "error": "模板模块不可用", "warnings": []}
    status_value = status if status in ("success", "failed", "unknown") else "unknown"
    if html is not None:
        html_out, error = _template_mod.render_email_html_source(
            html, body_md, template_name=name, status=status_value, subject="模板预览",
            job_name="样例任务", job_id="preview", settings=data)
        report = validate_template(name, html)
        return {"html": html_out or "", "error": error, "warnings": report["warnings"]}
    path = _find(name, data)
    if path is None:
        return {"html": "", "error": f"找不到模板 {name or '(空)'}", "warnings": []}
    try:
        source_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"html": "", "error": f"读取模板失败：{exc}", "warnings": []}
    context, error = _template_mod.build_render_context(
        body_md, status=status_value, subject="模板预览", job_name="样例任务", job_id="preview",
        settings=data, template_name=path.stem)
    if context is None:
        return {"html": "", "error": error, "warnings": []}
    rendered, err = _template_mod.render_with_template_detail(path, context)
    if not rendered:
        return {"html": "", "error": err or "模板渲染失败", "warnings": []}
    report = validate_template(name, source_text)
    return {"html": rendered, "error": "", "warnings": report["warnings"]}
