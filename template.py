"""Template-driven HTML rendering for outbound Hermes emails.

Layout lives in ``<HERMES_HOME>/email-templates/<name>.html`` (Jinja2, inline CSS);
the bundled ``templates/`` directory is the fallback when a name is missing.
Templates never see raw text unescaped: the Markdown body is converted to a
sanitized, inline-styled HTML fragment exposed as ``content``.

Status is inferred from the cron delivery payload (``⚠️ Cron ... failed`` /
``⛔ Cron ... did not run`` = failed, any other wrapped cron delivery = success)
and drives both the subject icon and the default template choice.
"""

from __future__ import annotations

import html as _html
import importlib.util as _importlib_util
import logging
import os
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"

STATUS_ICONS = {
    STATUS_SUCCESS: "\u2705",  # ✅
    STATUS_FAILED: "\u274c",   # ❌
    STATUS_UNKNOWN: "",
}
STATUS_TITLES = {
    STATUS_SUCCESS: "任务成功",
    STATUS_FAILED: "任务失败",
    STATUS_UNKNOWN: "通知",
}
DEFAULT_FOOTER_TEXT = "由 Hermes Agent 发送"

TEMPLATE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


_SETTINGS_MODULE_CACHE: Any = None


def _load_settings_module():
    """Load the sibling settings module (package import first, file path fallback)."""
    global _SETTINGS_MODULE_CACHE
    if _SETTINGS_MODULE_CACHE is not None:
        return _SETTINGS_MODULE_CACHE
    module = None
    try:
        from . import settings as module  # type: ignore
    except Exception:
        module = None
    if module is None:
        try:
            path = Path(__file__).with_name("settings.py")
            spec = _importlib_util.spec_from_file_location("email_plus_template_settings", path)
            if spec is not None and spec.loader is not None:
                module = _importlib_util.module_from_spec(spec)
                spec.loader.exec_module(module)
        except Exception:
            module = None
    _SETTINGS_MODULE_CACHE = module
    return module


def style_from_settings(settings: Optional[dict] = None) -> dict[str, Any]:
    """Resolve icons, titles, link labels and footer text from a settings dict.

    Missing keys fall back to the built-in defaults, so callers may pass a
    partial dict (or none at all) without losing the standard look.
    """
    data = settings if isinstance(settings, dict) else {}

    def _text(key: str, default: str, *, empty_ok: bool = False) -> str:
        value = data.get(key)
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned or empty_ok:
                return cleaned
            return default
        return default

    try:
        label_max = int(data.get("link_label_max", _LINK_LABEL_MAX))
    except (TypeError, ValueError):
        label_max = _LINK_LABEL_MAX
    if not 4 <= label_max <= 120:
        label_max = _LINK_LABEL_MAX
    icons = {
        STATUS_SUCCESS: _text("success_icon", STATUS_ICONS[STATUS_SUCCESS], empty_ok=True),
        STATUS_FAILED: _text("failed_icon", STATUS_ICONS[STATUS_FAILED], empty_ok=True),
        STATUS_UNKNOWN: "",
    }
    titles = {
        STATUS_SUCCESS: _text("success_title", STATUS_TITLES[STATUS_SUCCESS]),
        STATUS_FAILED: _text("failed_title", STATUS_TITLES[STATUS_FAILED]),
        STATUS_UNKNOWN: _text("default_title", STATUS_TITLES[STATUS_UNKNOWN]),
    }
    return {
        "icons": icons,
        "titles": titles,
        "prompt_label": _text("link_prompt_label", LINK_LABEL_PROMPT),
        "default_label": _text("link_default_label", LINK_LABEL_DEFAULT),
        "label_max": label_max,
        "footer_text": _text("footer_text", DEFAULT_FOOTER_TEXT, empty_ok=True),
    }

# Leading "[[subject: ...]]" / "[[template: ...]]" lines on an outgoing body.
_MARKER_RE = re.compile(
    r"^[ \t]*\[\[[ \t]*(?P<kind>subject|template)[ \t]*:[ \t]*(?P<value>[^\r\n]*?)[ \t]*\]\][ \t]*(?:\r?\n)?",
    re.IGNORECASE,
)

