import json
import os
import unittest
from unittest.mock import patch
import httpx

from client import SabyError
import parties

ORG = "11111111-1111-4111-8111-111111111111"
ASK = {"organization_id": ORG, "inn": "0000000000"}
CARD = {"name": "Учебный пример", "inn": ASK["inn"], "id": ORG}


class PartyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"ELBA_API_TOKEN": "first", "DADATA_API_KEY": "second"})
        env.start()
        self.addCleanup(env.stop)
        self.requests = []

    async def lookup(self, *responses, args=ASK):
        pages = iter(responses)

        def handler(req):
            self.requests.append(req)
            answer = next(pages)
            if isinstance(answer, int):
                return httpx.Response(answer)
            return httpx.Response(200, json=answer)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await parties.search(args, http)

    async def test_async_elba_only_and_card_fields(self):
        task = {"id": ORG, "type": "searchContractors"}
        out = await self.lookup({**task, "status": "inProcess"}, {**task, "status": "completed", "result": {
            "contractors": [dict(CARD, comment="hidden")]}})
        self.assertEqual(out["source"], "elba")
        self.assertEqual(out["items"][0]["elba_id"], ORG)
        self.assertNotIn("hidden", str(out))
        self.assertEqual(self.requests[1].url.path, f"/v1/long-running-tasks/{ORG}")

    async def test_empty_elba_then_dadata_scoped_keys_and_queries(self):
        row = {"value": "Пример", "data": {"inn": ASK["inn"], "kpp": "000000001",
               "address": {"value": "Примерная улица"}, "state": {"status": "ACTIVE"}}}
        out = await self.lookup({"contractors": []}, {"suggestions": [row]})
        self.assertEqual(out["source"], "dadata")
        self.assertEqual(out["items"][0]["address"], "Примерная улица")
        first, second = self.requests
        self.assertEqual(first.headers["X-Kontur-ApiKey"], "first")
        self.assertNotIn("Authorization", first.headers)
        self.assertTrue(str(second.url).endswith("/findById/party"))
        self.assertEqual(second.headers["Authorization"], "Token second")
        self.assertNotIn("X-Kontur-ApiKey", second.headers)
        self.assertEqual(json.loads(second.content), {"query": ASK["inn"], "count": 20})

    async def test_never_fall_through_invalid_elba_result(self):
        for page in [401, 429, 302, {}, {"contractors": None}, {"contractors": [{}]},
                     {"contractors": [], "status": "inProcess"}, {"contractors": [], "hasMore": True},
                     {"contractors": [], "total": 1}, {"contractors": [], "error": "invalid"},
                     {"contractors": [dict(CARD, inn="5555555555")]}]:
            self.requests.clear()
            with self.assertRaises(SabyError):
                await self.lookup(page)
            self.assertEqual(len(self.requests), 1)

    async def test_multiple_cards_or_own_organizations_require_choice(self):
        out = await self.lookup({"contractors": [CARD, dict(CARD, id="21111111-1111-4111-8111-111111111111")]})
        self.assertEqual(out["status"], "choice_required")
        org = {"id": ORG, "inn": "000000000000", "kpp": None}
        out = await self.lookup({"organizations": [org, dict(org, id="21111111-1111-4111-8111-111111111111")]},
                                args={"name": "Пример"})
        self.assertEqual(out["status"], "choose_organization")
        self.assertEqual(len(self.requests), 2)

    async def test_own_organization_without_name(self):
        org = {"id": ORG, "inn": "000000000000", "kpp": None}
        out = await self.lookup({"organizations": [org]}, {"contractors": [CARD]}, args={"inn": ASK["inn"]})
        self.assertEqual(out["organization_id"], ORG)
        self.assertEqual(out["source"], "elba")

    async def test_name_query_and_missing_key(self):
        args = {"organization_id": ORG, "name": "Учебный пример"}
        result = await self.lookup({"contractors": []}, {"suggestions": []}, args=args)
        self.assertEqual(result["status"], "not_found")
        self.assertTrue(self.requests[-1].url.path.endswith("/suggest/party"))
        with patch.dict(os.environ, {"DADATA_API_KEY": ""}):
            result = await self.lookup({"contractors": []})
            self.assertEqual(result["status"], "dadata_key_required")
            self.assertNotIn("first", str(result))
            self.assertIn("registration", str(result))

    async def test_no_elba_key_stops_locally(self):
        with patch.dict(os.environ, {"ELBA_API_TOKEN": ""}):
            self.assertEqual((await self.lookup())["status"], "elba_key_required")
            self.assertFalse(self.requests)
