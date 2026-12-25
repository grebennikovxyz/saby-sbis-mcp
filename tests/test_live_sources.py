import json
import os
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from jsonschema import ValidationError
import account_views
import server
from client import SabyError

COMPANIES = {"companies": [{"companyId": 7, "name": "Фирма", "INN": "1111111111", "KPP": None,
                             "address": "private"}], "outcome": {"hasMore": False}}
WAREHOUSES = {"warehouses": [{"id": 18, "name": "Центральный", "contractor": "private"}],
              "outcome": {"hasMore": False}}
SCOPE = {"company_id": 7, "warehouse_id": 18}


class StockApiTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()

    async def call(self, args):
        return await server.invoke("get_live_stock_balances", {**SCOPE, **args}, self.client)

    async def test_numeric_directory_paging_and_allowlist(self):
        self.client.request.side_effect = [COMPANIES, WAREHOUSES]
        result = await server.invoke("list_stock_companies", {"page_size": 1}, self.client)
        self.assertEqual(result["items"][0]["company_id"], 7)
        self.assertEqual(self.client.request.await_args.args, ("GET", "/company/list"))
        self.assertNotIn("private", str(result))
        result = await server.invoke("list_stock_warehouses", {"company_id": 7}, self.client)
        self.assertEqual(result["items"][0]["warehouse_id"], 18)
        self.assertEqual(self.client.request.await_args.kwargs["params"]["companyId"], 7)
        self.assertNotIn("private", str(result))

    async def test_get_one_warehouse_arrays_and_unknown_are_distinct(self):
        self.client.request.side_effect = [
            {"warehouses": [{"id": 20, "name": "Другой"}], "outcome": {"hasMore": True}}, WAREHOUSES,
            {"balances": [{"nomenclature": 22, "balance": -1.125}, {"nomenclature": 23, "balance": 0}]}]
        result = await self.call({"item_ids": [22, 23, 24]})
        req = self.client.request.await_args
        self.assertEqual(req.args, ("GET", "/nomenclature/balances"))
        self.assertEqual({k: json.loads(v) for k, v in req.kwargs["params"].items()},
                         {"warehouses": [18], "companies": [7], "nomenclatures": [22, 23, 24]})
        self.assertEqual([r["quantity"] for r in result["items"]], ["-1.125", "0"])
        self.assertEqual(result["missing_item_ids"], [24])
        self.assertFalse(result["complete"])

    async def test_empty_object_and_price_pagination(self):
        self.client.request.side_effect = [WAREHOUSES, {"balances": {}}, WAREHOUSES, {"balances": [
            {"nomenclature": 7, "balance": 5}, {"nomenclature": 9, "balance": 2}]}]
        result = await self.call({"price_list_id": 2})
        self.assertEqual(result["items"], [])
        self.assertFalse(result["complete"])
        result = await self.call({"price_list_id": 2, "limit": 1})
        self.assertEqual(result["next_offset"], 1)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(self.client.request.await_args.kwargs["params"]["priceListIds"], "[2]")

    async def test_scope_conflicts_partial_price_list_and_integer_json_numbers(self):
        item = {"nomenclature": 7, "balance": 12}
        wrong = {**WAREHOUSES, "warehouses": [{"id": 18, "companyId": 8}]}
        for directory, body in ((wrong, {"balances": [item]}),
                                (WAREHOUSES, {"balances": [{**item, "warehouseId": 19}]}),
                                (WAREHOUSES, {"balances": [{**item, "companyId": 8}]}),
                                (WAREHOUSES, {"balances": [item], "outcome": {"hasMore": True}})):
            with self.subTest(reply=body), self.assertRaises(SabyError):
                self.client.request.side_effect = [directory, body]
                await self.call({"price_list_id": 2})
        self.client.request.side_effect = [WAREHOUSES, {"balances": [item]}] * 2
        price = await self.call({"price_list_id": 2})
        with self.subTest(unknown_price=True):
            self.assertFalse(price["complete"])
        checked = await self.call({"item_ids": [7.0], "offset": 0.0, "limit": 1.0})
        self.assertTrue(checked["complete"])
        self.assertEqual(self.client.request.await_args.kwargs["params"]["nomenclatures"], "[7]")

    async def test_reject_mixed_sources_wrong_warehouse_and_unrequested_item(self):
        for args in ({}, {"price_list_id": 3, "item_ids": [4]}, {"item_ids": [4, 4]}, {"item_ids": [True]}):
            with self.assertRaises(ValidationError):
                await self.call(args)
        self.client.request.assert_not_awaited()
        self.client.request.return_value = WAREHOUSES
        with self.assertRaises(SabyError):
            await self.call({"warehouse_id": 19, "item_ids": [4]})
        self.assertEqual(self.client.request.await_count, 1)
        for rows in ([{"nomenclature": 5, "balance": 1}], [{"nomenclature": 4, "balance": None}],
                     [{"nomenclature": 4, "balance": 1}] * 2, [{"nomenclature": 4, "balance": True}]):
            self.client.request.side_effect = [WAREHOUSES, {"balances": rows}]
            with self.assertRaises(SabyError):
                await self.call({"item_ids": [4]})


DAY = "2026-12-01"
TOOL = "get_bank_statement_totals"


