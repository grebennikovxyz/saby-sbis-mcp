from io import BytesIO
import unittest

from pypdf import PdfReader
from client import SabyError
import print_m2


def example():
    return {
        "number": "38", "date": "2026-12-14", "valid_until": "2026-12-29",
        "organization": {"name": "ООО «Учебная типография»", "inn": "0000000000",
                         "kpp": "000000000", "address": "г. Примерск, ул. Бумажная, д. 7"},
        "okpo": "00000000", "bank": {"name": "Учебный банк", "account": "0" * 20},
        "representative": {"name": "Петров Пётр Петрович", "position": "Экспедитор",
                           "passport_series": "0000", "passport_number": "000000",
                           "issued_by": "Учебный отдел г. Примерска", "issued_on": "2020-02-20"},
        "supplier": {"name": "ООО «Учебный поставщик»", "inn": "0000000000"},
        "basis": "Счёт № Т-17 от 14.12.2026",
        "items": [{"name": "Бумага <А4> & упаковка", "unit": "пач.", "quantity": "12"},
                  {"name": "Картон", "unit": "кг", "quantity": "1,5"}],
    }


class PrintM2Tests(unittest.TestCase):
    def test_stub_front_back_and_quantities(self):
        pages = PdfReader(BytesIO(print_m2.render(example()))).pages
        self.assertEqual(len(pages), 2)
        front, back = [p.extract_text() for p in pages]
        for text in ["0315001", "Петров Пётр", "29.12.2026", "Т-17", "Учебный банк",
                     "20.02.2020", "000000", "отреза", "М-2"]:
            self.assertIn(text, front)
        for text in ["Бумага <А4> & упаковка", "Двенадцать", "Одна целая пять десятых",
                     "Руководитель", "Главный бухгалтер"]:
            self.assertIn(text, back)
        self.assertNotIn("Паспорт", back)
        # Long-edge duplex. The receipt must be detachable without losing the reverse.
        heights = {}
        for page, marker in zip(pages, ("Линия отреза", "Оборотная сторона")):
            def position(text, cm, tm, *args):
                if marker in text:
                    heights[marker] = cm[5] + tm[5]
            page.extract_text(visitor_text=position)
        self.assertLess(heights["Оборотная сторона"], heights["Линия отреза"] - 10)

    def test_handwritten_passport_is_explicit(self):
        data = example()
        data["representative"] = {"name": "Петров Пётр Петрович", "position": "Экспедитор",
                                  "fill_passport_by_hand": True}
        page = PdfReader(BytesIO(print_m2.render(data))).pages[0]
        self.assertIn("Паспорт", page.extract_text())
        self.assertNotIn("000000 ", page.extract_text().split("Паспорт")[-1])

    def test_long_item_list_has_last_line_and_signed_end_only(self):
        data = example()
        data["items"] = [dict(data["items"][0], name=f"Упаковка {i} " + "крафт " * 16) for i in range(100)]
        pages = PdfReader(BytesIO(print_m2.render(data))).pages
        self.assertGreater(len(pages), 3)
        text = "".join(p.extract_text() for p in pages)
        self.assertIn("Упаковка 99", text)
        self.assertEqual(text.count("Главный бухгалтер"), 1)

    def test_multiples_of_ten(self):
        data = example()
        data["items"] = [dict(data["items"][0], quantity=n) for n in (10, "1000", "10,50")]
        page = PdfReader(BytesIO(print_m2.render(data))).pages[1]
        for label in ("Десять", "Одна тысяча", "Десять целых пять десятых"):
            self.assertIn(label, page.extract_text())

    def test_invalid_dates_and_quantities(self):
        for change in [{"valid_until": "2026-12-13"}, {"date": "2026-02-31"},
                       {"items": []}, {"representative": dict(example()["representative"], issued_on="2027-01-01")},
                       *[{"items": [dict(example()["items"][0], quantity=q)]}
                         for q in ["0", "-3", "0.0000001", "пять"]]]:
            with self.assertRaises(SabyError):
                print_m2.render(dict(example(), **change))
