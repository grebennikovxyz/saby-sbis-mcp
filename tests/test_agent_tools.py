import json
import os
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from jsonschema import ValidationError

import documents
import server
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
