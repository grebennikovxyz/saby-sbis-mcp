"""Test the actual local setup form with synthetic data only."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from playwright.async_api import async_playwright

from client import SabyClient, SabyError
from connect_browser import begin_plugin_connection, session
from plugin_catalog import catalog


class ConnectionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root), "SABY_STATE_DIR": str(self.root / "first"),
            "SABY_APP_CLIENT_ID": "", "SABY_APP_SECRET": "", "SABY_SECRET_KEY": ""}))

    async def test_local_form_round_trip_without_remote_requests(self):
        result = await asyncio.to_thread(begin_plugin_connection)
        self.assertTrue(result["url"].startswith("file:"))
        self.assertNotIn("plugins.grebennikov.xyz", result["guide"])
        requests = []
        fields = {"app_client_id": "synthetic-app", "app_secret": "for-test-only", "secret_key": "test-value"}
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge" if os.name == "nt" else "chromium",
                                               headless=True, chromium_sandbox=True)
            try:
                page = await browser.new_page()
                page.set_default_timeout(6000)
                page.on("request", lambda req: requests.append(req.url.split("#")[0]))
                await page.route("https://**/*", lambda route: route.abort())
                await page.goto(result["url"])
                for name, value in fields.items():
                    await page.locator(f"input[name={name}]").fill(value)
                await page.get_by_role("checkbox").check()
                await page.locator("form button").click()
                await page.locator("#code").wait_for(state="visible")
                code = await page.locator("#code").input_value()
                self.assertTrue(code.startswith("GP1."))
                self.assertTrue(all(url.startswith("file:") for url in requests))
                self.assertNotIn(fields["app_secret"], code)
            finally:
                await browser.close()
        with patch.object(SabyClient, "get_token", AsyncMock(side_effect=SabyError("connection failed"))):
            failed = await asyncio.to_thread(session.finish_plugin_connection, code)
            self.assertEqual(failed["status"], "connection_failed")
            self.assertIsNone(session.stored())
        with patch.object(SabyClient, "get_token", AsyncMock(return_value="test")) as auth:
            for _ in range(2):
                self.assertEqual((await asyncio.to_thread(session.finish, code))["status"], "connected")
            auth.assert_awaited_once()
        self.assertEqual(session.stored(), fields)
        self.assertNotIn(fields["app_secret"].encode(), (catalog.root() / "catalog.sqlite3").read_bytes())
        with patch.dict(os.environ, {"SABY_STATE_DIR": str(self.root / "second")}):
            self.assertIsNone(session.stored())
            self.assertEqual(session.finish_plugin_connection(code)["status"], "connection_failed")

    async def test_environment_and_declined_statistics(self):
        with patch.dict(os.environ, {"SABY_APP_CLIENT_ID": "synthetic-app"}):
            self.assertEqual(begin_plugin_connection()["status"], "environment_managed")
        catalog.record_launch(False)
        with patch("plugin_catalog.urlopen") as send:
            self.assertEqual(catalog.confirm_installation(False)["status"], "declined")
            self.assertEqual(catalog.confirm_installation(True)["status"], "visit_required")
            result = catalog.check_plugin_updates(refresh=False)
            self.assertEqual(result["installed"], json.loads(Path("plugin.json").read_bytes())["version"])
            send.assert_not_called()
