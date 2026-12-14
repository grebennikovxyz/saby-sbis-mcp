from base64 import b64decode, b64encode
from io import BytesIO
from types import SimpleNamespace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pypdf import PdfReader
import server
from test_print_m2 import example as m2
from test_print_trade import example as trade


async def call(name, args):
    return await server.call_tool(None, SimpleNamespace(name=name, arguments=args))


class PrintToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_import_to_power_of_attorney(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {"SABY_STATE_DIR": root}), \
                patch("httpx.AsyncClient.send", side_effect=AssertionError("network forbidden")):
            invoice = trade()
            invoice["items"] = [dict(invoice["items"][0], name="Картон белый", unit="кг", quantity="2,5")]
            pdf = await call("print_invoice", invoice)
            self.assertFalse(pdf.is_error, pdf.content[0].text)
            data = await server.invoke("read_trade_attachment",
                                       {"format": "pdf", "content_base64": pdf.content[1].resource.blob}, None)
            self.assertTrue(data["needs_review"])
            self.assertEqual(data["items"][0]["name"], "Картон белый")
            self.assertIn("Т-17", data["basis"])
            self.assertIn("продавец", data["seller"]["name"])
            args = dict(m2(), organization=invoice["buyer"], items=data["items"],
                        supplier={"name": data["seller"]["name"]}, basis=data["basis"])
            pdf = await call("print_m2", args)
            self.assertFalse(pdf.is_error, pdf.content[0].text)
            resource = pdf.content[1].resource
            self.assertEqual(resource.mime_type, "application/pdf")
            pages = PdfReader(BytesIO(b64decode(resource.blob))).pages
            self.assertIn("Т-17", pages[0].extract_text())
            self.assertIn("Картон белый", pages[1].extract_text())
            self.assertIn("Две целых пять десятых", pages[1].extract_text())
            self.assertEqual(list(Path(root).rglob("*")), [])

    async def test_local_upd_and_schema_errors_do_not_disclose_data(self):
        data = trade()
        del data["bank"]
        result = await call("print_upd", data)
        self.assertFalse(result.is_error, result.content[0].text)
        self.assertTrue(b64decode(result.content[1].resource.blob).startswith(b"%PDF-"))
        private = m2()
        private["representative"]["passport_number"] = "secret-value"
        for name, args in [
            ("print_m2", private), ("print_m2", {**m2(), "date": "2026-02-30"}),
            ("print_m2", {**m2(), "supplier": {"name": "   "}}),
            ("print_invoice", data), ("print_upd", {**data, "prices_include_vat": 1}),
            ("search_counterparty", {"inn": "0000000000", "passport": "secret-value"}),
            ("read_trade_attachment", {"format": "pdf", "path": "/private"}),
            ("get_accounting_shift_payments", {"url": "https://example.org"}),
        ]:
            failure = await call(name, args)
            self.assertTrue(failure.is_error, name)
            self.assertNotIn("secret-value", failure.content[0].text)

    async def test_upload_xml(self):
        raw = ('<Файл><Документ><СвСчФакт НомерСчФ="35" ДатаСчФ="14.12.2026"/>'
               '<ТаблСчФакт><СведТов НаимТов="Ткань" КолТов="2" ОКЕИ_Тов="006" НаимЕдИзм="м"/>'
               '</ТаблСчФакт></Документ></Файл>')
        data = await server.invoke("read_trade_attachment", {
            "format": "xml", "content_base64": b64encode(raw.encode()).decode()}, None)
        self.assertEqual(data["items"][0]["name"], "Ткань")
