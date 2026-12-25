"""Read the same account and calendar grids that a signed-in Saby user sees."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3

from playwright.async_api import async_playwright, Error as BrowserError
from client import SabyError
import ego_browser

BANK_URL = "https://bu.saby.ru/page/money-bank-accounts"
STATEMENTS_URL = "https://bu.saby.ru/page/money-bank-extracts"
CALENDAR_URL = "https://bu.saby.ru/page/ereport-summary"
VIEWS = {
    "banks": (BANK_URL, '[data-qa="money-bank-purseTree-name"]'),
    "calendar": (CALENDAR_URL, '.EventsTable__GridBase__Head__TextBlock[title]'),
    "statements": (STATEMENTS_URL, '[data-qa="money-book__columns-date"]'),
}
MOSCOW = timezone(timedelta(hours=3))
SCRIPT = Path(__file__).with_name("account_view.js").read_text(encoding="utf-8")


def profile_root() -> Path:
    return Path(os.environ.get("SABY_STATE_DIR", Path.home() / ".saby-mcp"))


async def browser_context(playwright, visible=False):
    folder = profile_root() / "saby-browser"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return await playwright.chromium.launch_persistent_context(
        folder, channel="msedge" if os.name == "nt" else "chromium", headless=not visible,
        accept_downloads=False, chromium_sandbox=True, viewport={"width": 1920, "height": 1080},
    )


@asynccontextmanager
async def profile_lock():
    # Edge/Chromium accepts only one process per persistent profile. The watcher
    # and MCP are distinct processes, so an asyncio.Lock alone is insufficient.
    def acquire():
        root = profile_root()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(root / "browser-lock.sqlite3", timeout=50, check_same_thread=False)
        try:
            db.execute("BEGIN IMMEDIATE")
        except Exception:
            db.close()
            raise
        return db
    try:
        db = await asyncio.to_thread(acquire)
    except sqlite3.OperationalError:
        raise SabyError("Профиль Бухгалтерии занят или недоступен. Повторите запрос после завершения просмотра.") from None
    try:
        yield
    finally:
        db.close()


async def snapshot(kind, *, browser="playwright", as_of=None):
    url, ready = VIEWS[kind]
    query = {"kind": kind, "url": url, "ready": ready}
    if kind == "statements":
        query["as_of"] = as_of
    if browser == "ego":
        target = '[data-qa="row"] [column-key]' if kind == "calendar" else ready
        rows = await ego_browser.read(url, target, SCRIPT, query)
    else:
        rows = await playwright_rows(url, ready, query)
    if kind == "statements" and rows == []:
        raise SabyError("Не удалось подтвердить итоги за день. Проверьте дату и фильтры в разделе «Банк / Выписки».")
    if not isinstance(rows, list) or not rows:
        raise SabyError("Не удалось прочитать таблицу Saby целиком. Проверьте раздел и фильтры в выбранном браузере.")
    return rows


async def playwright_rows(url, ready, query):
    if not (profile_root() / "saby-browser").is_dir():
        raise SabyError("Для просмотра Бухгалтерии войдите один раз через account_views.py --login в профиле этого пользователя.")
    try:
        async with profile_lock(), async_playwright() as pw:
            context = await browser_context(pw)
            try:
                page = await context.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await page.locator(ready).first.wait_for(state="attached", timeout=30000)
                if page.url.split("?")[0].rstrip("/") != url:
                    raise SabyError("Проверьте вход в Бухгалтерию и доступ к выбранному разделу.")
                await page.locator('[data-qa="row"]').first.wait_for(state="attached")
                if query["kind"] == "calendar":
                    await page.locator('[data-qa="row"] [column-key]').first.wait_for(state="attached")
                return await page.evaluate(SCRIPT, query)
            finally:
                await context.close()
    except BrowserError:
        raise SabyError("Не удалось прочитать таблицу Saby. Проверьте вход, доступ, наличие браузера и свободен ли отдельный профиль.") from None


def account_label(value):
    def mask(match):
        return "••" + re.sub(r"\D", "", match[0])[-4:]

    return re.sub(r"\d(?:[\s.‐‑–—-]*\d){7,}", mask, " ".join(value.split()))


async def bank_balances(*, browser="playwright"):
    accounts = await snapshot("banks", browser=browser)
    for account in accounts:
        account.pop("row_id", None)
        account["account"] = account_label(account["account"])
        account["balance_display"] = account["balance"]
        value = "".join((account["balance"] or "").split()).replace(",", ".").replace("−", "-")
        match = re.fullmatch(r"(-?[0-9]+(?:\.[0-9]{1,2})?)(₽|RUB|USD|EUR|CNY|BYN|KZT)?", value)
        account["balance"] = str(Decimal(match[1])) if match else None
        account["currency"] = ("RUB" if match[2] == "₽" else match[2]) if match else None
    return {"source": BANK_URL, "observed_at": datetime.now(MOSCOW).isoformat(timespec="seconds"),
            "accounts": accounts, "coverage": "Строки загруженной таблицы с текущими фильтрами профиля. Валюта и дата выписки могут быть не указаны. Обмен — подпись Saby."}


def statement_amount(value):
    if isinstance(value, str):
        value = " ".join(value.split()).replace("−", "-").replace(",", ".")
        if not value:
            return None
        if re.fullmatch(r"(?:- ?)?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:\.[0-9]{1,2})?", value):
            return format(Decimal(value.replace(" ", "")), ".2f")
    raise SabyError("Не удалось прочитать сумму в выписке Saby.")


async def statement_totals(as_of=None, *, browser="playwright"):
    rows = await snapshot("statements", browser=browser, as_of=as_of)
    day = rows[0].get("date") if isinstance(rows[0], dict) else None
    if not isinstance(day, str) or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", day) or (as_of and as_of != day):
        raise SabyError("Дата выписки не подтверждена.")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise SabyError("Некорректная дата в выписке Saby.") from None
    accounts = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("date") != day:
            raise SabyError("Строки выписки относятся к разным датам.")
        amounts = {key: statement_amount(row.get(key)) for key in ("opening", "received", "spent", "closing")}
        if not any(value is not None for value in amounts.values()):
            raise SabyError("Saby не показал суммы в строке выписки.")
        if index == 0 and "account" not in row:
            totals = amounts
        elif index and isinstance(row.get("account"), str) and row["account"].strip():
            accounts.append({"account": account_label(row["account"]), **amounts})
        else:
            raise SabyError("Не удалось однозначно определить итог дня в выписке.")
    return {"source": STATEMENTS_URL, "observed_at": datetime.now(MOSCOW).isoformat(timespec="seconds"),
            "date": day, "totals": totals, "accounts": accounts, "complete": False,
            "coverage": "Итог Saby при текущих фильтрах. Отдельно показаны только раскрытые строки счетов. "
                        "Пустые суммы неизвестны. Свежую выписку у банка не запрашивали."}


MONTHS = "янв фев мар апр май июн июл авг сен окт ноя дек".split()


def standard_opening(title):
    """First day after a regular, completed reporting period for specified forms."""
    form, separator, period = title.casefold().partition(" за ")
    if not separator:
        return None
    if form == "персонифицированные сведения":
        match = re.fullmatch(r"([а-яё]+)\.?['’](\d{2})", period)
        if not match or match[1][:3] not in MONTHS:
            return None
        month, year = MONTHS.index(match[1][:3]) + 1, 2000 + int(match[2])
    elif form in ("расчет по страховым взносам", "расчёт по страховым взносам", "нд по ндс",
                  "6-ндфл", "налоговая декларация по усн"):
        quarter = re.fullmatch(r"(i|ii|iii|iv) кв\.?['’](\d{2})", period)
        if quarter and form != "налоговая декларация по усн":
            month, year = ("i", "ii", "iii", "iv").index(quarter[1]) * 3 + 3, 2000 + int(quarter[2])
        elif re.fullmatch(r"20\d{2}", period):
            month, year = 12, int(period)
        else:
            return None
    else:
        return None
    return date(year + (month == 12), month % 12 + 1, 1)


def report_windows():
    path = os.getenv("SABY_REPORT_WINDOWS")
    if not path:
        return {}
    try:
        rules = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        result = {}
        for rule in rules:
            key = (rule["organization"], rule["title"], date.fromisoformat(rule["due"]))
            start = date.fromisoformat(rule["opens_on"])
            if start > key[2] or key in result or not rule["source"].strip():
                raise ValueError
            result[key] = (start, rule["source"])
        return result
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        raise SabyError("Проверьте файл SABY_REPORT_WINDOWS: организацию, форму, даты, источник и дубли.") from None


def attention_reports(rows):
    keys = ("organization", "title", "status", "phase", "due", "opens_on", "opening_basis")
    items = [{key: row[key] for key in keys} for row in rows
             if row["phase"] in ("overdue", "open", "opening_unknown", "check_status")]
    return sorted(items, key=lambda row: row["due"])


async def report_calendar(organization=None, today=None, *, browser="playwright", attention_only=False):
    today = today or datetime.now(MOSCOW).date()
    rows = await snapshot("calendar", browser=browser)
    return calendar_result(rows, organization, today, attention_only=attention_only)


def calendar_result(rows, organization, today, *, attention_only=False):
    rules = report_windows()
    reports = []
    for item in rows:
        if organization and item["organization"] != organization:
            continue
        try:
            due = datetime.strptime(item["due"], "%d.%m.%y").date()
        except ValueError:
            raise SabyError("Формат срока сдачи в календаре Saby изменился.") from None
        start, basis = rules.get((item["organization"], item["title"], due), (None, None))
        if not basis:
            start = standard_opening(item["title"])
            basis = "После окончания обычного отчетного периода. Расчет по названию формы и периоду." if start else None
        status = item["status"]
        if not item["has_event"]:
            phase = "assignment_unconfirmed"
        elif status and all(label.strip().casefold() in ("отчет сдан", "отчёт сдан", "принято", "принят")
                            for label in status.split(" / ")):
            phase = "filed"
        elif status not in ("Не создано", "Не создан", "Черновик", "Подготовлен"):
            phase = "check_status"
        elif due < today:
            phase = "overdue"
        elif start is None:
            phase = "opening_unknown"
        elif start <= today:
            phase = "open"
        else:
            phase = "upcoming"
        reports.append({**item, "due": due.isoformat(), "opens_on": start.isoformat() if start else None,
                        "opening_basis": basis, "phase": phase})
    if organization and not reports:
        raise SabyError("Организация не найдена среди загруженных строк календаря. Проверьте название и фильтры.")
    if attention_only:
        reports = attention_reports(reports)
    return {"source": CALENDAR_URL, "as_of": today.isoformat(), "reports": reports,
            "coverage": "Загруженные строки и периоды таблицы Сдано | не сдано. Пустая ячейка не подтверждает обязанность."}


async def login():
    async with profile_lock(), async_playwright() as pw:
        context = await browser_context(pw, visible=True)
        try:
            page = await context.new_page()
            await page.goto(CALENDAR_URL, wait_until="domcontentloaded")
            await asyncio.to_thread(input, "Войдите в Saby, выберите организацию и после открытия календаря нажмите Enter здесь. ")
            await page.locator(".EventsTable__GridBase__Head__TextBlock[title]").first.wait_for(timeout=10000)
        finally:
            await context.close()


if __name__ == "__main__":
    args = argparse.ArgumentParser(description="Отдельный браузерный профиль Бухгалтерии Saby")
    args.add_argument("--login", action="store_true", required=True)
    args.parse_args()
    try:
        asyncio.run(login())
    except (BrowserError, SabyError):
        args.exit(1, "Вход не подтверждён. Проверьте доступ к календарю в отдельном окне и повторите запуск.\n")