# Cron wrapper shipped by cron/scheduler_delivery.py (wrap_response on).
_WRAP_HEAD_RE = re.compile(r"^Cronjob Response:[^\n]*\n(?:\(job_id:[^\n]*\)\n)?-{3,}\s*\n+")
_WRAP_TAIL_RE = re.compile(r"\n+To stop or manage this job, send me a new message.*\Z", re.DOTALL)
_FAILURE_RE = re.compile(r"^\s*(?:\u26a0\ufe0f?|\u26d4)\s*Cron\b")


def _clean_value(value: str) -> str:
    return " ".join(str(value or "").split())


def clean_template_name(value: Any) -> str:
    name = _clean_value(str(value or "")).strip()
    if name.lower().endswith(".html"):
        name = name[:-5]
    if not name or not TEMPLATE_NAME_RE.match(name):
        return ""
    return name


def extract_markers(content: str) -> tuple[Optional[str], Optional[str], str]:
    """Split leading marker lines into (subject, template, remaining body)."""
    text = content or ""
    subject: Optional[str] = None
    template: Optional[str] = None
    for _ in range(2):
        match = _MARKER_RE.match(text)
        if not match:
            break
        kind = match.group("kind").strip().lower()
        value = match.group("value")
        if kind == "subject":
            cleaned = _clean_value(value)
            if cleaned and subject is None:
                subject = cleaned
        elif template is None and kind == "template":
            cleaned = clean_template_name(value)
            if cleaned:
                template = cleaned
        text = text[match.end():].lstrip("\r\n")
    return subject, template, text


def cron_payload(text: str) -> tuple[str, bool]:
    """Return ``(inner text, wrapped)`` with the cron header/footer stripped."""
    raw = str(text or "")
    wrapped = False
    match = _WRAP_HEAD_RE.match(raw)
    if match:
        raw = raw[match.end():]
        wrapped = True
    raw = _WRAP_TAIL_RE.sub("", raw)
    return raw.strip(), wrapped


def detect_status(content: str, *, is_cron: Optional[bool] = None) -> str:
    """Infer success/failed for a cron delivery payload; unknown otherwise."""
    payload, wrapped = cron_payload(content)
    if _FAILURE_RE.match(payload):
        return STATUS_FAILED
    if is_cron is None:
        is_cron = wrapped
    if is_cron:
        return STATUS_SUCCESS
    return STATUS_UNKNOWN


# ---------------------------------------------------------------------------
# Markdown → sanitized, inline-styled HTML
# ---------------------------------------------------------------------------

_ALLOWED_TAGS = {
    "p", "br", "hr", "strong", "em", "b", "i", "code", "pre", "blockquote",
    "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "a", "table",
    "thead", "tbody", "tr", "th", "td", "del", "sup", "sub",
}
_VOID_TAGS = {"br", "hr"}
_SAFE_URL_RE = re.compile(r"^(?:https?://|mailto:|hermes://)", re.IGNORECASE)

_STYLES = {
    "p": "margin:0 0 12px 0;line-height:1.6;",
    "h1": "margin:20px 0 10px 0;font-size:22px;line-height:1.35;color:#2d3748;",
    "h2": "margin:18px 0 8px 0;font-size:18px;line-height:1.4;color:#2d3748;",
    "h3": "margin:16px 0 8px 0;font-size:16px;line-height:1.4;color:#2d3748;",
    "h4": "margin:14px 0 6px 0;font-size:15px;line-height:1.4;color:#2d3748;",
    "h5": "margin:12px 0 6px 0;font-size:14px;line-height:1.4;color:#2d3748;",
    "h6": "margin:12px 0 6px 0;font-size:13px;line-height:1.4;color:#4a5568;",
    "a": "color:#3791f5;text-decoration:underline;word-break:break-all;",
    "code": ("font-family:SFMono-Regular,Menlo,Monaco,Consolas,'Liberation Mono','Courier New',monospace;"
             "background:#f8fafc;border:1px solid #e3e5e9;border-radius:4px;padding:2px 5px;font-size:0.85em;"),
    "pre": ("margin:0 0 12px 0;background:#2d3748;color:#e2e8f0;padding:16px;border-radius:6px;"
            "overflow-x:auto;font-size:13px;line-height:1.5;"),
    "blockquote": "margin:0 0 12px 0;padding:4px 12px;border-left:3px solid #cbd5e0;color:#4a5568;",
    "ul": "margin:0 0 12px 0;padding-left:22px;",
    "ol": "margin:0 0 12px 0;padding-left:22px;",
    "li": "margin:2px 0;line-height:1.6;",
    "hr": "border:0;border-top:1px solid #e3e5e9;margin:16px 0;",
    "table": "border-collapse:collapse;width:100%;margin:0 0 12px 0;font-size:14px;",
    "th": "background:#f8fafc;border:1px solid #e3e5e9;padding:6px 10px;text-align:left;font-weight:600;",
    "td": "border:1px solid #e3e5e9;padding:6px 10px;vertical-align:top;",
    "strong": "font-weight:600;",
}
_PRE_CODE_STYLE = "background:transparent;border:0;padding:0;color:inherit;font-size:13px;"


