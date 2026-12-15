"""Read a single retail shift card from the signed-in accounting browser."""
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError, async_playwright

import account_views
import ego_browser
from client import SabyError


SHIFT_URL = "https://bu.saby.ru/page/ofd-shift"
SCRIPT = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
SHIFT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "organization": {"type": "string", "minLength": 1, "maxLength": 250, "pattern": r"\S",
                         "description": "Название организации как в Бухгалтерии."},
        "register": {"type": "string", "minLength": 1, "maxLength": 180, "pattern": r"\S",
                     "description": "Точное название кассы в списке смен."},
        "date": {"type": "string", "format": "date", "description": "Дата смены в списке, ГГГГ-ММ-ДД."},
        "shift_number": {"type": "string", "pattern": "^[0-9]{1,16}$",
                         "description": "Номер смены без знака №, если за день было несколько смен."},
    },
    "required": ["organization", "register", "date"],
}
TOTALS = {"выручка", "приход", "возврат прихода", "возврат расчета", "возврат расчёта"}
PAYMENTS = {"наличные", "наличными", "эквайринг", "безнал", "безналичные", "безналичными", "банковская карта",
            "картой", "сбп", "qr-сбп", "qr-терминал", "интернет", "сертификат", "бонусы", "кредит"}
DETAILS = {"открытие", "закрытие", "открыта", "закрыта", "чеков", "количество чеков", "старший смены"}
MONEY = re.compile(r"([−-]? ?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[.,][0-9]{1,2})?) ?(?:₽|руб\.?|р\.|RUB)?")
FILTER_NAMES = {"organization": "Организация", "register": "Касса", "date": "Дата"}
DATE_CELL = '.shift-grid [data-qa="row"] .DateItem_template .date_template'
ROWS = f'{DATE_CELL}:visible, [data-qa="row"]:visible, tr:has(td):visible, [role="row"]:visible'


def parse_fields(pairs):
    result = {"payments": {}, "totals": {}, "details": {}}
    seen = set()
    for label, value in pairs:
        key = label.casefold().replace("‑", "-")
        if key in TOTALS or key in PAYMENTS:
            field = "totals" if key in TOTALS else "payments"
            match = MONEY.fullmatch(value)
            if not match:
                raise SabyError("Не удалось однозначно прочитать сумму в карточке смены.")
            amount = match[1].replace(" ", "").replace(",", ".").replace("−", "-")
            value = format(Decimal(amount), ".2f")
        elif key in DETAILS and 0 < len(value) <= 100:
            field = "details"
            if key == "старший смены" and MONEY.fullmatch(value):
                raise SabyError("Вместо имени старшего в карточке показана сумма. Проверьте смену вручную.")
        else:
            continue
        if key in seen:
            raise SabyError("В карточке смены повторяются поля. Проверьте их вручную.")
        seen.add(key)
        result[field][label] = value
    if not result["payments"]:
        raise SabyError("В карточке не видна разбивка по способам оплаты. Проверьте раздел «Выручка».")
    return result


def check_page(page):
    url = urlsplit(page.url)
    if f"{url.scheme}://{url.netloc}{url.path.rstrip('/')}" != SHIFT_URL:
        raise SabyError("Проверьте вход в Бухгалтерию и доступ к разделу «Смены».")


async def apply_filters(page, args):
    """Only native, labelled view filters. Never type into a card or submit a form."""
    area = page.locator('[aria-label="Фильтры"], [role="search"], [data-qa*="filter" i]')
    applied = []
    for key, name in FILTER_NAMES.items():
        check_page(page)
        kind = 'input[type="date"]' if key == "date" else "select:not([multiple])"
        labelled = (page.get_by_label(name, exact=True) if key == "date"
                    else page.get_by_role("combobox", name=name, exact=True))
        control = area.locator(kind + ":visible:enabled").and_(labelled)
        if await control.count() != 1 or await control.evaluate(
            """el => !!el.closest('form, dialog, [role=dialog], .controls-Popup, .controls-SlidingPanel')"""
        ):
            continue
        if key == "date":
            if not await control.is_editable():
                continue
            await control.fill(args[key], timeout=3000)
            if await control.input_value() != args[key]:
                continue
        else:
            options = await control.locator("option:enabled").evaluate_all(
                "opts => opts.map(o => o.label)"
            )
            if options.count(args[key]) != 1:
                continue
            await control.select_option(label=args[key], timeout=3000)
        applied.append(key)
    return applied


async def read_page(page, args):
    await page.goto(SHIFT_URL, wait_until="domcontentloaded", timeout=45000)
    check_page(page)
    await page.locator(ROWS + ', [aria-label="Фильтры"]:visible, [role="search"]:visible').first.wait_for(timeout=20000)
    applied = await apply_filters(page, args)
    try:
        await page.locator(ROWS).first.wait_for(timeout=12000)
    except BrowserError:
        raise SabyError("В реестре смен не видны строки. Проверьте фильтры.") from None
    check_page(page)
    selection = await page.evaluate(SCRIPT, request_for(args))
    check_page(page)
    return result_for(args, applied, selection)


def request_for(args):
    day = date.fromisoformat(args["date"])
    return {**args, "day": day.strftime("%d.%m.%Y"), "shortDay": day.strftime("%d.%m.%y"),
            "month": account_views.MONTHS[day.month - 1], "url": SHIFT_URL, "dateCell": DATE_CELL}


def result_for(args, applied, selection):
    unsupported = [name for key, name in FILTER_NAMES.items() if key not in applied]
    notice = (" Использованы текущие фильтры кабинета для полей " + ", ".join(unsupported) + ".") if unsupported else ""
    base = {**args, "source": SHIFT_URL, "applied_filters": applied,
            "coverage": "Проверены загруженные строки. Только распознанные способы оплаты, без суммирования." + notice}
    if "choices" in selection:
        return {**base, "status": "choice_required", "shift_numbers": selection["choices"]}
    if selection.get("ambiguousDate"):
        raise SabyError("В списке несколько смен за этот день без номеров. Выберите кассу в фильтре Бухгалтерии или проверьте карточку вручную.")
    if not selection.get("opened"):
        raise SabyError("Не удалось однозначно выбрать смену. Проверьте дату, организацию и кассу в фильтрах." + notice)
    number = selection["opened"]
    card = selection.get("card")
    if not card or not isinstance(number, str) or not re.fullmatch(r"[0-9]{1,16}", number) or (
        args.get("shift_number") and args["shift_number"] != number
    ):
        raise SabyError("Не совпали реквизиты карточки смены. Проверьте организацию, кассу, дату и номер.")
    return {**base, "status": "ok", "shift_number": number, "state": card["state"],
            "observed_at": datetime.now(account_views.MOSCOW).isoformat(timespec="seconds"),
            **parse_fields(card["pairs"])}


async def read_shift(args: dict, *, browser="playwright") -> dict:
    if browser == "ego":
        ready = DATE_CELL + ', [data-qa="row"], tr:has(td), [role="row"]'
        selection = await ego_browser.read(SHIFT_URL, ready, SCRIPT, request_for(args))
        return result_for(args, [], selection)
    if not (account_views.profile_root() / "saby-browser").is_dir():
        raise SabyError("Войдите в отдельный профиль Бухгалтерии через account_views.py --login.")
    try:
        async with account_views.profile_lock(), async_playwright() as pw:
            context = await account_views.browser_context(pw)
            try:
                return await read_page(await context.new_page(), args)
            finally:
                await context.close()
    except BrowserError:
        raise SabyError("Не удалось прочитать карточку смены. Проверьте вход, доступ и фильтры Бухгалтерии.") from None
