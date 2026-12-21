"""Unit tests for email-plus settings, template studio backend and render log.

Run from the plugin directory:
  HERMES_HOME=/opt/data /opt/hermes/.venv/bin/python tests/test_email_plus_studio.py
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


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


settings = _load("email_plus_settings_under_test", ROOT / "settings.py")
template = _load("email_plus_template_studio_test", ROOT / "template.py")
store = _load("email_plus_store_under_test", ROOT / "template_store.py")
api = _load("email_plus_api_under_test", ROOT / "dashboard" / "plugin_api.py")


class SettingsTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("HERMES_HOME", None)

    def test_defaults_and_normalize(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["HERMES_HOME"] = tmp
            data = settings.load_settings()
            self.assertEqual(data["subject_template"], "[Hermes] {icon} {name}")
            self.assertEqual(data["success_icon"], "✅")
            self.assertEqual(data["link_label_max"], 28)
            self.assertEqual(settings.normalize_setting("link_label_max", " 40 "), 40)
            self.assertEqual(settings.normalize_setting("template", "brand.HTML"), "brand")
            with self.assertRaises(ValueError):
                settings.normalize_setting("link_label_max", 2)
            with self.assertRaises(ValueError):
                settings.normalize_setting("link_label_max", "abc")
            with self.assertRaises(ValueError):
                settings.normalize_setting("subject_template", "  ")
            with self.assertRaises(ValueError):
                settings.normalize_setting("template", "../evil")
            with self.assertRaises(ValueError):
                settings.normalize_setting("nope", "x")

    def test_load_settings_overlays_raw_config(self):
        raw = {"subject_template": "[Job] {name}", "success_icon": "", "link_label_max": "99",
               "footer_text": "值班机器人"}
        with patch.object(settings, "_raw_plugin_settings", return_value=raw):
            data = settings.load_settings()
        self.assertEqual(data["subject_template"], "[Job] {name}")
        self.assertEqual(data["success_icon"], "")
        self.assertEqual(data["link_label_max"], 99)
        self.assertEqual(data["footer_text"], "值班机器人")
        self.assertEqual(data["failed_icon"], "❌")

    def test_bad_raw_values_fall_back_to_defaults(self):
        raw = {"link_label_max": "huge", "subject_template": ""}
        with patch.object(settings, "_raw_plugin_settings", return_value=raw):
            data = settings.load_settings()
        self.assertEqual(data["link_label_max"], 28)
        self.assertEqual(data["subject_template"], "[Hermes] {icon} {name}")


class TemplateStyleTests(unittest.TestCase):
    def test_link_labels_follow_settings(self):
        settings_dict = {"link_prompt_label": "点这里", "link_default_label": "去看看",
                         "link_label_max": 8}
        self.assertEqual(template.link_base_label("hermes://open/x?text=1", settings_dict), "点这里")
        self.assertEqual(template.link_base_label("https://example.com/", settings_dict), "去看看")
        self.assertEqual(template.link_base_label("https://example.com/report-file.html", settings_dict),
                         "report-…")

    def test_render_uses_settings_icons_titles_footer(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["HERMES_HOME"] = tmp
            try:
                html = template.render_email_html(
                    "hello https://example.com/a-fairly-long-file-name.html",
                    status="success", subject="", job_name="任务A", job_id="j1",
                    settings={"success_icon": "OK", "success_title": "搞定",
                              "footer_text": "团队机器人", "link_default_label": "链接",
                              "link_label_max": 12})
            finally:
                os.environ.pop("HERMES_HOME", None)
        self.assertIn("搞定", html)
        self.assertIn("团队机器人", html)
        self.assertNotIn("由 Hermes Agent 发送", html)
        self.assertIn("OK", html)
        self.assertIn("a-fairly-lo…", html)
        self.assertNotIn("a-fairly-long-file-name.html</a>", html)

    def test_render_accounts_fallback_in_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["HERMES_HOME"] = tmp
            try:
                custom = Path(tmp) / "templates"
                custom.mkdir()
                (custom / "broken.html").write_text("{% if %}", encoding="utf-8")
                html = template.render_email_html("body", template_name="broken",
                                                  template_dir=str(custom), log=True)
                records = settings.recent_renders(5)
            finally:
                os.environ.pop("HERMES_HOME", None)
        self.assertIn("body", html)
        self.assertTrue(records)
        self.assertFalse(records[0]["ok"])
        self.assertEqual(records[0]["requested"], "broken")
        self.assertIn("模板", records[0]["error"])


class TemplateStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_HOME"] = self._tmp.name
        self.home = Path(self._tmp.name)

    def tearDown(self):
        os.environ.pop("HERMES_HOME", None)
        self._tmp.cleanup()

    def test_list_includes_builtin_and_user(self):
        entries = {t["name"]: t for t in store.list_templates({})}
        self.assertIn("default", entries)
        self.assertEqual(entries["default"]["origin"], "builtin")
        self.assertFalse(entries["default"]["user_file"])

    def test_save_backup_and_delete(self):
        html = "<html><body>V1 {{ content }} {{ footer_text }}</body></html>"
        res = store.save_template("brand", html, {})
        self.assertTrue(res["saved"])
        path = self.home / "email-templates" / "brand.html"
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), html)
        self.assertEqual(store.read_template("brand", {})["origin"], "user")

        res2 = store.save_template("brand", html + "\n<!-- v2 -->", {})
        self.assertTrue(res2["saved"])
        self.assertIn("email-templates-brand.html.bak-", res2["backup"])
        self.assertTrue(Path(res2["backup"]).is_file())

        deleted = store.delete_template("brand")
        self.assertTrue(deleted["deleted"])
        self.assertFalse(path.exists())
        self.assertIsNotNone(store.read_template("default", {}))  # bundled fallback intact

    def test_save_rejects_syntax_errors(self):
        res = store.save_template("bad", "{% if %}oops", {})
        self.assertFalse(res["saved"])
        self.assertTrue(res["errors"])
        self.assertFalse((self.home / "email-templates" / "bad.html").exists())

    def test_validate_reports_warnings_and_lines(self):
        html = "<style>.a{}</style>\n<div>{{ content }}</div>\n<script>x()</script>"
        report = store.validate_template("x", html)
        self.assertFalse(report["errors"])
        lines = {w["line"] for w in report["warnings"]}
        self.assertIn(1, lines)
        self.assertIn(3, lines)
        missing = store.validate_template("y", "<html>no body</html>")
        self.assertTrue(any("content" in w["message"] for w in missing["warnings"]))

    def test_create_conflict_and_upload(self):
        created = store.create_template("fresh", base="default", settings={})
        self.assertTrue(created["saved"])
        self.assertEqual(store.read_template("fresh", {})["origin"], "user")
        again = store.create_template("fresh", base="default", settings={})
        self.assertFalse(again["saved"])
        self.assertTrue(again["conflict"])

        html = "<html><body>UP {{ content }}</body></html>"
        conflict = store.upload_template("fresh.html", html, overwrite=False, settings={})
        self.assertTrue(conflict.get("conflict"))
        overwritten = store.upload_template("fresh.html", html, overwrite=True, settings={})
        self.assertTrue(overwritten["saved"])
        self.assertIn("UP", (self.home / "email-templates" / "fresh.html").read_text(encoding="utf-8"))

    def test_upload_sanitizes_name(self):
        res = store.upload_template("../../evil.html", "<p>{{ content }}</p>", settings={})
        self.assertTrue(res["saved"])
        self.assertEqual(res["name"], "evil")
        self.assertTrue((self.home / "email-templates" / "evil.html").is_file())
        self.assertFalse((self.home / "evil.html").exists())
        res2 = store.upload_template("my-tpl.html", "<p>{{ content }}</p>", settings={})
        self.assertTrue(res2["saved"])
        self.assertTrue((self.home / "email-templates" / "my-tpl.html").is_file())
        bad = store.upload_template("bad name!.html", "<p>{{ content }}</p>", settings={})
        self.assertFalse(bad["saved"])

    def test_preview_saved_and_unsaved(self):
        saved = store.preview_template("default", status="success", settings={})
        self.assertEqual(saved["error"], "")
        self.assertIn("任务成功", saved["html"])
        unsaved = store.preview_template("draft", html="<p>{{ title }}|{{ content }}</p>",
                                         status="failed", body="**粗体**", settings={})
        self.assertEqual(unsaved["error"], "")
        self.assertIn("任务失败", unsaved["html"])
        self.assertIn("<strong", unsaved["html"])
        missing = store.preview_template("no-such-template", settings={})
        self.assertTrue(missing["error"])


class ServerSettingsHotTests(unittest.TestCase):
    def test_adapter_reads_live_settings_per_send(self):
        adapter_mod = _load("email_plus_adapter_studio_test", ROOT / "adapter.py")
        from gateway.config import PlatformConfig
        from plugins.platforms.email import adapter as email_base

        env = {"EMAIL_ADDRESS": "me@example.com", "EMAIL_PASSWORD": "x",
               "EMAIL_IMAP_HOST": "imap.example.com", "EMAIL_SMTP_HOST": "smtp.example.com"}
        live = {"subject_template": "[[{name}]]", "template": "", "template_dir": "",
                "success_icon": "[OK]", "failed_icon": "[X]", "success_title": "完成",
                "failed_title": "失败", "default_title": "通知",
                "link_prompt_label": "点这里", "link_default_label": "链接",
                "link_label_max": 12, "footer_text": "机器人"}
        with patch.dict(os.environ, env, clear=False):
            adapter = adapter_mod.EmailPlusAdapter(PlatformConfig(enabled=True, extra={}),
                                                    settings_provider=lambda: live)
        adapter._smtp_send = MagicMock()
        cron_body = "Cronjob Response: 值班\n---\n**内容**"
        with patch.object(adapter_mod, "_cron_job", return_value={"name": "值班"}):
            res = asyncio.run(adapter.send("me@example.com", cron_body, metadata={"job_id": "j9"}))
        self.assertTrue(res.success)
        msg = adapter._smtp_send.call_args.args[0]
        self.assertIn("[OK]", str(msg["Subject"]))
        self.assertIn("值班", str(msg["Subject"]))
        html = ""
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                html = part.get_payload(decode=True).decode("utf-8", "replace")
        self.assertIn("完成", html)
        self.assertIn("机器人", html)
        self.assertGreaterEqual(len(msg.walk().__iter__().__next__().get_payload()), 1)


class PluginApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        cls.app = FastAPI()
        cls.app.include_router(api.router, prefix="/api/plugins/email-plus")
        cls.client = TestClient(cls.app)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_HOME"] = self._tmp.name
        self.home = Path(self._tmp.name)

    def tearDown(self):
        os.environ.pop("HERMES_HOME", None)
        self._tmp.cleanup()

    def test_health_and_settings_shape(self):
        r = self.client.get("/api/plugins/email-plus/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        r = self.client.get("/api/plugins/email-plus/settings")
        body = r.json()
        self.assertIn("subject_template", body["settings"])
        self.assertTrue(any(f["key"] == "footer_text" for f in body["fields"]))
        self.assertEqual(body["defaults"]["link_label_max"], 28)

    def test_put_settings_validates_and_writes(self):
        saved = []
        with patch.object(api.settings_mod, "save_setting",
                          side_effect=lambda k, v: saved.append((k, v))):
            r = self.client.put("/api/plugins/email-plus/settings",
                                json={"settings": {"footer_text": "值班机器人", "link_label_max": 30}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sorted(k for k, _ in saved), ["footer_text", "link_label_max"])
        r = self.client.put("/api/plugins/email-plus/settings",
                            json={"settings": {"link_label_max": "abc"}})
        self.assertEqual(r.status_code, 400)
        r = self.client.put("/api/plugins/email-plus/settings",
                            json={"settings": {"unknown_key": 1}})
        self.assertEqual(r.status_code, 400)

    def test_template_crud_and_preview_endpoints(self):
        r = self.client.post("/api/plugins/email-plus/templates",
                             json={"name": "brand", "base": "default"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["saved"])
        r = self.client.put("/api/plugins/email-plus/templates/brand",
                            json={"html": "<p>{{ content }}</p>"})
        self.assertTrue(r.json()["saved"])
        r = self.client.get("/api/plugins/email-plus/templates/brand")
        self.assertEqual(r.json()["html"], "<p>{{ content }}</p>")
        r = self.client.post("/api/plugins/email-plus/templates/brand/preview",
                             json={"status": "success", "body": "**x**"})
        self.assertEqual(r.json()["error"], "")
        self.assertIn("x", r.json()["html"])
        r = self.client.post("/api/plugins/email-plus/templates/validate",
                             json={"name": "brand", "html": "{% if %}"})
        self.assertFalse(r.json()["ok"])
        r = self.client.delete("/api/plugins/email-plus/templates/brand")
        self.assertTrue(r.json()["deleted"])

    def test_cron_jobs_endpoints(self):
        fake = MagicMock()
        fake.list_jobs.return_value = [{
            "id": "j1", "name": "值班", "state": "scheduled",
            "schedule": {"display": "0 8 * * *"}, "next_run_at": "",
            "email_subject": "", "email_template": "",
        }]
        fake.update_job.return_value = {"id": "j1"}
        with patch.object(api, "_cron_jobs_mod", return_value=fake):
            r = self.client.get("/api/plugins/email-plus/cron-jobs")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["jobs"][0]["name"], "值班")
            r = self.client.put("/api/plugins/email-plus/cron-jobs/j1",
                                json={"email_subject": "[J] {name}", "email_template": ""})
            self.assertEqual(r.status_code, 200)
            fake.update_job.assert_called_once_with("j1", {"email_subject": "[J] {name}",
                                                          "email_template": ""})
            r = self.client.put("/api/plugins/email-plus/cron-jobs/j1",
                                json={"email_subject": "", "email_template": "missing"})
            self.assertEqual(r.status_code, 404)

    def test_test_send_endpoint(self):
        captured = {}
        with patch.object(api, "_smtp_send_message", side_effect=lambda to, msg: captured.update(to=to, msg=msg)):
            r = self.client.post("/api/plugins/email-plus/test-send",
                                 json={"to": "me@example.com", "subject": "自测",
                                       "template": "job-success", "status": "success",
                                       "body": "正文"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(captured["to"], "me@example.com")
        self.assertEqual(captured["msg"]["Subject"], "自测")
        types = [part.get_content_type() for part in captured["msg"].walk()]
        self.assertIn("text/plain", types)
        self.assertIn("text/html", types)

    def test_renders_endpoint_returns_records(self):
        settings.record_render({"subject": "t", "ok": True, "used": "default.html"})
        # The API module loaded its own settings copy; make sure both point at the same home.
        r = self.client.get("/api/plugins/email-plus/renders")
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.json()["records"], list)


if __name__ == "__main__":
    unittest.main(verbosity=2)
