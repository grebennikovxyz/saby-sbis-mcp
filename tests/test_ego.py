import asyncio
import base64
import json
import os
import re
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import account_views
from client import SabyError
import ego_browser
import server
import shift_view


class EgoRouting(IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SABY_STATE_DIR": root, "SABY_BROWSER": "ego"}))

    async def test_personal_chat_only(self):
        with patch("ego_browser.read", new_callable=AsyncMock) as read:
            read.return_value = [{"account": "банк", "balance": "125,05 ₽", "row_id": "1"}]
            result = await server.invoke("get_bank_balances", {}, None)
            self.assertEqual(result["accounts"][0]["balance"], "125.05")
            self.assertNotIn("row_id", result["accounts"][0])
            self.assertEqual(read.call_args.args[0], account_views.BANK_URL)
            read.return_value = [{"organization": "Фирма", "due": "25.01.27", "title": "НД по НДС за IV кв'26",
                                  "status": "Принято", "has_event": True}]
            result = await server.invoke("get_report_calendar", {}, None)
            self.assertEqual(result["reports"][0]["phase"], "filed")
            self.assertEqual(read.call_args.args[0], account_views.CALENDAR_URL)
            read.return_value = {"opened": "71", "card": {"pairs": [["Наличные", "70"]], "state": None}}
            query = {"organization": "Фирма", "register": "Касса", "date": "2026-12-05"}
            result = await server.invoke("get_accounting_shift_payments", query, None)
            self.assertEqual(result["payments"]["Наличные"], "70.00")
            self.assertEqual(read.call_args.args[0], shift_view.SHIFT_URL)
            # Scheduled monitor and backup jobs call these directly.
            for function in (account_views.bank_balances, account_views.report_calendar):
                with self.assertRaisesRegex(SabyError, "login"):
                    await function()
            self.assertEqual(read.await_count, 3)

    async def test_missing_ego_never_falls_back(self):
        with patch("ego_browser.executable", return_value=None), patch("account_views.browser_context") as launch:
            with self.assertRaisesRegex(SabyError, "ego"):
                await server.invoke("get_bank_balances", {}, None)
            launch.assert_not_called()

    async def test_query_is_data_and_only_own_space_is_finished(self):
        query = {"organization": 'Касса "); throw new Error("чужой код") //'}
        token = "a" * 24
        payload = base64.b64encode(b'{"choices":["1","2"]}')
        output = b"unrelated diagnostics\nSABY_" + token.encode() + b":" + payload + b"\n[ready]"
        with patch("ego_browser.executable", return_value="ego-browser"), \
                patch("ego_browser.secrets.token_hex", return_value=token), \
                patch("ego_browser.run", side_effect=[output, b"closed"]) as run:
            result = await ego_browser.read(shift_view.SHIFT_URL, shift_view.DATE_CELL, shift_view.SCRIPT, query)
        self.assertEqual(result, {"choices": ["1", "2"]})
        first, last = [call.args[1] for call in run.await_args_list]
        self.assertNotIn(query["organization"], first)
        data = re.search(r'Buffer.from\("([a-zA-Z0-9+/=]+)", "base64"\)', first)
        self.assertEqual(json.loads(base64.b64decode(data[1]))["query"], query)
        self.assertIn(f'createTaskSpace("Saby {token}")', first)
        for permission in ("notifications", "local-network-access"):
            self.assertIn(permission, first)
        self.assertLess(first.index("Browser.setPermission"), first.index("page.goto"))
        self.assertIn('setting: "denied"', first)
        self.assertIn('new URL(input.url).origin', first)
        self.assertNotIn('setting: "granted"', first)
        self.assertIn(f'useTaskSpace("Saby {token}")', last)
        self.assertIn("task.finish", last)
        self.assertNotIn("takeOverTaskSpace", first + last)

    async def test_invalid_choice_does_not_launch(self):
        with patch.dict(os.environ, {"SABY_BROWSER": "auto"}):
            with self.assertRaisesRegex(SabyError, "SABY_BROWSER"):
                await server.invoke("get_report_calendar", {}, None)

    async def test_no_automatic_takeover_or_untrusted_cli_diagnostics(self):
        proc = Mock(returncode=1)
        proc.stdin.drain = AsyncMock()
        proc.stdout.read = AsyncMock(side_effect=[b'private-data [1 "Saby" user_control: p1]', b""])
        proc.wait = AsyncMock(return_value=1)
        with patch("ego_browser.executable", return_value="ego-browser"), \
                patch.dict(os.environ, {"SABY_APP_SECRET": "test"}), \
                patch("ego_browser.asyncio.create_subprocess_exec", return_value=proc) as start:
            with self.assertRaisesRegex(SabyError, "Управление в ego у вас"):
                await server.invoke("get_bank_balances", {}, None)
            self.assertEqual(start.await_count, 1)
            self.assertNotIn("SABY_APP_SECRET", start.call_args.kwargs["env"])
        with patch("ego_browser.executable", return_value="ego-browser"), patch("ego_browser.run") as run:
            run.return_value = b'private-data [1 "Saby" unknown: p1]'
            with self.assertRaises(SabyError) as error:
                await server.invoke("get_bank_balances", {}, None)
            self.assertNotIn("private-data", str(error.exception))
            self.assertEqual(run.await_count, 1)
            run.side_effect = asyncio.TimeoutError("private-data")
            with self.assertRaises(SabyError) as error:
                await server.invoke("get_bank_balances", {}, None)
            self.assertNotIn("private-data", str(error.exception))