class _StyleSanitizer(HTMLParser):
    """Allowlist sanitizer that also injects Gmail-safe inline styles."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._stack: list[str] = []
        self._pre_depth = 0

    def _style_for(self, tag: str) -> str:
        if tag == "code" and self._pre_depth > 0:
            return _PRE_CODE_STYLE
        return _STYLES.get(tag, "")

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag not in _ALLOWED_TAGS:
            return
        kept: list[tuple[str, str]] = []
        if tag == "a":
            href = dict(attrs).get("href") or ""
            href = href.strip()
            if _SAFE_URL_RE.match(href):
                kept.append(("href", href))
        elif tag == "code":
            cls = dict(attrs).get("class") or ""
            if re.fullmatch(r"language-[A-Za-z0-9_+-]+", cls):
                kept.append(("class", cls))
        style = self._style_for(tag)
        buf = [f"<{tag}"]
        if style:
            buf.append(f' style="{style}"')
        for key, value in kept:
            buf.append(f' {key}="{_html.escape(value, quote=True)}"')
        buf.append(">")
        self.out.append("".join(buf))
        if tag not in _VOID_TAGS:
            self._stack.append(tag)
            if tag == "pre":
                self._pre_depth += 1

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID_TAGS and tag.lower() in _ALLOWED_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID_TAGS or tag not in _ALLOWED_TAGS:
            return
        if tag in self._stack:
            while self._stack:
                top = self._stack.pop()
                if top == "pre":
                    self._pre_depth = max(0, self._pre_depth - 1)
                self.out.append(f"</{top}>")
                if top == tag:
                    break

    def handle_data(self, data: str) -> None:
        self.out.append(_html.escape(data, quote=False))

    def handle_entityref(self, name: str) -> None:
        self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.out.append(f"&#{name};")

    def close(self) -> None:
        super().close()
        while self._stack:
            top = self._stack.pop()
            self.out.append(f"</{top}>")


def sanitize_html(html_text: str) -> str:
    parser = _StyleSanitizer()
    parser.feed(html_text or "")
    parser.close()
    return "".join(parser.out)


_URL_INLINE = re.compile(r"((?:https?|hermes)://[^\s<>\"']+)")
_TRAILING_PUNCT = ".,;:!?。，；：！？、"
_CLOSING_BRACKETS = {")": "(", "]": "[", "}": "{", ">": "<"}

# Short display texts substituted for bare URLs, so percent-encoded deep links
# and tokenized page addresses don't wrap across a whole paragraph.
LINK_LABEL_PROMPT = "点此打开预填对话"
LINK_LABEL_DEFAULT = "打开链接"
_LINK_LABEL_MAX = 28


def _split_url_trailing(url: str) -> tuple[str, str]:
    trailing: list[str] = []
    while url:
        ch = url[-1]
        if ch in _TRAILING_PUNCT:
            trailing.append(ch)
            url = url[:-1]
            continue
        if ch in _CLOSING_BRACKETS and url.count(ch) > url.count(_CLOSING_BRACKETS[ch]):
            trailing.append(ch)
            url = url[:-1]
            continue
        break
    return url, "".join(reversed(trailing))


def link_base_label(url: str, settings: Optional[dict] = None) -> str:
    """Short display label for one bare URL.

    ``hermes://`` deep links read as a prompt-link action; http(s) pages use the
    decoded last path segment when it looks like a file name; everything else
    falls back to a generic label. Labels and the length cap follow *settings*.
    """
    style = style_from_settings(settings)
    prompt_label = style["prompt_label"]
    default_label = style["default_label"]
    label_max = style["label_max"]
    raw = str(url or "")
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
    except Exception:
        return default_label
    if scheme == "hermes":
        return prompt_label
    if scheme not in ("http", "https"):
        return default_label
    segment = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])
    if not segment or "." not in segment:
        return default_label
    if len(segment) > label_max:
        segment = segment[: max(1, label_max - 1)] + "…"
    return segment


class LinkLabeler:
    """Label bare URLs of one email body; repeated labels get a running number."""

    def __init__(self, urls: Iterable[str] = (), settings: Optional[dict] = None):
        self._settings = settings
        self._counts = Counter(link_base_label(url, settings) for url in urls)
        self._seen: Counter = Counter()

    def label(self, url: str) -> str:
        base = link_base_label(url, self._settings)
        if self._counts.get(base, 0) > 1:
            self._seen[base] += 1
            return f"{base} {self._seen[base]}"
        return base


def _rewrite_bare_urls(text: str, replace: Callable[[str, str], str]) -> str:
    """Apply *replace(url, trailing_punct)* to every bare URL.

    Code fences, inline code spans and existing ``[text](url)`` links are left
    alone, so hand-written short links keep their own text.
    """
    md_link = re.compile(r"!?\[[^\]\n]*\]\([^)\s]+(?:\s+[^)\n]*)?\)")

    def _apply(match: re.Match) -> str:
        url, trailing = _split_url_trailing(match.group(1))
        if not url:
            return match.group(0)
        return replace(url, trailing)

    out: list[str] = []
    fenced = False
    for line in str(text or "").split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append(line)
            continue
        if fenced:
            out.append(line)
            continue
        # Inline code spans split the line on backticks; only outside parts linkify.
        parts = line.split("`")
        for index in range(0, len(parts), 2):
            part = parts[index]
            held: list[str] = []

            def _hold(match: re.Match) -> str:
                held.append(match.group(0))
                return f"\x00{len(held) - 1}\x00"

            part = md_link.sub(_hold, part)
            part = re.sub(r"<((?:https?|hermes)://[^>\s]+)>", r"\1", part)
            part = _URL_INLINE.sub(_apply, part)
            for i, kept in enumerate(held):
                part = part.replace(f"\x00{i}\x00", kept)
            parts[index] = part
        out.append("`".join(parts))
    return "\n".join(out)


def _bare_urls(text: str) -> list[str]:
    """Every bare URL that ``_rewrite_bare_urls`` would touch, in body order."""
    found: list[str] = []

    def _collect(url: str, trailing: str) -> str:
        found.append(url)
        return url + trailing

    _rewrite_bare_urls(text, _collect)
    return found


def _escape_md_label(label: str) -> str:
    return re.sub(r"([\\\[\]()*_`<>])", r"\\\1", label)


def _linkify_markdown(text: str, settings: Optional[dict] = None) -> str:
    """Turn bare URLs into Markdown links with short display text."""
    source = str(text or "")
    labeler = LinkLabeler(_bare_urls(source), settings)

    def _replace(url: str, trailing: str) -> str:
        return f"[{_escape_md_label(labeler.label(url))}]({url}){trailing}"

    return _rewrite_bare_urls(source, _replace)


def _neutralize_raw_html(text: str) -> str:
    """Escape raw HTML tags so only Markdown generates markup."""
    return re.sub(r"<(?=[A-Za-z/!?])", "&lt;", text)


def markdown_to_html(text: str, settings: Optional[dict] = None) -> str:
    """Render Markdown to sanitized inline-styled HTML (tables, code, links)."""
    import markdown as _markdown  # lazy: optional dependency

    prepared = _linkify_markdown(str(text or "").replace("\r\n", "\n").replace("\r", "\n"), settings)
    prepared = _neutralize_raw_html(prepared)
    converter = _markdown.Markdown(
        extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
        output_format="html",
    )
    raw_html = converter.convert(prepared)
    return sanitize_html(raw_html)


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def template_dirs(template_dir: Optional[str] = None) -> list[Path]:
    dirs: list[Path] = []
    if template_dir:
        dirs.append(Path(template_dir).expanduser())
    home = os.environ.get("HERMES_HOME") or ""
    if not home:
        try:
            from hermes_constants import get_hermes_home  # type: ignore
            home = str(get_hermes_home())
        except Exception:
            home = str(Path.home() / ".hermes")
    dirs.append(Path(home) / "email-templates")
    dirs.append(Path(__file__).resolve().parent / "templates")
    seen: set[str] = set()
    unique: list[Path] = []
    for d in dirs:
        key = str(d)
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def find_template(name: str, dirs: list[Path]) -> Optional[Path]:
    clean = clean_template_name(name)
    if not clean:
        return None
    filename = f"{clean}.html"
    for directory in dirs:
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return None


def select_template(explicit: str, status: str, dirs: list[Path]) -> Optional[Path]:
    """Explicit name first, then status variant, then default."""
    candidates: list[str] = []
    if clean_template_name(explicit):
        candidates.append(clean_template_name(explicit))
    if status == STATUS_SUCCESS:
        candidates.append("job-success")
    elif status == STATUS_FAILED:
        candidates.append("job-failed")
    candidates.append("default")
    for name in candidates:
        path = find_template(name, dirs)
        if path:
            if name != (clean_template_name(explicit) or name):
                logger.debug("[EmailTemplate] %r not found; using %s", explicit, path.name)
            return path
    return None


def _record_render(entry: dict[str, Any]) -> None:
    """Best-effort append to the render log; never breaks an outgoing mail."""
    mod = _load_settings_module()
    if mod is None:
        return
    try:
        mod.record_render(entry)
    except Exception:
        pass


def template_source_label(path: Path) -> str:
    """Human label for where a template file came from."""
    home: Optional[Path] = None
    mod = _load_settings_module()
    if mod is not None:
        try:
            home = Path(mod.hermes_home())
        except Exception:
            home = None
    if home is None:
        env = os.environ.get("HERMES_HOME", "").strip()
        home = Path(env) if env else Path.home() / ".hermes"
    try:
        if path.parent == home / "email-templates":
            return "用户模板"
        if path.parent == Path(__file__).resolve().parent / "templates":
            return "内置模板"
    except Exception:
        pass
    return "额外目录"


def _jinja_env(loader=None):
    from jinja2.sandbox import SandboxedEnvironment
    kwargs: dict[str, Any] = {"autoescape": True}
    if loader is not None:
        kwargs["loader"] = loader
    return SandboxedEnvironment(**kwargs)


def render_with_template_detail(path: Path, context: dict[str, Any]) -> tuple[Optional[str], str]:
    """Render a template file; returns (html, error) instead of only logging."""
    try:
        from jinja2 import FileSystemLoader
    except Exception:
        logger.debug("[EmailTemplate] jinja2 unavailable; using fallback renderer")
        return None, "jinja2 不可用"
    try:
        env = _jinja_env(FileSystemLoader(str(path.parent)))
        template = env.get_template(path.name)
        return template.render(**context), ""
    except Exception as exc:
        logger.warning("[EmailTemplate] template %s failed: %s", path.name, exc)
        return None, f"模板 {path.name} 渲染失败：{type(exc).__name__}: {exc}"


def render_with_template(path: Path, context: dict[str, Any]) -> Optional[str]:
    html, _error = render_with_template_detail(path, context)
    return html


def build_render_context(
    text: str,
    *,
    status: str = STATUS_UNKNOWN,
    subject: str = "",
    job_name: str = "",
    job_id: str = "",
    settings: Optional[dict] = None,
    template_name: str = "",
) -> tuple[Optional[dict[str, Any]], str]:
    """Build the template variables; returns (context, error)."""
    if status not in STATUS_ICONS:
        status = STATUS_UNKNOWN
    style = style_from_settings(settings)
    # The cron wrapper (header/footer) is chrome; render only the payload inside it.
    payload, wrapped = cron_payload(text)
    source = payload if wrapped else str(text or "")
    try:
        content_html = markdown_to_html(source, settings)
    except Exception as exc:
        logger.warning("[EmailTemplate] markdown render failed: %s", exc)
        return None, f"正文渲染失败：{exc}"
    now = _now()
    icon = style["icons"].get(status, "")
    if status == STATUS_UNKNOWN:
        title = subject.strip() or style["titles"][STATUS_UNKNOWN]
    else:
        title = style["titles"][status]
    context = {
        "content": _safe_markup(content_html),
        "content_text": source,
        "subject": subject or "",
        "title": title,
        "status": status,
        "icon": icon,
        "job_name": job_name or "",
        "job_id": job_id or "",
        "name": job_name or "",
        "date": now.strftime("%Y-%m-%d"),
        "datetime": now.strftime("%Y-%m-%d %H:%M"),
        "time": now.strftime("%H:%M"),
        "template_name": template_name,
        "footer_text": style["footer_text"],
    }
    return context, ""


def render_email_html(
    text: str,
    *,
    template_name: str = "",
    status: str = STATUS_UNKNOWN,
    subject: str = "",
    job_name: str = "",
    job_id: str = "",
    template_dir: Optional[str] = None,
    fallback: Optional[Callable[[str], str]] = None,
    settings: Optional[dict] = None,
    log: bool = True,
) -> str:
    """Render the outbound body through the best matching template.

    Any failure (missing template engine, broken template, invalid name) falls
    back to *fallback* so mail still goes out. *settings* drives icons, titles,
    link labels and footer text; *log* records the outcome in the render log.
    """
    requested = clean_template_name(template_name)
    effective_status = status if status in STATUS_ICONS else STATUS_UNKNOWN
    record = {"subject": subject or "", "requested": requested, "status": effective_status,
              "job_id": job_id or ""}
    context, error = build_render_context(
        text, status=status, subject=subject, job_name=job_name, job_id=job_id,
        settings=settings, template_name=requested)
    if context is None:
        if log:
            _record_render({**record, "ok": False, "used": "", "source": "", "error": error})
        return _fallback(fallback, text)

    dirs = template_dirs(template_dir)
    path = select_template(template_name, context["status"], dirs)
    if path is None:
        if log:
            _record_render({**record, "ok": False, "used": "", "source": "", "error": "找不到可用模板"})
        return _fallback(fallback, text)

    context["template_name"] = path.stem
    rendered, err = render_with_template_detail(path, context)
    if not rendered:
        if log:
            _record_render({**record, "ok": False, "used": path.name,
                            "source": template_source_label(path), "error": err or "模板渲染失败"})
        return _fallback(fallback, text)
    if log:
        _record_render({**record, "ok": True, "used": path.name,
                        "source": template_source_label(path), "error": ""})
    logger.info("[EmailTemplate] rendered with %s (status=%s)", path.name, context["status"])
    return rendered


def render_email_html_source(
    html_source: str,
    text: str,
    *,
    template_name: str = "",
    status: str = STATUS_UNKNOWN,
    subject: str = "",
    job_name: str = "",
    job_id: str = "",
    settings: Optional[dict] = None,
) -> tuple[Optional[str], str]:
    """Render an in-memory template string (preview for unsaved edits)."""
    context, error = build_render_context(
        text, status=status, subject=subject, job_name=job_name, job_id=job_id,
        settings=settings, template_name=clean_template_name(template_name))
    if context is None:
        return None, error
    try:
        env = _jinja_env()
        return env.from_string(str(html_source or "")).render(**context), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _safe_markup(value: str):
    try:
        from markupsafe import Markup
        return Markup(value)
    except Exception:
        return value


def _now():
    try:
        from hermes_time import now as _hermes_now
        return _hermes_now()
    except Exception:
        from datetime import datetime
        return datetime.now()


def _fallback(fallback: Optional[Callable[[str], str]], text: str) -> str:
    if fallback is not None:
        return fallback(text)
    return simple_html_body(text)


def plain_text_urls(text: str) -> list[str]:
    """Bare URLs in plain text, in order of appearance (no code/link parsing)."""
    urls: list[str] = []
    for line in str(text or "").split("\n"):
        for match in _URL_INLINE.finditer(line):
            url, _ = _split_url_trailing(match.group(1))
            if url:
                urls.append(url)
    return urls


def simple_html_body(text: str, settings: Optional[dict] = None) -> str:
    """Legacy single-style renderer (escaped lines, linkified URLs)."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    labeler = LinkLabeler(plain_text_urls(raw), settings)

    def _linkify(line: str) -> str:
        out: list[str] = []
        pos = 0
        for match in _URL_INLINE.finditer(line):
            out.append(_html.escape(line[pos:match.start()], quote=False))
            url, trailing = _split_url_trailing(match.group(1))
            if url:
                href = _html.escape(url, quote=True)
                label = _html.escape(labeler.label(url), quote=False)
                out.append(f'<a href="{href}" style="color:#1a73e8;text-decoration:underline;'
                           f'word-break:break-all">{label}</a>')
            out.append(_html.escape(trailing, quote=False))
            pos = match.end()
        out.append(_html.escape(line[pos:], quote=False))
        return "".join(out)

    body = "<br>".join(_linkify(line) for line in raw.split("\n"))
    return (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Arial,sans-serif;'
        f'font-size:14px;line-height:1.6;color:#222">{body}</div>'
    )
