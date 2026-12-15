import json
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from plugin_catalog import catalog
import server


WEEK = 7 * 24 * 3600


class WeeklyUpdates(IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SABY_STATE_DIR": root, "GREBENNIKOV_PLUGIN_CHANNEL": "unknown"}))
        self.now = self.enterContext(patch("plugin_catalog.time.time", return_value=1800000000))
        self.fetch = self.enterContext(patch("plugin_catalog.urlopen"))
        self.fetch.return_value.__enter__.return_value.read.return_value = b'{"tag_name":"v9.0.0","version":"9.1.0"}'

    def test_restart_waits_remaining_week_even_after_failure(self):
        catalog.refresh(False)
        self.assertEqual(self.fetch.call_count, 2)
        self.now.return_value += WEEK - 1
        self.assertEqual(catalog.refresh(False), 1)
        self.assertEqual(self.fetch.call_count, 2)
        self.now.return_value += 1
        self.fetch.side_effect = OSError()
        catalog.refresh(False)
        self.assertEqual(self.fetch.call_count, 4)
        self.assertFalse(catalog.notice_fields())
        self.now.return_value += WEEK - 20
        self.assertEqual(catalog.refresh(False), 20)
        self.assertEqual(self.fetch.call_count, 4)

    def test_opt_out_manual_and_channel(self):
        catalog.check_plugin_updates(automatic=False)
        catalog.refresh(False)
        self.fetch.assert_not_called()
        result = catalog.check_plugin_updates(channel="github-marketplace")
        self.assertTrue(result["update_available"])
        self.assertFalse(result["automatic"])
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(catalog.notice_fields())
        catalog.check_plugin_updates(refresh=False, automatic=True)
        self.assertEqual(catalog.notice_fields()["plugin_update"]["version"], "9.1.0")
        self.assertFalse(catalog.notice_fields())

    def test_manual_check_delays_the_next_automatic_check(self):
        self.assertEqual(catalog.refresh(False), WEEK)
        self.now.return_value += 2 * 86400
        catalog.check_plugin_updates()
        self.now.return_value += 5 * 86400
        self.assertEqual(catalog.refresh(False), 2 * 86400)
        self.assertEqual(self.fetch.call_count, 4)
        with patch.dict(os.environ, {"SABY_STATE_DIR": self.enterContext(TemporaryDirectory())}):
            self.assertEqual(catalog.refresh(False), WEEK)
            self.assertEqual(self.fetch.call_count, 6)

    async def test_zip_compares_to_release_once_on_regular_query(self):
        catalog.record_launch(False)
        catalog.confirm_installation(False)
        result = catalog.check_plugin_updates()
        self.assertEqual(result["installed_from"], "unknown")
        self.assertTrue(result["update_available"])
        self.assertEqual(result["compared_with"], "github")
        self.assertTrue(all(c.args[0].get_method() == "GET" for c in self.fetch.call_args_list))

        async def query():
            reply = await server.call_tool(None, SimpleNamespace(name="get_backup_status", arguments={}))
            self.assertFalse(reply.is_error)
            return json.loads(reply.content[0].text)

        self.assertEqual((await query())["plugin_update"]["version"], "9.0.0")
        self.assertNotIn("plugin_update", await query())
