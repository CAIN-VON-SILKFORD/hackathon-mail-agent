import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from src.ai_news import sources
from src.config import Settings
from src.mail.composio_client import ComposioGmailClient
from src.main import HackathonAgentService
from src.registrar import runner
from src.registrar.adapters import unstop
from src.registrar.base import RegistrationResult


class ComposioTests(unittest.TestCase):
    def run_execute(self, owner, configured, reject_first=False):
        posts, gets = [], []

        def handler(request):
            if request.method == "GET":
                gets.append(request.url.path)
                return httpx.Response(200, json={"user_id": owner} if owner else {})
            posts.append(json.loads(request.content))
            if reject_first and "entity_id" not in posts[-1]:
                return httpx.Response(400, json={"error": {"slug": "ActionExecute_ConnectedAccountEntityIdRequired"}})
            return httpx.Response(200, json={"data": {"ok": True}})

        mail = ComposioGmailClient("key", "ca_1", user_id=configured)
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            mail._execute(client, "TOOL", {})
            mail._execute(client, "TOOL", {})
        return posts, gets

    def test_sends_account_owner_and_caches_lookup(self):
        posts, gets = self.run_execute(owner="owner", configured="other")
        self.assertEqual([p["user_id"] for p in posts], ["owner", "owner"])
        self.assertEqual(len(gets), 1)

    def test_falls_back_to_configured_user(self):
        posts, _ = self.run_execute(owner="", configured="configured")
        self.assertEqual(posts[0]["user_id"], "configured")

    def test_retries_once_with_entity_id(self):
        posts, _ = self.run_execute(owner="", configured="me", reject_first=True)
        self.assertEqual(len(posts), 4)
        self.assertNotIn("entity_id", posts[0])
        self.assertEqual((posts[1]["user_id"], posts[1]["entity_id"]), ("me", "me"))

    def test_settings_reads_user_id(self):
        with mock.patch.dict(os.environ, {"COMPOSIO_USER_ID": " abc "}):
            self.assertEqual(Settings().composio_user_id, "abc")


class FakeElement:
    def __init__(self, text=""):
        self.text = text

    async def is_visible(self):
        return True

    async def inner_text(self):
        return self.text

    async def fill(self, value):
        pass

    async def click(self, **kwargs):
        pass

    async def wait_for(self, **kwargs):
        pass


class FakeLocator:
    def __init__(self, on_click):
        self.first = FakeElement()
        if on_click:
            self.first.click = on_click


class FakeResponse:
    url = "https://unstop.com/api/micro/oauth/v2/login"
    status = 401
    request = mock.Mock(method="POST")

    async def json(self):
        return {"message": "Bad login for a@b.com using hunter2"}


class FakeLoginPage:
    url = "https://unstop.com/auth/login"

    def __init__(self, toast="", respond=False):
        self.toast, self.respond, self.handler = toast, respond, None

    async def goto(self, *args, **kwargs):
        pass

    def on(self, event, handler):
        self.handler = handler

    def remove_listener(self, event, handler):
        self.handler = None

    def locator(self, selector):
        async def submit(**kwargs):
            if self.respond:
                await self.handler(FakeResponse())

        return FakeLocator(submit if "type='submit'" in selector else None)

    async def query_selector_all(self, selector):
        return [FakeElement(self.toast)] if selector == "[class*='toast']" and self.toast else []

    async def screenshot(self, **kwargs):
        pass


class UnstopLoginTests(unittest.IsolatedAsyncioTestCase):
    creds = {"email": "a@b.com", "password": "hunter2"}

    async def login(self, page):
        # A 60s budget proves the failure is reported without waiting for the timeout.
        with mock.patch.object(unstop, "LOGIN_URL_TIMEOUT_MS", 60000), self.assertLogs(unstop.logger) as logs:
            reason = await asyncio.wait_for(unstop._login(page, "https://unstop.com/x", self.creds), 2)
        output = "\n".join(logs.output) + unstop.LAST_LOGIN_MESSAGE["text"]
        self.assertNotIn("hunter2", output)
        self.assertNotIn("a@b.com", output)
        return reason

    async def test_toast_captured(self):
        self.assertEqual(await self.login(FakeLoginPage(toast="Incorrect password")), "invalid_credentials")
        self.assertEqual(unstop.LAST_LOGIN_MESSAGE["text"], "Incorrect password")

    async def test_api_message_captured_and_sanitized(self):
        page = FakeLoginPage(respond=True)
        self.assertEqual(await self.login(page), "invalid_credentials")
        self.assertIn("HTTP 401", unstop.LAST_LOGIN_MESSAGE["text"])
        self.assertIsNone(page.handler)


class StorageStateTests(unittest.TestCase):
    def test_valid_env_wins(self):
        state = {"cookies": [{"name": "a"}], "origins": []}
        with mock.patch.dict(os.environ, {"UNSTOP_STORAGE_STATE_JSON": json.dumps(state)}):
            self.assertEqual(runner.load_storage_state('{"cookies":[{"name":"db"}]}'), state)

    def test_malformed_ignored_without_logging_value(self):
        for raw in ("SECRET{", '["SECRET"]', '{"cookies":"SECRET"}', "{}"):
            with mock.patch.dict(os.environ, {"UNSTOP_STORAGE_STATE_JSON": raw}):
                with self.assertLogs(runner.logger) as logs:
                    self.assertIsNone(runner.load_storage_state())
            self.assertNotIn("SECRET", "\n".join(logs.output))


class ApprovalLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_approvals_are_serialized(self):
        active, peak = 0, 0

        async def fake_registration(**kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return RegistrationResult("applied", "ok")

        with tempfile.TemporaryDirectory() as tmp:
            service = HackathonAgentService(
                Settings(database_url="", sqlite_path=Path(tmp) / "t.db", composio_api_key="", openrouter_api_key="")
            )
            ids = [service.db.create_hackathon(f"m{i}", "t", "unstop", "https://unstop.com/x") for i in range(3)]
            with mock.patch("src.main.run_registration", fake_registration):
                await asyncio.gather(*(service.handle_approval(i) for i in ids))
        self.assertEqual(peak, 1)


class FeedTests(unittest.TestCase):
    xml = b"<rss><channel><item><title>T</title><link>https://x/1</link></item></channel></rss>"

    def test_gzip_and_deflate(self):
        import gzip
        import zlib

        self.assertEqual(sources._decompress(gzip.compress(self.xml), ""), self.xml)
        self.assertEqual(sources._decompress(zlib.compress(self.xml), "deflate"), self.xml)

    def test_html_is_skipped(self):
        with mock.patch.object(sources, "_fetch", return_value=(b"<!DOCTYPE html>", 200, "text/html")):
            with self.assertLogs(sources.logger):
                self.assertEqual(sources._fetch_feed("u", "p"), [])


if __name__ == "__main__":
    unittest.main()
