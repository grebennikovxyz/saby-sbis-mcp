"""A real browser with an empty profile. All HTTP requests stay in this fixture."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, SkipTest, TestCase
from unittest.mock import patch

import account_views
from client import SabyError
import shift_view


QUERY = {"organization": "ООО Пример", "register": "Касса 1", "date": "2026-12-05"}


def row(number="71", register="Касса 1", org="ООО Пример", day="05.12.2026"):
    return f"""
      <div data-qa="row" onclick="document.querySelector('dialog').showModal()">
        <div column-key="shift">Смена № {number}</div><div>{day}</div>
        <div>{org}</div><div>{register}</div>
        <span class="controls-DecoratorMoney">9 999,99</span>
        <button onclick="document.body.replaceChildren()">Закрыть смену</button>
      </div>"""


CARD = """
  <dialog>
    <h2>Кассовая смена № 71</h2>
    <div>ООО Пример</div><div>Касса 1</div><div>05.12.2026</div>
    <div>Смена открыта</div>
    <div><span>Открытие</span><span>08:15</span></div>
    <div><span>Чеков</span><span>29</span></div>
    <div><span>Старший смены</span><span>Иванов И.И.</span></div>
    <div><span>Выручка</span><span>1&nbsp;234,50 ₽</span></div>
    <div><span>Приход</span><span>1 550,50</span></div>
    <div><span>Наличные</span><span>500,00</span></div>
    <div><span>Эквайринг</span><span>700.5 ₽</span></div>
    <div><span>QR-СБП</span><span>80</span></div>
    <div hidden><span>Наличные</span><span>888,00</span></div>
    <div><span>Сумма</span><span>99 999,00</span></div>
    <button onclick="document.body.replaceChildren()">Закрыть смену</button>
  </dialog>"""


OFD_ROW = """
  <div class="shift-grid"><div data-qa="row" style="display:contents">
    <div class="DateItem_template">
      <span class="date_template" onclick="document.querySelector('dialog').showModal()">05.12.26</span>
    </div>
  </div></div>"""

OFD_CARD = """
  <dialog><div class="OFDShift-Dialog__container">
    <div><span>Касса 1</span><span class="OFDShift-Dialog__kkmCompanySplitter">/</span>
      <a class="OFDShift-Dialog__headerCompanyLink">ООО Пример</a></div>
    <div><span>Смена 5 дек'26</span><span class="OFDShift-Dialog-mainTab__number">№&nbsp;&#65279; 71</span>
      <span hidden class="OFDShift-Dialog-mainTab__number">№ 8</span></div>
    <div class="rtl_RetailShiftCard">
      <div><div></div><div><div><span>Наличные</span></div></div>
        <div><span class="controls-DecoratorMoney"><span>1 200</span><span>,15</span></span></div></div>
      <div><div></div><div><div><span>Эквайринг</span></div></div>
        <div><span class="controls-DecoratorMoney">140</span></div></div>
      <div><div></div><div><div><span>Безнал</span></div></div>
        <div><span class="controls-DecoratorMoney">140</span></div></div>
    </div>
  </div></dialog>"""


class TestShiftView(IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SABY_STATE_DIR": folder}))
        self.profile = Path(folder) / "saby-browser"

    async def read(self, html, **args):
        self.profile.mkdir(exist_ok=True)
        browser_context = account_views.browser_context

        async def isolated(pw):
            try:
                context = await browser_context(pw)
            except account_views.BrowserError as exc:
                if "not found" in str(exc) or "doesn't exist" in str(exc):
                    self.skipTest("Нужен установленный Edge или Chromium")
                raise
            await context.route("**/*", lambda route: route.fulfill(
                content_type="text/html; charset=utf-8", body=html))
            return context

        with patch.object(account_views, "browser_context", isolated):
            return await shift_view.read_shift({**QUERY, **args})

    async def test_exact_identity_only_visible_card_money_and_no_computed_total(self):
        html = row(register="Касса 10") + row(org="ООО Пример 2") + row(day="05.12.2025") + row() + CARD
        result = await self.read(html)
        self.assertEqual(result["shift_number"], "71")
        self.assertEqual(result["payments"], {"Наличные": "500.00", "Эквайринг": "700.50", "QR-СБП": "80.00"})
        self.assertEqual(result["totals"], {"Выручка": "1234.50", "Приход": "1550.50"})
        self.assertEqual(result["details"], {"Открытие": "08:15", "Чеков": "29", "Старший смены": "Иванов И.И."})
        self.assertEqual(result["state"], "open")
        self.assertTrue(result["observed_at"])
        self.assertNotIn("999", json.dumps(result))

    async def test_missing_profile_does_not_start_browser(self):
        with self.assertRaisesRegex(SabyError, "login"):
            await shift_view.read_shift(QUERY)
        self.assertFalse(self.profile.exists())

    def test_unreliable_or_missing_payment_values_are_not_reported_as_zero(self):
        for pairs in (
            [("Сумма", "900")], [("Наличные", "1 30,00")], [("Эквайринг", "2,00 USD")],
            [("Наличные", "1"), ("наличные", "2")], [("СБП", "100"), ("Старший смены", "200,17 ₽")],
        ):
            with self.subTest(pairs=pairs), self.assertRaises(SabyError):
                shift_view.parse_fields(pairs)


class TestShiftPage(TestCase):
    """Reuse the isolated browser but give each view test its own page and routes."""
    @classmethod
    def setUpClass(cls):
        folder = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, {"SABY_STATE_DIR": folder}))
        cls.runner = cls.enterClassContext(asyncio.Runner())
        pw = cls.runner.run(account_views.async_playwright().start())
        cls.addClassCleanup(lambda: cls.runner.run(pw.stop()))
        try:
            cls.context = cls.runner.run(account_views.browser_context(pw))
        except account_views.BrowserError as exc:
            if "not found" in str(exc) or "doesn't exist" in str(exc):
                raise SkipTest("Нужен установленный Edge или Chromium") from None
            raise
        cls.addClassCleanup(lambda: cls.runner.run(cls.context.close()))
        cls.runner.run(cls.context.route("**/*", lambda route: route.abort()))

    def read(self, html, **args):
        async def run():
            page = await self.context.new_page()
            try:
                await page.route("**/*", lambda route: route.fulfill(
                    content_type="text/html; charset=utf-8", body=html))
                return await shift_view.read_page(page, {**QUERY, **args})
            finally:
                await page.close()
        return self.runner.run(run())

    def test_multiple_shifts_require_selection_before_reading_payments(self):
        result = self.read(row() + row("72") + CARD)
        self.assertEqual(result["status"], "choice_required")
        self.assertEqual(result["shift_numbers"], ["71", "72"])
        self.assertNotIn("payments", result)
        self.assertNotIn("totals", result)

    def test_ofd_date_only_requires_verified_card_before_reporting(self):
        result = self.read(OFD_ROW + OFD_CARD)
        self.assertEqual(result["shift_number"], "71")
        self.assertEqual(result["payments"], {"Наличные": "1200.15", "Эквайринг": "140.00", "Безнал": "140.00"})
        self.assertEqual(result["totals"], {})
        for options in ({"organization": "ООО Пример 2"}, {"register": "Касса 10"}, {"shift_number": "7"}):
            with self.subTest(options=options), self.assertRaisesRegex(SabyError, "реквизиты"):
                self.read(OFD_ROW + OFD_CARD, **options)
        with self.assertRaisesRegex(SabyError, "реквизиты"):
            self.read(OFD_ROW + OFD_CARD.replace("5 дек", "6 дек"))

    def test_ofd_never_guesses_between_two_date_only_rows_or_clicks_an_action(self):
        unsafe = OFD_ROW.replace('<span class="date_template"', '<span role="button" class="date_template"')
        for rows in (OFD_ROW * 2, unsafe):
            with self.assertRaisesRegex(SabyError, "фильтр"):
                self.read(rows + OFD_CARD, shift_number="71")

    def test_ofd_short_date_cannot_identify_another_century(self):
        with self.assertRaises(SabyError):
            self.read(OFD_ROW + OFD_CARD, date="1926-12-05")

    def test_redirect_before_click_never_yields_amounts(self):
        html = '<script>history.replaceState({}, "", "/page/other")</script>' + OFD_ROW + OFD_CARD
        with self.assertRaises(SabyError):
            self.read(html)

    def test_refuse_wrong_card_even_when_row_matches(self):
        with self.assertRaisesRegex(SabyError, "реквизиты карточки"):
            self.read(row() + CARD.replace("Касса 1", "Касса 10"))

    def test_number_filter_date_with_time_and_late_card_contents(self):
        correct = row(day="05.12.2026 08:15").replace("<div>ООО Пример</div>", "")
        correct = correct.replace("document.querySelector('dialog').showModal()", "showCard()")
        html = """<div role="combobox" aria-label="Организация">ООО Пример</div>
            <dialog></dialog>
            <script>
              function showCard() {
                const card = document.querySelector("dialog");
                card.showModal();
                setTimeout(() => card.innerHTML = document.querySelector("template").innerHTML, 200);
              }
            </script>""" + row("72") + correct + "<template>" + CARD.split("<dialog>")[1].split("</dialog>")[0] + "</template>"
        result = self.read(html, shift_number="71")
        self.assertEqual(result["payments"]["Эквайринг"], "700.50")

    def test_other_date_only_in_filter_then_scroll_past_unrelated_virtual_rows(self):
        html = """<section aria-label="Фильтры">
          <label>Дата<input type="date" value="2026-12-09"></label>
          <label>Касса<select><option>Касса 10</option><option>Касса 1</option></select></label>
          <button onclick="document.body.replaceChildren()">Открыть смену</button>
        </section>
        <div id="list" style="height:100px;overflow-y:auto"><div style="height:550px">
          <div id="rows" style="position:sticky;top:0"></div>
        </div></div>
        <script>
          function render() {
            const found = document.querySelector("input").value === "2026-12-05" &&
              document.querySelector("select").value === "Касса 1" && list.scrollTop >= 280;
            rows.innerHTML = document.querySelector(found ? "#wanted" : "#other").innerHTML;
          }
          list.onscroll = render;
          document.onchange = render;
          window.onload = render;
        </script>"""
        html += '<template id="other">' + row(day="09.12.2026") + '</template>'
        html += '<template id="wanted">' + row() + '</template>' + CARD
        result = self.read(html)
        self.assertEqual(result["totals"]["Выручка"], "1234.50")
        self.assertEqual(result["applied_filters"], ["register", "date"])

    def test_unsupported_filters_and_wrong_day_are_not_a_zero_turnover_answer(self):
        with self.assertRaisesRegex(SabyError, "фильтр"):
            self.read(row(day="09.12.2026") + CARD)

    def test_never_activate_an_action_button_even_if_its_caption_is_a_shift_number(self):
        html = row().replace("Смена № 71", "<button>Смена № 71</button>")
        with self.assertRaisesRegex(SabyError, "фильтр"):
            self.read(html + CARD)
