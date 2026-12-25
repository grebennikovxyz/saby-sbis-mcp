import json
import os
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from jsonschema import ValidationError

import documents
import server
import account_views
from client import SabyError

PERIOD = {"inn": "1234567890", "kpp": "123456789", "date_from": "2026-12-01", "date_to": "2026-12-10"}
PARTY = "123456789012"


def entry(uid="d1", number="008", owner=PERIOD["inn"], sender=PARTY):
    return {"ДатаВремя": "01.12.2026 09.12.08", "Документ": {
        "Идентификатор": uid, "Номер": number, "Название": "Счёт", "Сумма": "128.00",
        "НашаОрганизация": {"СвЮЛ": {"ИНН": owner, "КПП": PERIOD["kpp"]}},
        "Контрагент": {"СвФЛ": {"ИНН": sender, "Фамилия": "Зотов", "Имя": "Антон"}},
        "Примечание": "private 008", "СсылкаНаАрхив": "private"}}


def registry(*items, position=None):
    nav = {"ЕстьЕще": "Да" if position else "Нет", "СледующаяПозиция": position}
    return {"Реестр": list(items), "Навигация": nav}


class AgentTools(IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SABY_STATE_DIR": root, "SABY_APP_CLIENT_ID": "synthetic",
                                                  "SABY_BROWSER": "playwright"}))
        self.rpc = self.enterContext(patch("documents.rpc", new_callable=AsyncMock))

    async def search(self, **fields):
        return await server.invoke("search_incoming_documents", {**PERIOD, **fields}, None)

    async def test_search_follows_position_and_rechecks_number_party_and_name(self):
        marker = {"nested": ["private", 17]}
        self.rpc.side_effect = [registry(entry("wrong", "0080"), position=marker),
                                registry(entry(), entry(), entry("other", sender="234567890123"))]
        result = await self.search(number="008", party_inn=PARTY, party_name="зОтоВ")
        self.assertEqual([d["document_id"] for d in result["items"]], ["d1"])
        self.assertEqual(result["items"][0]["amount"], "128.00")
        self.assertTrue(result["complete"])
        self.assertNotIn("private", json.dumps(result))
        first, second = [c.args[2]["Фильтр"] for c in self.rpc.await_args_list]
        self.assertEqual(first["Контрагент"], {"СвФЛ": {"ИНН": PARTY}})
        self.assertEqual(first["Маска"], "008")
        self.assertNotIn("Страница", second["Навигация"])
        self.assertEqual(second["Навигация"]["Позиция"], marker)

    async def test_existing_registry_filter_keeps_numeric_paging(self):
        self.rpc.return_value = registry(entry(), position={"internal": "private"})
        page = await server.invoke("list_incoming_documents", {**PERIOD, "party_inn": PARTY, "page": 2}, None)
        self.assertEqual(page["next_page"], 3)
        self.assertNotIn("private", str(page))
        self.assertEqual(self.rpc.await_args.args[2]["Фильтр"]["Контрагент"]["СвФЛ"]["ИНН"], PARTY)

    async def test_repeated_or_missing_position_never_looks_complete(self):
        self.rpc.side_effect = [registry(entry(), position={"pos": 1}), registry(entry("d2"), position={"pos": 1})]
        with self.assertRaises(SabyError):
            await self.search(number="999")
        self.rpc.side_effect = [dict(registry(entry()), Навигация={"ЕстьЕще": "Да"})]
        with self.assertRaises(SabyError):
            await self.search(number="999")

    async def test_truncation_and_scope(self):
        self.rpc.return_value = registry(entry(), entry("d2"))
        result = await self.search(party_name="Зотов", limit=1)
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["items"]), 1)
        self.rpc.return_value = registry(entry(), entry("wrong", owner="9999999999"))
        with self.assertRaises(SabyError):
            await self.search(number="008")
        for args in ({}, {"party_name": " "}, {"number": "008", "cursor": {"x": 1}}):
            with self.assertRaises(ValidationError):
                await self.search(**args)

    async def test_different_positions_can_share_the_same_filtered_rows(self):
        self.rpc.side_effect = [
            registry(entry(), entry("b", sender="9999999999"), position={"pos": 1}),
            registry(entry(), entry("c", sender="9999999999"), position={"pos": 2}),
            registry(entry("d"))]
        result = await self.search(party_inn=PARTY)
        self.assertEqual([x["document_id"] for x in result["items"]], ["d1", "d"])


class AttentionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"SABY_BROWSER": "playwright", "SABY_REPORT_WINDOWS": ""}))
        self.org = {"ИНН": PERIOD["inn"], "КПП": PERIOD["kpp"], "Название": "ООО Пример"}
        self.orgs = self.enterContext(patch("documents.list_organizations", new_callable=AsyncMock))
        self.orgs.return_value = {"items": [self.org], "has_more": False}
        self.events = self.enterContext(patch("documents.reporting_events", new_callable=AsyncMock))
        self.events.return_value = {"items": [], "has_more": False}
        self.rows = self.enterContext(patch.object(account_views, "snapshot", new_callable=AsyncMock))
        item = {"organization": "ООО Пример", "title": "Декларация", "due": "05.01.21",
                "status": "Не создано", "has_event": True, "column_id": "c1"}
        self.rows.return_value = [item, dict(item, title="Сдано", status="Отчет сдан"),
                                  dict(item, title="Без назначения", has_event=False),
                                  dict(item, title="Другая компания", organization="ООО Другое")]
        self.args = {"inn": PERIOD["inn"], "kpp": PERIOD["kpp"]}
        self.notice = {"document_id": "1", "event_at": "01.12.2026 15.01.01", "reply_status": "needs_response",
                       "response_due": "2026-12-10", "notice_kind": "fns_demand", "title": "Требование"}

    async def summary(self, **args):
        return await server.invoke("get_attention_summary", {**self.args, **args}, None)

    async def test_summary_follows_empty_pages_deduplicates_and_separates_uncertainty(self):
        later = dict(self.notice, event_at="03.12.2026 10.00.01", reply_status="sent")
        unknown = dict(self.notice, document_id="2", response_due=None, reply_status="unknown")
        urgent = dict(self.notice, document_id="3")
        self.events.side_effect = [{"items": [], "has_more": True, "next_cursor": {"event_id": "private"}},
                                   {"items": [later, self.notice, unknown, urgent, urgent], "has_more": False}]
        result = await self.summary()
        self.assertTrue(result["complete"])
        self.assertEqual([x["document_id"] for x in result["notices"]["items"]], ["3", "2"])
        self.assertIsNone(result["notices"]["items"][1]["response_due"])
        self.assertEqual(self.events.await_args.args[1]["cursor"], {"event_id": "private"})
        self.assertEqual([x["phase"] for x in result["calendar"]["items"]], ["overdue"])
        self.assertNotIn("private", str(result))
        self.assertNotIn("Другая компания", str(result))

    async def test_unavailable_calendar_and_ambiguous_company_never_hide_letters(self):
        self.events.return_value = {"items": [self.notice], "has_more": False}
        self.orgs.return_value["items"].append(dict(self.org, КПП="000000001"))
        result = await self.summary()
        self.assertEqual(result["calendar"]["status"], "unavailable")
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["notices"]["items"]), 1)
        self.orgs.return_value["items"].pop()
        self.rows.side_effect = SabyError("private")
        result = await self.summary()
        self.assertFalse(result["complete"])
        self.assertNotIn("private", str(result))

    async def test_notices_unavailable_preserves_calendar(self):
        self.events.side_effect = SabyError("private")
        result = await self.summary()
        self.assertEqual(result["notices"]["status"], "unavailable")
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["calendar"]["items"]), 1)
        self.assertNotIn("private", str(result))

    async def test_calendar_can_be_compact_without_changing_default(self):
        args = {"organization": "ООО Пример"}
        full = await server.invoke("get_report_calendar", args, None)
        compact = await server.invoke("get_report_calendar", {**args, "attention_only": True}, None)
        self.assertEqual(len(full["reports"]), 3)
        self.assertEqual(len(compact["reports"]), 1)
        self.assertEqual(compact["reports"][0]["phase"], "overdue")
        self.assertNotIn("column_id", compact["reports"][0])

    async def test_bounded_scans_are_marked_incomplete(self):
        self.events.side_effect = [{"items": [], "has_more": True, "next_cursor": {"event_id": str(i)}} for i in range(10)]
        result = await self.summary()
        self.assertEqual(result["notices"]["status"], "partial")
        self.assertFalse(result["complete"])

    async def test_profile_io_error_preserves_notices(self):
        self.rows.side_effect = PermissionError("private")
        result = await self.summary()
        self.assertEqual(result["calendar"]["status"], "unavailable")
        self.assertEqual(result["notices"]["status"], "ok")
        self.assertNotIn("private", str(result))

    async def test_multiple_completed_labels_are_not_an_open_task(self):
        self.rows.return_value[0]["status"] = "Отчет сдан / Принято"
        self.assertEqual((await self.summary())["calendar"]["found"], 0)
        self.rows.return_value[0]["status"] = "Отчет сдан / Уточнение"
        self.assertEqual((await self.summary())["calendar"]["items"][0]["phase"], "check_status")

    async def test_unrelated_calendar_date_has_no_effect(self):
        self.rows.return_value[-1]["due"] = "?"
        self.assertEqual((await self.summary())["calendar"]["status"], "ok")


class BranchScopeTests(IsolatedAsyncioTestCase):
    async def test_unknown_branch_of_requested_owner_is_not_an_empty_result(self):
        org = {"ИНН": PERIOD["inn"]}
        notice = {"Идентификатор": "f", "Тип": "RequirementFNS", "Направление": "Входящий",
                  "НашаОрганизация": {"СвЮЛ": org},
                  "Событие": [{"Идентификатор": "e", "ДатаВремя": "03.12.2026 09.00.00"}]}
        reply = {"Документ": [notice], "Навигация": {"ЕстьЕще": "Нет"}}
        with patch("documents.rpc", new=AsyncMock(return_value=reply)):
            with self.assertRaisesRegex(SabyError, "КПП"):
                await documents.reporting_events(None, PERIOD, notices_only=True)
            org["КПП"] = "987654321"
            self.assertFalse((await documents.reporting_events(None, PERIOD, notices_only=True))["items"])
