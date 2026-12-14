from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import print_trade
from client import SabyError
from pypdf import PdfReader


def example():
    return {
        "number": "Т-17", "date": "2026-12-14", "basis": "Договор № 8 от 01.12.2026",
        "seller": {"name": "ООО «Тестовый продавец»", "inn": "0000000000", "kpp": "000000000",
                   "address": "Тестовый город, ул. Продавца, д. 1",
                   "signer_role": "Директор", "signer_name": "Тестовый Т. Т."},
        "buyer": {"name": "ИП Тестовый покупатель", "inn": "000000000000",
                  "address": "Тестовый город, ул. Покупателя, д. 2"},
        "bank": {"name": "ТЕСТОВЫЙ БАНК", "account": "0" * 20, "corr_account": "0" * 20,
                 "bik": "000000000"},
        "items": [
            {"name": "Печать <А4> & упаковка", "unit": "шт.", "unit_code": "796",
             "quantity": "1,5", "price": 100, "vat": "22"},
            {"name": "Доставка", "unit": "усл.", "quantity": 1, "price": "10.005", "vat": "none"},
        ], "prices_include_vat": False,
    }


def pdf(kind, data):
    payload = print_trade.render(kind, data)
    assert payload.startswith(b"%PDF-")
    return PdfReader(BytesIO(payload)).pages


class TradePrintTests(unittest.TestCase):
    def test_invoice_qr_and_total_include_tax_and_half_up_rounding(self):
        data = example()
        before = deepcopy(data)
        with patch.object(print_trade, "payment_qr", wraps=print_trade.payment_qr) as qr:
            pages = pdf("invoice", data)
        self.assertEqual(data, before)
        self.assertEqual(len(pages), 1)
        self.assertLess(pages[0].mediabox.width, pages[0].mediabox.height)
        text = pages[0].extract_text()
        for value in ("Счёт на оплату № Т-17", "14 декабря 2026", "Печать <А4> & упаковка",
                      "193,01", "33,00", "Без НДС", "Директор", "Оплата по QR"):
            self.assertIn(value, text)
        contents, = qr.call_args.args
        self.assertTrue(contents.startswith("ST00012|"))
        self.assertIn("|Sum=19301|", contents)
        self.assertIn("Оплата по счёту № Т-17 от 14.12.2026", contents)
        self.assertNotIn("ElbaBillId", contents)

    def test_upd_is_primary_document_without_bank(self):
        data = example()
        del data["bank"]
        data["prices_include_vat"] = True
        data["items"][0].update(price="122.00", quantity="2")
        pages = pdf("upd", data)
        self.assertEqual(len(pages), 1)
        self.assertGreater(pages[0].mediabox.width, pages[0].mediabox.height)
        text = " ".join(pages[0].extract_text().split())
        for value in ("Универсальный передаточный документ", "Статус 2", "Т-17", "14.12.2026",
                      data["basis"], "796", "200,00", "44,00", "244,00", "254,01",
                      "Тестовый Т. Т.", "Продавец", "Покупатель", "НДС", "передал", "получил"):
            self.assertIn(value, text)
        self.assertNotIn("счёт-фактура", text.casefold())
        self.assertNotIn("Оплата по QR", text)

    def test_zero_rate_distinct_from_tax_exempt(self):
        for kind in ("upd", "invoice"):
            data = example()
            data["items"][0]["vat"] = "0"
            text = pdf(kind, data)[0].extract_text().casefold()
            self.assertIn("0%", text)
            self.assertIn("без ндс", " ".join(text.split()))

    def test_rows_repeat_headers_on_new_pages(self):
        data = example()
        data["items"] = [dict(data["items"][0], name=f"Строка-{i:03d}") for i in range(110)]
        for kind in ("upd", "invoice"):
            pages = pdf(kind, data)
            self.assertGreater(len(pages), 1)
            texts = [" ".join(page.extract_text().split()) for page in pages]
            text = " ".join(texts)
            for i in range(110):
                self.assertEqual(text.count(f"Строка-{i:03d}"), 1)
            self.assertIn("20 130,00", text)
            for page in texts:
                if "Строка-" in page:
                    self.assertIn("Цена", page)

    def test_invalid_inputs_raise_saby_error(self):
        for kind, field in (("upd", "basis"), ("invoice", "bank"), ("other", "bank")):
            with self.subTest(kind=kind), self.assertRaises(SabyError):
                data = example()
                data.pop(field)
                print_trade.render(kind, data)
        for field, value in (("price", "-1"), ("price", "NaN"), ("price", "1e999"),
                             ("quantity", False), ("quantity", 0), ("vat", "15")):
            with self.subTest(field=field, value=value), self.assertRaises(SabyError):
                data = example()
                data["items"][0][field] = value
                print_trade.render("invoice", data)
        for field, value in (("date", "2026-02-30"), ("items", []), ("prices_include_vat", "false")):
            with self.subTest(field=field), self.assertRaises(SabyError):
                print_trade.render("upd", dict(example(), **{field: value}))
        data = example()
        data["bank"]["bik"] = "1234"
        with self.assertRaises(SabyError):
            print_trade.render("invoice", data)
