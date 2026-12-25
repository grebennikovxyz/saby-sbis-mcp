"""Read-only, bounded work list from the reporting API and the visible calendar."""
import asyncio
from datetime import datetime, timedelta

import account_views
from client import SabyError
import documents
from ego_browser import interactive_browser


def name_key(value):
    return " ".join(value.replace("«", "").replace("»", "").replace('"', "").casefold().split())


def labels(org):
    names = [org.get("Название"), org.get("НазваниеПолное")]
    if len(org.get("ИНН", "")) == 12 and org.get("Фамилия") and org.get("Имя"):
        names.append("ИП " + " ".join(org.get(k, "") for k in ("Фамилия", "Имя", "Отчество")))
    return {name_key(name) for name in names if name and name.strip()}


async def calendar_items(client, args, today, limit):
    # Saby labels calendar rows by name. Never join on a substring, a first
    # row or a name shared across different tax numbers or requested branches.
    owners = {}
    async for page in documents.page_results(lambda a: documents.list_organizations(client, a), {"page_size": 200}):
        for org in page["items"]:
            owner = (org.get("ИНН"), org.get("КПП") if args.get("kpp") else None)
            for label in labels(org):
                owners.setdefault(label, set()).add(owner)
        if page.get("next_page", 0) and page["next_page"] >= 10:
            raise SabyError("Справочник организаций прочитан не полностью.")
    target = (args["inn"], args.get("kpp"))
    allowed = {name for name, keys in owners.items() if keys == {target}}
    if not allowed:
        raise SabyError("Не подтверждена организация календаря.")
    rows = await account_views.snapshot("calendar", browser=interactive_browser())
    names = {row["organization"] for row in rows if name_key(row["organization"]) in allowed}
    if len(names) != 1:
        raise SabyError("Не удалось выбрать единственную строку календаря.")
    calendar = account_views.calendar_result(rows, names.pop(), today, attention_only=True)
    return section(calendar["reports"], limit, True, calendar["coverage"])


def section(items, limit, complete, coverage):
    return {"status": "ok" if complete and len(items) <= limit else "partial", "items": items[:limit],
            "found": len(items), "coverage": coverage}


async def notice_items(client, args, today, limit):
    start = today - timedelta(days=args.get("days", 30) - 1)
    period = {"date_from": start.isoformat(), "date_to": today.isoformat()}
    filters = {"inn": args["inn"], "kpp": args.get("kpp"), **period, "page_size": 50}
    latest = {}
    count = 0
    complete = True
    async for page in documents.page_results(
        lambda a: documents.reporting_events(client, a, notices_only=True), filters, cursor=True
    ):
        count += 1
        for item in page["items"]:
            uid = item["document_id"]
            when = documents.report_time(item["event_at"])
            if uid not in latest or when > latest[uid][0]:
                latest[uid] = (when, item)
        if count == 10 and page["has_more"]:
            complete = False
            break
    waiting = [item for _, item in latest.values() if item["reply_status"] != "sent"]
    waiting.sort(key=lambda item: (item["reply_status"] != "needs_response", item["response_due"] or "9999-12-31"))
    fields = ("document_id", "notice_kind", "title", "sender", "event_at", "status", "reply_status", "response_due")
    items = [{k: row.get(k) for k in fields} for row in waiting]
    return {**section(items, limit, complete, "Письма и требования с событиями за период. Неясные статусы нужно проверить."),
            **period, "pages_read": count, "period_scanned": complete}


async def summary(client, args):
    documents.organization_filter(args)
    today = datetime.now(account_views.MOSCOW).date()
    limit = args.get("limit", 10)

    async def collect(fetch, message):
        try:
            return await fetch(client, args, today, limit)
        except (SabyError, OSError, KeyError, TypeError, ValueError, AttributeError):
            return {"status": "unavailable", "message": message}

    calendar, notices = await asyncio.gather(
        collect(calendar_items, "Календарь не проверен. Сверьте название организации, КПП и вход в Бухгалтерию."),
        collect(notice_items, "Письма не проверены. Проверьте доступ к отчётности и повторите запрос."),
    )
    return {"as_of": today.isoformat(), "inn": args["inn"], "kpp": args.get("kpp"),
            "complete": calendar["status"] == notices["status"] == "ok",
            "calendar": calendar, "notices": notices}
