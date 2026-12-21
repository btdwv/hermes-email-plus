"""Unit tests for email-plus (stdlib unittest, no pytest needed).

Run from the Hermes source/install root:
  HERMES_SRC=<Hermes install dir> HERMES_HOME=<Hermes data dir> \
      <python> <plugin dir>/tests/test_email_plus.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
_HERMES_SRC = os.environ.get("HERMES_SRC") or "/opt/hermes"
if _HERMES_SRC not in sys.path:
    sys.path.insert(0, _HERMES_SRC)

# Keep renders from the test suite out of the live render log (HERMES_HOME is
# re-pointed at a throwaway directory; the bundled templates are still found
# via the plugin directory).
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="email-plus-test-home-")

from gateway.config import PlatformConfig  # noqa: E402
from plugins.platforms.email import adapter as email_base  # noqa: E402

_spec = importlib.util.spec_from_file_location("email_plus_adapter_under_test", ROOT / "adapter.py")
plugin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugin)

_spec_n = importlib.util.spec_from_file_location("email_plus_notify_under_test", ROOT / "notify.py")
notify_mod = importlib.util.module_from_spec(_spec_n)
_spec_n.loader.exec_module(notify_mod)

ENV = {
    "EMAIL_ADDRESS": "me@example.com",
    "EMAIL_PASSWORD": "test-secret",
    "EMAIL_IMAP_HOST": "imap.example.com",
    "EMAIL_SMTP_HOST": "smtp.example.com",
}


def _adapter(**kwargs):
    with patch.dict(os.environ, ENV, clear=False):
        a = plugin.EmailPlusAdapter(PlatformConfig(enabled=True, extra={}), **kwargs)
    a._smtp_send = MagicMock()
    return a


def _last_msg(adapter):
    return adapter._smtp_send.call_args.args[0]


def _content_types(msg):
    return [part.get_content_type() for part in msg.walk()]


def _html_body(msg):
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            return part.get_payload(decode=True).decode("utf-8", "replace")
    raise AssertionError("message has no text/html part")


def _plain_body(msg):
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            return part.get_payload(decode=True).decode("utf-8", "replace")
    raise AssertionError("message has no text/plain part")


class EmailPlusTests(unittest.TestCase):
    def test_job_id_subject_and_fresh_thread(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "nightly-report"}):
            res = asyncio.run(adapter.send(
                "me@example.com",
                "Cronjob Response: nightly-report\n(job_id: abc123)\n-------------\n\nbody text",
                metadata={"job_id": "abc123"}))
        self.assertTrue(res.success)
        msg = _last_msg(adapter)
        self.assertEqual(msg["Subject"], "[Hermes] ✅ nightly-report")
        self.assertIsNone(msg["In-Reply-To"])
        self.assertIsNone(msg["References"])

    def test_body_header_fallback_without_metadata(self):
        adapter = _adapter()
        asyncio.run(adapter.send(
            "me@example.com",
            "Cronjob Response: legacy-job\n(job_id: x)\n-------------\n\nhello"))
        self.assertEqual(_last_msg(adapter)["Subject"], "[Hermes] ✅ legacy-job")

    def test_job_id_without_job_record_falls_back_to_header(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value=None):
            asyncio.run(adapter.send(
                "me@example.com", "Cronjob Response: orphan-job\n---\nhello",
                metadata={"job_id": "missing"}))
        self.assertEqual(_last_msg(adapter)["Subject"], "[Hermes] ✅ orphan-job")

    def test_non_cron_reply_unchanged(self):
        adapter = _adapter()
        adapter._thread_context["friend@example.com"] = {"subject": "Hello", "message_id": "<orig@example.com>"}
        with patch.object(plugin, "_cron_job", return_value=None):
            asyncio.run(adapter.send("friend@example.com", "just replying"))
        msg = _last_msg(adapter)
        self.assertEqual(msg["Subject"], "Re: Hello")
        self.assertEqual(msg["In-Reply-To"], "<orig@example.com>")
        self.assertEqual(msg["References"], "<orig@example.com>")

    def test_job_level_subject_override_and_placeholders(self):
        adapter = _adapter(subject_template="[{name}] {id}")
        with patch.object(plugin, "_cron_job",
                          return_value={"name": "j", "email_subject": "Digest {date}"}):
            asyncio.run(adapter.send("me@example.com", "Cronjob Response: j\n---\nx",
                                     metadata={"job_id": "jid"}))
        subject = _last_msg(adapter)["Subject"]
        self.assertRegex(subject, r"^✅ Digest \d{4}-\d{2}-\d{2}$")

    def test_template_placeholders(self):
        adapter = _adapter(subject_template="{name}:{id}")
        with patch.object(plugin, "_cron_job", return_value={"name": "my-job"}):
            asyncio.run(adapter.send("me@example.com", "Cronjob Response: my-job\n---\nx",
                                     metadata={"job_id": "job-9"}))
        self.assertEqual(_last_msg(adapter)["Subject"], "✅ my-job:job-9")

    def test_header_injection_is_collapsed(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job",
                          return_value={"name": "x", "email_subject": "Ok\r\nBcc: evil@example.com"}):
            asyncio.run(adapter.send("me@example.com", "Cronjob Response: x\n---\nx",
                                     metadata={"job_id": "j"}))
        msg = _last_msg(adapter)
        self.assertIsNone(msg["Bcc"])
        self.assertNotIn("\n", msg["Subject"])
        self.assertEqual(msg["Subject"], "✅ Ok Bcc: evil@example.com")

    def test_non_ascii_subject_serializes(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "每日报告"}):
            asyncio.run(adapter.send("me@example.com", "Cronjob Response: 每日报告\n---\nx",
                                     metadata={"job_id": "j"}))
        msg = _last_msg(adapter)
        self.assertEqual(msg["Subject"], "[Hermes] ✅ 每日报告")
        raw = msg.as_string()
        self.assertIn("=?utf-8?", raw)

    def test_no_cron_markers_keeps_default(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value=None):
            asyncio.run(adapter.send("me@example.com", "plain message"))
        self.assertEqual(_last_msg(adapter)["Subject"], "Re: Hermes Agent")

    def test_subject_marker_sets_header_and_strips_line(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value=None):
            res = asyncio.run(adapter.send(
                "friend@example.com", "[[subject: 自定义主题]]\nhello body\nsecond line"))
        self.assertTrue(res.success)
        msg = _last_msg(adapter)
        self.assertEqual(msg["Subject"], "自定义主题")
        self.assertIsNone(msg["In-Reply-To"])
        self.assertIsNone(msg["References"])
        self.assertIn("hello body", plugin._message_text(msg))
        self.assertNotIn("[[subject", plugin._message_text(msg))

    def test_marker_wins_over_cron_header(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "job-a"}):
            asyncio.run(adapter.send(
                "me@example.com", "[[subject: 指定标题]]\nCronjob Response: job-a\n---\nbody"))
        self.assertEqual(_last_msg(adapter)["Subject"], "指定标题")

    def test_marker_case_and_spacing_tolerant(self):
        subj, body = plugin.extract_subject_marker("  [[ Subject :  My  Title  ]]  \nline1")
        self.assertEqual(subj, "My Title")
        self.assertEqual(body, "line1")

    def test_cron_body_is_html_with_clickable_links(self):
        adapter = _adapter()
        url = "hermes://open/prompt-link?text=abc&k=key"
        with patch.object(plugin, "_cron_job", return_value={"name": "links"}):
            asyncio.run(adapter.send(
                "me@example.com",
                f"Cronjob Response: links\n---\n打开 {url}。\nhttps://example.com/a?x=1&y=2",
                metadata={"job_id": "links"}))
        msg = _last_msg(adapter)
        types = _content_types(msg)
        self.assertIn("multipart/alternative", types)
        self.assertIn("text/html", types)
        self.assertIn("text/plain", types)
        self.assertEqual(types.count("text/html"), 1)
        html = _html_body(msg)
        escaped = url.replace("&", "&amp;")
        self.assertIn(f'<a style="color:#3791f5;text-decoration:underline;word-break:break-all;" href="{escaped}">点此打开预填对话</a>。', html)
        self.assertIn('href="https://example.com/a?x=1&amp;y=2">打开链接</a>', html)
        self.assertNotIn(f">{escaped}</a>", html)
        self.assertIn("任务成功", html)
        self.assertIn("✅", html)
        self.assertNotIn("Cronjob Response:", html)
        self.assertIn(url, _plain_body(msg))

    def test_non_cron_body_is_html_and_escapes_markup(self):
        adapter = _adapter()
        adapter._thread_context["friend@example.com"] = {"subject": "Hello", "message_id": "<orig@example.com>"}
        with patch.object(plugin, "_cron_job", return_value=None):
            asyncio.run(adapter.send("friend@example.com", "hello <world> & friends"))
        msg = _last_msg(adapter)
        types = _content_types(msg)
        self.assertIn("multipart/alternative", types)
        self.assertIn("text/html", types)
        self.assertIn("text/plain", types)
        self.assertIn("hello &lt;world&gt; &amp; friends", _html_body(msg))
        self.assertIn("hello <world> & friends", _plain_body(msg))

    def test_render_html_body_keeps_trailing_punctuation_outside_link(self):
        html = plugin.render_html_body("见（https://example.com/doc）和 https://example.com/path。")
        self.assertIn('href="https://example.com/doc"', html)
        self.assertIn("</a>）和 ", html)
        self.assertIn('href="https://example.com/path"', html)
        self.assertIn("</a>。", html)

    def test_link_labels_shorten_bare_urls(self):
        tpl = plugin._template
        url = "http://example.com:52802/p/tok/%E4%BD%93%E6%A3%80%E6%8A%A5%E5%91%8A.html"
        html = tpl.markdown_to_html(
            f"报告：{url}\n"
            "链接：[报告页](https://example.com/keep.html) 与 `https://example.com/code?q=1`\n"
            "hermes://open/prompt-link?text=abc&k=key")
        self.assertIn(f'href="{url}">体检报告.html</a>', html)
        self.assertIn('href="https://example.com/keep.html">报告页</a>', html)
        self.assertIn(">https://example.com/code?q=1</code>", html)
        self.assertIn(">点此打开预填对话</a>", html)
        self.assertNotIn(f">{url}</a>", html)
        self.assertNotIn("prompt-link?text=abc&amp;k=key</a>", html)

    def test_link_labels_number_duplicates(self):
        tpl = plugin._template
        body = "https://example.com/a?x=1 和 https://example.com/b?x=2"
        html = tpl.markdown_to_html(body)
        self.assertIn('href="https://example.com/a?x=1">打开链接 1</a>', html)
        self.assertIn('href="https://example.com/b?x=2">打开链接 2</a>', html)
        # Fallback inline renderer stays in sync with the template renderer.
        fb = plugin.render_html_body(body)
        self.assertIn('href="https://example.com/a?x=1"', fb)
        self.assertIn(">打开链接 1</a>", fb)
        self.assertIn(">打开链接 2</a>", fb)
        # Same file name twice also gets a running number.
        second = tpl.markdown_to_html("https://a.example/x/r.html 与 https://b.example/y/r.html")
        self.assertIn(">r.html 1</a>", second)
        self.assertIn(">r.html 2</a>", second)

    def test_self_check_passes_on_current_bundled_adapter(self):
        ok, detail = plugin.self_check()
        self.assertTrue(ok, detail)
        self.assertEqual(detail, "")


    def test_attachment_followup_reuses_subject_and_threads(self):
        import tempfile
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "report-job"}):
            res = asyncio.run(adapter.send("me@example.com", "Cronjob Response: report-job\n---\nbody",
                                           metadata={"job_id": "jid"}))
        first = adapter._smtp_send.call_args_list[-1].args[0]
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as fh:
            fh.write(b"attachment body")
            path = fh.name
        try:
            asyncio.run(adapter.send_document("me@example.com", path, caption="",
                                              metadata={"notify": True}))
            msg = adapter._smtp_send.call_args_list[-1].args[0]
            self.assertEqual(msg["Subject"], "[Hermes] ✅ report-job")
            self.assertEqual(msg["In-Reply-To"], res.message_id)
            self.assertTrue(msg.is_multipart())
            part = next(p for p in msg.walk() if p.get_filename())
            self.assertEqual(part.get_content_type(), "text/plain")
        finally:
            os.unlink(path)

    def test_attachment_without_cron_metadata_ignores_cached_subject(self):
        import tempfile
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "report-job"}):
            asyncio.run(adapter.send("me@example.com", "Cronjob Response: report-job\n---\nbody",
                                     metadata={"job_id": "jid"}))
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as fh:
            fh.write(b"attachment body")
            path = fh.name
        try:
            asyncio.run(adapter.send_document("me@example.com", path, caption="", metadata=None))
            msg = adapter._smtp_send.call_args_list[-1].args[0]
            self.assertNotEqual(msg["Subject"], "[Hermes] report-job")
            self.assertIsNone(msg["In-Reply-To"])
        finally:
            os.unlink(path)

    def test_attachment_mime_type_and_chinese_filename(self):
        import email.policy
        import tempfile
        adapter = _adapter()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "报告.pdf"
            path.write_bytes(b"%PDF-1.4 test")
            asyncio.run(adapter.send_document(
                "me@example.com", str(path), caption="[[subject: 文件]]\n正文",
                file_name="测试 报告.pdf", metadata=None))
        msg = adapter._smtp_send.call_args_list[-1].args[0]
        part = next(p for p in msg.walk() if p.get_filename())
        self.assertEqual(part.get_content_type(), "application/pdf")
        self.assertEqual(part.get_filename(), "测试 报告.pdf")
        raw = msg.as_bytes(policy=email.policy.SMTP).decode("utf-8", "replace")
        self.assertIn("filename*=utf-8''%E6%B5%8B%E8%AF%95%20%E6%8A%A5%E5%91%8A.pdf", raw)

    def test_send_image_file_uses_subject_marker(self):
        import tempfile
        adapter = _adapter()
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            fh.write(b"\x89PNG\r\n")
            path = fh.name
        try:
            res = asyncio.run(adapter.send_image_file(
                "me@example.com", path, caption="[[subject: 图片标题]]\n图片说明"))
            msg = adapter._smtp_send.call_args_list[-1].args[0]
            self.assertTrue(res.success)
            self.assertEqual(msg["Subject"], "图片标题")
            self.assertTrue(any(p.get_filename() for p in msg.walk()))
        finally:
            os.unlink(path)

    def test_send_multiple_images_uses_cached_subject(self):
        import tempfile
        from urllib.parse import quote
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "batch-job"}):
            res = asyncio.run(adapter.send("me@example.com", "Cronjob Response: batch-job\n---\nbody",
                                           metadata={"job_id": "jid"}))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            fh.write(b"\x89PNG\r\n")
            path = fh.name
        try:
            asyncio.run(adapter.send_multiple_images(
                "me@example.com", [(f"file://{quote(path)}", "")], metadata={"notify": True}))
            msg = adapter._smtp_send.call_args_list[-1].args[0]
            self.assertEqual(msg["Subject"], "[Hermes] ✅ batch-job")
            self.assertEqual(msg["In-Reply-To"], res.message_id)
            self.assertTrue(any(p.get_filename() for p in msg.walk()))
        finally:
            os.unlink(path)

    def test_resolve_subject_uses_cron_context_when_metadata_lacks_job_id(self):
        with patch.object(plugin, "_cron_job", return_value=None), \
                patch.object(plugin, "_context_cron_job", return_value={"id": "ctx-id", "name": "ctx-job"}):
            self.assertEqual(plugin.resolve_subject("[Hermes] {name}", content="", metadata={}),
                             "✅ [Hermes] ctx-job")


class TemplateTests(unittest.TestCase):
    def _custom(self, tmp, name, body):
        path = Path(tmp) / f"{name}.html"
        path.write_text(body, encoding="utf-8")
        return path

    def test_markers_parse_both_orders_and_ignore_unsafe_names(self):
        subj, tmpl, body = plugin.extract_markers(
            "[[template: report]]\n[[subject: 我的标题]]\n正文")
        self.assertEqual(subj, "我的标题")
        self.assertEqual(tmpl, "report")
        self.assertEqual(body, "正文")
        subj, tmpl, body = plugin.extract_markers(
            "[[ subject : 标题 ]]\n[[template: ../evil]]\n正文")
        self.assertEqual(subj, "标题")
        self.assertIsNone(tmpl)
        self.assertEqual(body, "正文")

    def test_status_detection(self):
        t = plugin._template
        self.assertIsNotNone(t)
        self.assertEqual(t.detect_status("Cronjob Response: j\n---\n✅ 完成"), "success")
        self.assertEqual(
            t.detect_status("Cronjob Response: j\n---\n⚠️ Cron 'j' failed: boom"), "failed")
        self.assertEqual(
            t.detect_status("⚠️ Cron 'j' failed: boom\n\nTo stop or manage this job, send me a new message"), "failed")
        self.assertEqual(t.detect_status("just a chat reply"), "unknown")

    def test_markdown_tables_code_and_sanitization(self):
        t = plugin._template
        html = t.markdown_to_html(
            "| 列 | 值 |\n|---|---|\n| a | 1 |\n\n```js\nconst x = 1;\n```\n\n"
            "<script>alert(1)</script> [坏](javascript:alert(1)) [好](https://example.com)")
        self.assertIn("<table", html)
        self.assertIn("<td", html)
        self.assertIn("<pre", html)
        self.assertIn("language-js", html)
        self.assertNotIn("<script", html.lower())
        self.assertNotIn("javascript:", html.lower())
        self.assertIn('href="https://example.com"', html)

    def test_failed_cron_mail_uses_red_cross_and_failed_template(self):
        adapter = _adapter()
        with patch.object(plugin, "_cron_job", return_value={"name": "ddns"}):
            asyncio.run(adapter.send(
                "me@example.com",
                "Cronjob Response: ddns\n---\n⚠️ Cron 'ddns' failed: script exited with code 1",
                metadata={"job_id": "j-fail"}))
        msg = _last_msg(adapter)
        self.assertEqual(msg["Subject"], "[Hermes] ❌ ddns")
        html = _html_body(msg)
        self.assertIn("任务失败", html)
        self.assertIn("❌", html)
        self.assertNotIn("任务成功", html)

    def test_explicit_template_marker_and_job_field(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self._custom(tmp, "brand", "<html><body>BRAND {{ title }} {{ icon }} {{ name }} {{ content }}</body></html>")
            adapter = _adapter(template_dir=tmp)
            res = asyncio.run(adapter.send(
                "friend@example.com", "[[subject: 周报]]\n[[template: brand]]\n**正文**"))
            self.assertTrue(res.success)
            html = _html_body(adapter._smtp_send.call_args.args[0])
            self.assertIn("BRAND", html)
            self.assertIn("<strong", html)
            self.assertIn("周报", html)
            adapter2 = _adapter(template_dir=tmp)
            with patch.object(plugin, "_cron_job",
                              return_value={"name": "j", "email_template": "brand"}):
                asyncio.run(adapter2.send(
                    "me@example.com", "Cronjob Response: j\n---\n内容",
                    metadata={"job_id": "j1"}))
            msg = adapter2._smtp_send.call_args.args[0]
            self.assertEqual(msg["Subject"], "[Hermes] ✅ j")
            self.assertIn("BRAND", _html_body(msg))
            self.assertIn("任务成功", _html_body(msg))

    def test_broken_template_falls_back_to_inline_renderer(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self._custom(tmp, "broken", "{% if %}oops")
            adapter = _adapter(default_template="broken", template_dir=tmp)
            with patch.object(plugin, "_cron_job", return_value=None):
                res = asyncio.run(adapter.send("friend@example.com", "plain hello"))
            self.assertTrue(res.success)
            html = _html_body(adapter._smtp_send.call_args.args[0])
            self.assertIn("plain hello", html)
            self.assertNotIn("oops", html)

    def test_status_template_variants_exist_and_default_used_for_plain_send(self):
        t = plugin._template
        success = t.render_email_html("## 结果\n\n完成", status="success", job_name="任务甲",
                                      job_id="j1", subject="")
        failed = t.render_email_html("⚠️ 失败", status="failed", job_name="任务乙",
                                     job_id="j2", subject="")
        plain = t.render_email_html("普通通知", status="unknown", subject="周报标题")
        self.assertIn("任务成功", success)
        self.assertIn("✅", success)
        self.assertIn("任务甲", success)
        self.assertIn("<h2", success)
        self.assertIn("任务失败", failed)
        self.assertIn("❌", failed)
        self.assertIn("周报标题", plain)
        self.assertNotIn("任务成功", plain)

    def test_register_passes_template_settings(self):
        captured = {}

        class FakeCtx:
            def get_config(self, key, default=None):
                return {"template": "brand", "template_dir": "/tmp/et"}.get(key, default)

            def register_platform(self, **fields):
                captured.update(fields)

        with patch.object(plugin, "self_check", return_value=(True, "")), \
                patch.object(plugin, "_mark_ok"):
            plugin.register(FakeCtx())
        with patch.dict(os.environ, ENV, clear=False):
            adapter = captured["adapter_factory"](PlatformConfig(enabled=True, extra={}))
        self.assertEqual(adapter._default_template, "brand")
        self.assertEqual(adapter._template_dir, "/tmp/et")


class NotifyTests(unittest.TestCase):
    def test_notify_dedup_and_reset(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(notify_mod, "_home", return_value=Path(tmp)):
                sent = []
                with patch.object(notify_mod, "_send_smtp",
                                  side_effect=lambda to, subj, body: sent.append((to, subj, body))):
                    with patch.dict(os.environ, {"EMAIL_HOME_ADDRESS": "ops@example.com"}, clear=False):
                        self.assertTrue(notify_mod.notify_failure("broken A"))
                        self.assertFalse(notify_mod.notify_failure("broken A"))
                        self.assertEqual(len(sent), 1)
                        self.assertIn("不兼容", sent[0][1])
                        self.assertIn("broken A", sent[0][2])
                        self.assertTrue(notify_mod.notify_failure("broken B"))
                        self.assertEqual(len(sent), 2)
                        notify_mod.mark_ok()
                        self.assertTrue(notify_mod.notify_failure("broken B"))
                        self.assertEqual(len(sent), 3)


class RegistrationTests(unittest.TestCase):
    def test_register_overrides_email_adapter_and_preserves_metadata(self):
        captured = {}

        class FakeCtx:
            def get_config(self, key, default=None):
                return default

            def register_platform(self, **fields):
                captured.update(fields)

        plugin.register(FakeCtx())
        self.assertEqual(captured.get("name"), "email")
        factory = captured.get("adapter_factory")
        self.assertIsNotNone(factory)
        with patch.dict(os.environ, ENV, clear=False):
            a = factory(PlatformConfig(enabled=True, extra={}))
        self.assertIsInstance(a, plugin.EmailPlusAdapter)
        self.assertIn("EMAIL_ADDRESS", captured.get("required_env") or [])
        self.assertEqual(captured.get("allowed_users_env"), "EMAIL_ALLOWED_USERS")
        self.assertTrue(callable(captured.get("standalone_sender_fn")))
        self.assertIsNotNone(captured.get("target_ref_syntax_fn"))

    def test_register_falls_back_when_self_check_fails(self):
        captured = {}
        alerts = []

        class FakeCtx:
            def get_config(self, key, default=None):
                return default

            def register_platform(self, **fields):
                captured.update(fields)

            def register_system_prompt_section(self, *a, **k):
                raise AssertionError("prompt section must not register on fallback")

        with patch.object(plugin, "self_check", return_value=(False, "drift")), \
                patch.object(plugin, "_alert", side_effect=alerts.append):
            plugin.register(FakeCtx())
        self.assertEqual(captured, {})
        self.assertEqual(alerts, ["drift"])

    def test_register_registers_prompt_section_on_success(self):
        sections = {}

        class FakeCtx:
            def get_config(self, key, default=None):
                return default

            def register_platform(self, **fields):
                pass

            def register_system_prompt_section(self, sid, content, **kw):
                sections[sid] = content

        with patch.object(plugin, "self_check", return_value=(True, "")), \
                patch.object(plugin, "_mark_ok"):
            plugin.register(FakeCtx())
        self.assertIn("email-plus", sections)
        self.assertIn("[[subject:", sections["email-plus"])

    def test_register_enables_standalone_media_policy(self):
        captured = {}

        class FakeCtx:
            def get_config(self, key, default=None):
                return default

            def register_platform(self, **fields):
                captured.update(fields)

        with patch.object(plugin, "self_check", return_value=(True, "")), \
                patch.object(plugin, "_mark_ok"):
            plugin.register(FakeCtx())
        policy = captured.get("standalone_send")
        self.assertIsNotNone(policy)
        self.assertTrue(policy.media)
        self.assertTrue(policy.text_direct)


class StandaloneTests(unittest.TestCase):
    def test_standalone_uses_cron_header_subject(self):
        sent = {}

        class FakeServer:
            def login(self, *a, **k):
                pass

            def send_message(self, msg):
                sent["msg"] = msg

            def quit(self):
                pass

        def fake_open_smtp(*a, **k):
            return FakeServer()

        sender = plugin._make_standalone_send("[Hermes] {name}")
        with patch.dict(os.environ, ENV, clear=False), \
                patch.object(email_base, "_open_smtp", side_effect=fake_open_smtp):
            res = asyncio.run(sender(
                PlatformConfig(enabled=True, extra={"address": "me@example.com"}),
                "me@example.com",
                "Cronjob Response: standalone-job\n(job_id: s1)\n---\nbody"))
        self.assertTrue(res.get("success"))
        self.assertEqual(sent["msg"]["Subject"], "✅ [Hermes] standalone-job")

    def test_standalone_subject_marker(self):
        sent = {}

        class FakeServer:
            def login(self, *a, **k):
                pass

            def send_message(self, msg):
                sent["msg"] = msg

            def quit(self):
                pass

        sender = plugin._make_standalone_send("[Hermes] {name}")
        with patch.dict(os.environ, ENV, clear=False), \
                patch.object(email_base, "_open_smtp", side_effect=lambda *a, **k: FakeServer()):
            res = asyncio.run(sender(
                PlatformConfig(enabled=True, extra={"address": "me@example.com"}),
                "friend@example.com", "[[subject: 手动主题]]\nhello"))
        self.assertTrue(res.get("success"))
        self.assertEqual(sent["msg"]["Subject"], "手动主题")
        self.assertIn("hello", plugin._message_text(sent["msg"]))
        self.assertNotIn("[[subject", plugin._message_text(sent["msg"]))
        self.assertEqual(_content_types(sent["msg"]), ["multipart/alternative", "text/plain", "text/html"])
        self.assertNotIn("[[subject", _plain_body(sent["msg"]))
        self.assertIn("hello", _plain_body(sent["msg"]))

    def test_standalone_attaches_media_with_subject(self):
        import tempfile
        sent = {}

        class FakeServer:
            def login(self, *a, **k):
                pass

            def send_message(self, msg):
                sent["msg"] = msg

            def quit(self):
                pass

        sender = plugin._make_standalone_send("[Hermes] {name}")
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as fh:
            fh.write(b"attachment body")
            path = fh.name
        try:
            with patch.dict(os.environ, ENV, clear=False), \
                    patch.object(email_base, "_open_smtp", side_effect=lambda *a, **k: FakeServer()):
                res = asyncio.run(sender(
                    PlatformConfig(enabled=True, extra={"address": "me@example.com"}),
                    "friend@example.com", "[[subject: 带附件主题]]\n正文",
                    media_files=[(path, False)]))
            self.assertTrue(res.get("success"))
            msg = sent["msg"]
            self.assertEqual(msg["Subject"], "带附件主题")
            self.assertTrue(msg.is_multipart())
            names = [p.get_filename() for p in msg.walk() if p.get_filename()]
            self.assertIn(Path(path).name, names)
            self.assertIn("正文", _plain_body(msg))
            self.assertIn("正文", _html_body(msg))
            attachment = next(p for p in msg.walk() if p.get_filename())
            self.assertEqual(attachment.get_content_type(), "text/plain")
        finally:
            os.unlink(path)

    def test_standalone_plain_message_keeps_default_subject(self):
        sent = {}

        class FakeServer:
            def login(self, *a, **k):
                pass

            def send_message(self, msg):
                sent["msg"] = msg

            def quit(self):
                pass

        def fake_open_smtp(*a, **k):
            return FakeServer()

        sender = plugin._make_standalone_send("[Hermes] {name}")
        with patch.dict(os.environ, ENV, clear=False), \
                patch.object(email_base, "_open_smtp", side_effect=fake_open_smtp):
            asyncio.run(sender(
                PlatformConfig(enabled=True, extra={"address": "me@example.com"}),
                "me@example.com", "hello"))
        self.assertEqual(sent["msg"]["Subject"], "Hermes Agent")


if __name__ == "__main__":
    unittest.main(verbosity=2)