class StatementViewTests(IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SABY_STATE_DIR": root, "SABY_BROWSER": "ego"}))

    async def test_date_validation_visible_day_and_unknown_values(self):
        day = {"date": DAY, "opening": "− 1 000,25", "received": "0", "spent": "", "closing": "-1 000.25"}
        with patch("ego_browser.read", return_value=[day]) as read:
            for invalid in ("1926-12-01", "2026-02-30", "01.12.26"):
                with self.assertRaises(ValidationError):
                    await server.invoke(TOOL, {"as_of": invalid}, None)
            read.assert_not_awaited()
            result = await server.invoke(TOOL, {"as_of": DAY}, None)
            self.assertEqual(read.call_args.args[0], "https://bu.saby.ru/page/money-bank-extracts")
            self.assertEqual(result["date"], DAY)
            self.assertEqual(result["totals"], {"opening": "-1000.25", "received": "0.00",
                                                "spent": None, "closing": "-1000.25"})
            self.assertEqual(result["accounts"], [])
            self.assertFalse(result["complete"])
            for bad in ([], [day, day], [{**day, "date": "2026-12-02"}],
                        [{**day, "closing": "на проверке"}], [{**day, "opening": "1 0"}]):
                read.return_value = bad
                with self.assertRaises(SabyError):
                    await server.invoke(TOOL, {"as_of": DAY}, None)

    async def test_mask_grouped_numbers_in_both_views(self):
        for separator in (" ", "\xa0", ".", "-", ""):
            label = "Банк " + separator.join(["1234", "5678", "9012", "3456", "7890"])
            day = {"date": DAY, "opening": "1", "received": "", "spent": "", "closing": "1"}
            with patch("ego_browser.read", return_value=[day, {**day, "account": label}]) as read:
                response = await server.invoke(TOOL, {}, None)
                self.assertEqual(response["accounts"][0]["account"], "Банк ••7890")
                read.return_value = [{"account": label, "balance": "12"}]
                response = await server.invoke("get_bank_balances", {}, None)
                self.assertEqual(response["accounts"][0]["account"], "Банк ••7890")

    async def test_real_grid_uses_day_totals_and_expanded_accounts_separately(self):
        def cells(tags):
            return "".join(f'<div data-qa="cell">{t}</div>' for t in tags)

        def row(key, label, opening, received, spent, closing):
            body = cells(["", label, opening, received, "32", spent, "8", closing, ""])
            return f'<div data-qa="row" style="display:contents" item-key="{key}">{body}</div>'

        def heading(day):
            return f'<span data-qa="money-book__columns-date">{day}.12.26</span>'

        columns = cells(["", "", "На утро", "Приход", "", "Расход", "", "Остаток", ""])
        expand = ('<span class="controls-TreeGrid__row-expander_collapsed" data-qa="row-expander" '
                  'onmousedown="this.dataset.pressed=1" onmouseup="this.dataset.released=this.dataset.pressed" '
                  'onclick="if (this.dataset.released==1) setTimeout(() => '
                  'document.querySelector(\'#detail\').removeAttribute(\'hidden\'), 100)">+</span>')
        parent = row("d2026-12-01#o7", heading("01") + expand, "50", "125.25", "25", "150.25")
        other = row("d2026-12-02#o7", heading("02"), "150.25", "10", "2", "158.25")
        child = row("d2026-12-01#o7#c3", "Банк 1234 5678 9012 3456 7890", "20", "100", "10", "110")
        foreign = row("d2026-12-01#o71#c3", "Чужой банк", "100", "100", "0", "200")
        html = (f'<div class="controls-Grid"><div class="controls-GridReact__header">{columns}</div>'
                f'{other}{parent}<div id="detail" hidden>{child}</div>{foreign}</div>'
                '<button onclick="document.body.replaceChildren()">Запросить в банке</button>')
        self.enterContext(patch.dict(os.environ, {"SABY_BROWSER": "playwright"}))
        (account_views.profile_root() / "saby-browser").mkdir()
        launch = account_views.browser_context

        async def fixture(pw):
            context = await launch(pw)
            await context.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
            return context

        with patch.object(account_views, "browser_context", fixture):
            result = await server.invoke(TOOL, {"as_of": DAY}, None)
            self.assertEqual(result["totals"]["closing"], "150.25")
            self.assertEqual(result["totals"]["spent"], "25.00")
            self.assertEqual(len(result["accounts"]), 1)
            self.assertEqual(result["accounts"][0]["closing"], "110.00")
            with self.subTest(masked=True):
                self.assertNotIn("1234", str(result))
            self.assertNotIn("Чужой", str(result))
            self.assertEqual((await server.invoke(TOOL, {}, None))["date"], "2026-12-02")
            with self.assertRaises(SabyError):
                await server.invoke(TOOL, {"as_of": "2026-12-03"}, None)
            html = html.replace("Расход", "Сумма")
            with self.assertRaises(SabyError):
                await server.invoke(TOOL, {}, None)

        url, ready = account_views.VIEWS["statements"]
        query = {"kind": "statements", "url": url, "ready": ready, "as_of": DAY}
        html = html.replace("Сумма", "Расход")
        async with account_views.async_playwright() as pw:
            context = await fixture(pw)
            try:
                page = await context.new_page()
                await page.goto(url)
                rows = await page.evaluate(account_views.SCRIPT, query)
                with self.subTest(masked_in_browser=True):
                    self.assertEqual(rows[1]["account"], "Банк ••7890")
                for change in ("this.previousElementSibling.innerText='02.12.26'",
                               "document.querySelector('.controls-GridReact__header').children[7].innerText='Сумма'",
                               "this.closest('[data-qa=row]').children[7].hidden=true"):
                    with self.subTest(change=change):
                        await page.goto(url)
                        await page.evaluate("""change => document.querySelector('[data-qa=row-expander]').setAttribute(
                            'onclick', change + ';document.querySelector("#detail").hidden=false')""", change)
                        self.assertEqual(await page.evaluate(account_views.SCRIPT, query), [])
            finally:
                await context.close()
