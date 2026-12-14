import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID

import documents
import document_index
from client import SabyClient, SabyError
import httpx


ORG = {"inn": "1234567890", "kpp": "123456789"}
PERIOD = {**ORG, "date_from": "2026-12-01", "date_to": "2026-12-31"}
PAGE = {"Навигация": {"ЕстьЕще": "Нет"}}
UID = str(UUID(int=1))


def doc(**changes):
    return {
        "Идентификатор": UID,
        "НашаОрганизация": {"СвЮЛ": {"ИНН": ORG["inn"], "КПП": ORG["kpp"]}},
        "Контрагент": {"Идентификатор": 513, "СвЮЛ": {
            "Название": "ООО Ёж", "ИНН": "0123456789", "КПП": "012345678",
            "Паспорт": "private-passport", "Адрес": "private-address"}},
        "Номер": "001-Я", "Тип": "СчетВх", "Дата": "03.12.2026",
        "СсылкаНаАрхив": "https://example.invalid/private-link",
        "ИдентификаторСеанса": "private-session", "Вложение": [{"Тело": "private-body"}],
        **changes,
    }


class DocumentIndexTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "SABY_STATE_DIR": str(self.root), "SABY_APP_CLIENT_ID": "synthetic-app",
        }))
        self.rpc = self.enterContext(patch.object(documents, "rpc", AsyncMock()))

    async def listing(self, docs, filters=PERIOD):
        self.rpc.return_value = {**PAGE, "Документ": docs}
        return await documents.list_documents(None, {**filters, "document_type": "СчетВх"})

    async def events(self, docs, filters=PERIOD):
        self.rpc.return_value = {**PAGE, "Реестр": [{"Документ": d} for d in docs]}
        return await documents.list_incoming(None, filters)

    async def test_merge_across_sources_and_minimal_storage(self):
        await self.events([doc()])
        self.assertEqual(document_index.search(ORG)["items"][0]["direction"], "Входящий")
        await self.listing([doc(Контрагент=None, Номер="  ", Дата=None)])
        self.rpc.return_value = {"Документ": doc(
            Номер="002", Дата="", Тип=None, Направление=None,
            Контрагент={"СвЮЛ": {"ИНН": "0123456789", "Название": ""}})}
        await documents.read_document(None, {"document_id": UID})
        page = document_index.search({
            **ORG, "party_name": "ёж", "party_id": "513", "party_kpp": "012345678",
            "number": "002", "document_type": "СчетВх", "direction": "Входящий",
            "document_id": UID, "party_inn": "0123456789",
            "date_from": "2026-12-03", "date_to": "2026-12-03",
        })
        self.assertEqual(len(page["items"]), 1)
        item = page["items"][0]
        self.assertTrue(item.pop("observed_at"))
        self.assertEqual(item, {
            "document_id": UID, "number": "002", "date": "2026-12-03",
            "document_type": "СчетВх", "direction": "Входящий",
            "party_name": "ООО Ёж", "party_id": "513",
            "party_inn": "0123456789", "party_kpp": "012345678",
        })
        self.assertEqual(self.rpc.await_count, 3)
        self.assertEqual(len(document_index.search(ORG)["items"]), 1)
        self.assertFalse(document_index.search({**ORG, "party_name": "%"})["items"])
        for path in self.root.iterdir():
            self.assertNotIn(b"private-", path.read_bytes())

    async def test_organization_app_and_profile_isolation(self):
        branch = {**ORG, "kpp": "123456788"}
        other = {**ORG, "inn": "7777777777"}
        ip = {"inn": "123456789012"}
        await self.listing([doc()], {"date_from": "2026-12-01", "date_to": "2026-12-31"})
        for scope in (branch, other, ip):
            self.assertEqual(document_index.search(scope)["items"], [])
        with patch.dict(os.environ, {"SABY_APP_CLIENT_ID": "different-app"}):
            self.assertEqual(document_index.search(ORG)["items"], [])
        with patch.dict(os.environ, {"SABY_STATE_DIR": str(self.root / "another-profile")}):
            self.assertEqual(document_index.search(ORG)["items"], [])
        for invalid in ({"inn": ORG["inn"]}, {**ip, "kpp": ORG["kpp"]}, {}):
            with self.assertRaises(SabyError):
                document_index.search(invalid)
        self.rpc.return_value = doc(
            НашаОрганизация={"СвФЛ": {"ИНН": ip["inn"]}},
            Контрагент={"СвФЛ": {"Фамилия": "Тестов", "Имя": "Иван", "ИНН": "123456789001"}})
        await documents.read_document(None, {"document_id": UID})
        person = document_index.search(ip)["items"][0]
        self.assertEqual(person["party_name"], "Тестов Иван")
        self.assertIsNone(person["party_id"])
        self.assertEqual(document_index.search(ORG)["items"][0]["party_name"], "ООО Ёж")

    async def test_foreign_or_unknown_owner_rejects_page_before_indexing(self):
        for fetch in (self.listing, self.events):
            for foreign in (None, {"СвЮЛ": {"ИНН": ORG["inn"], "КПП": "123456788"}},
                            {"СвЮЛ": {"ИНН": "7777777777", "КПП": ORG["kpp"]}}):
                with self.assertRaises(SabyError):
                    await fetch([doc(), doc(Идентификатор=str(UUID(int=2)), НашаОрганизация=foreign)])
                self.assertEqual(document_index.search(ORG)["items"], [])
        self.rpc.return_value = {"Документ": doc()}
        with self.assertRaises(SabyError):
            await documents.read_document(None, {"document_id": str(UUID(int=2))})
        self.assertEqual(document_index.search(ORG)["items"], [])

    async def test_pagination_and_incomplete_records(self):
        await self.listing([doc(Идентификатор=str(UUID(int=i)), Дата=f"0{i}.12.2026")
                            for i in (1, 2, 3)])
        first = document_index.search({**ORG, "limit": 2})
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_offset"], 2)
        self.assertEqual([i["date"] for i in first["items"]], ["2026-12-03", "2026-12-02"])
        last = document_index.search({**ORG, "offset": first["next_offset"]})
        self.assertFalse(last["has_more"])
        self.assertIsNone(last["next_offset"])
        self.assertEqual(last["items"][0]["document_id"], UID)
        with self.assertRaises(SabyError):
            document_index.search({**ORG, "date_from": "2026-12-31", "date_to": "2026-12-01"})
        await self.events([doc(НашаОрганизация={"СвЮЛ": {"ИНН": ORG["inn"]}}, Номер="other")],
                          {k: v for k, v in PERIOD.items() if k != "kpp"})
        self.assertFalse(document_index.search({**ORG, "number": "other"})["items"])

    async def test_unavailable_index_does_not_break_document_reads(self):
        with patch("document_index.sqlite3.connect", side_effect=OSError("private-detail")):
            result = await self.listing([doc()])
            self.assertEqual(result["result"]["Документ"][0]["Идентификатор"], UID)
            self.assertIn("index_warning", result)
            self.assertNotIn("private-detail", str(result))

    async def test_replaced_party_never_inherits_old_identifier_or_name(self):
        await self.events([doc()])
        self.rpc.return_value = doc(Контрагент={"СвЮЛ": {"ИНН": "7777777777"}}, Номер=None)
        await documents.read_document(None, {"document_id": UID})
        current = document_index.search(ORG)["items"][0]
        self.assertEqual(current["number"], "001-Я")
        self.assertEqual(current["party_inn"], "7777777777")
        for name in ("party_id", "party_name", "party_kpp"):
            self.assertIsNone(current[name])
        self.assertEqual(document_index.search({**ORG, "party_name": "Ёж"})["items"], [])

    async def test_name_change_without_matching_identifiers(self):
        await self.events([doc()])
        await self.events([doc(Контрагент={"СвЮЛ": {"Название": "ООО Другая"}})])
        row = document_index.search(ORG)["items"][0]
        self.assertEqual(row["party_name"], "ООО Другая")
        for key in ("party_id", "party_inn", "party_kpp"):
            self.assertIsNone(row[key])

    async def test_profile_change_during_read(self):
        async def switch(*args):
            os.environ["SABY_APP_CLIENT_ID"] = "other"
            return doc()
        self.rpc.side_effect = switch
        result = await documents.read_document(None, {"document_id": UID})
        self.assertIn("index_warning", result)
        self.assertFalse(document_index.search(ORG)["items"])

    async def test_reused_token_cannot_populate_another_profile(self):
        self.rpc.return_value = doc()
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"token": "fake"}))
        async with httpx.AsyncClient(transport=transport) as http:
            client = SabyClient(http, service_credentials={"app_client_id": "synthetic-app"})
            await client.get_token()
            for env in ({"SABY_STATE_DIR": str(self.root / "other")}, {"SABY_APP_CLIENT_ID": "different"}):
                with patch.dict(os.environ, env):
                    await documents.read_document(client, {"document_id": UID})
                    self.assertFalse(document_index.search(ORG)["items"])
