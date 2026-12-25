"""Current quantities in exactly one Saby Retail company and warehouse."""
from datetime import datetime
from decimal import Decimal
import json

from account_views import MOSCOW
from client import SabyError
from documents import pages


async def directory(client, args):
    company = int(args["company_id"]) if "company_id" in args else None
    page = int(args.get("page", 0))
    params = {"page": page, "pageSize": int(args.get("page_size", 100))}
    if company is None:
        path, key, identifier = "/company/list", "companies", "companyId"
    else:
        path, key, identifier = "/company/warehouses", "warehouses", "id"
        params["companyId"] = company
    result = await client.request("GET", path, params=params)
    if not isinstance(result, dict) or not isinstance(result.get("outcome"), dict):
        raise SabyError("Saby Retail не подтвердил полноту справочника.")
    rows, more = result.get(key), result["outcome"].get("hasMore")
    if not isinstance(rows, list) or type(more) is not bool or (more and not rows):
        raise SabyError("Saby Retail вернул неполную страницу справочника.")
    items = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get(identifier)) is not int or row[identifier] <= 0:
            raise SabyError("В справочнике Saby Retail не указан числовой код.")
        if company is None:
            items.append({"company_id": row[identifier], "name": row.get("name"),
                          "inn": row.get("INN"), "kpp": row.get("KPP")})
        else:
            if row.get("companyId", company) != company:
                raise SabyError("Справочник Saby вернул склад другой компании.")
            items.append({"company_id": company, "warehouse_id": row[identifier], "name": row.get("name")})
    return {"items": items, "has_more": more, "next_page": page + 1 if more else None}


async def balances(client, args):
    company, warehouse = int(args["company_id"]), int(args["warehouse_id"])
    async for rows in pages(lambda a: directory(client, a), {"company_id": company}):
        selected = next((row for row in rows if row["warehouse_id"] == warehouse), None)
        if selected:
            break
    else:
        raise SabyError("Выбранный склад не найден у этой компании в Saby Retail. Сверьте компанию и код склада.")

    # Retail normally omits warehouse and company columns. Never aggregate scopes.
    requested = [int(uid) for uid in args.get("item_ids", [])]
    filters = {"companies": [company], "warehouses": [warehouse]}
    if requested:
        filters["nomenclatures"] = requested
    else:
        filters["priceListIds"] = [int(args["price_list_id"])]
    params = {key: json.dumps(values, separators=(",", ":")) for key, values in filters.items()}
    result = await client.request("GET", "/nomenclature/balances", params=params)
    rows = result.get("balances") if isinstance(result, dict) else None
    if rows == {}:  # Saby can return an empty object for a warehouse with no matching items.
        rows = []
    if not isinstance(rows, list):
        raise SabyError("Saby Retail не вернул список остатков.")
    if "outcome" in result and (not isinstance(result["outcome"], dict)
                                or result["outcome"].get("hasMore") is not False):
        raise SabyError("Список остатков неполный. Уточните товары для проверки.")
    amounts = {}
    for row in rows:
        uid = row.get("nomenclature") if isinstance(row, dict) else None
        if type(uid) is not int or uid <= 0 or uid in amounts or (requested and uid not in requested):
            raise SabyError("Проверьте товары. В остатках пропущен, повторяется или не совпадает код товара.")
        if row.get("companyId", company) != company or row.get("warehouseId", warehouse) != warehouse:
            raise SabyError("Компания или склад в ответе Saby не совпадает с запросом.")
        value = row.get("balance")
        if type(value) not in (int, float) or not Decimal(str(value)).is_finite():
            raise SabyError("В ответе Saby не подтверждено количество товара.")
        amounts[uid] = format(Decimal(str(value)), "f")
    missing = [uid for uid in requested if uid not in amounts]
    ids = [uid for uid in requested if uid in amounts] if requested else sorted(amounts)
    start, limit = int(args.get("offset", 0)), int(args.get("limit", 100))
    return {"source": "Saby Retail / Остатки", "warehouse": selected,
            "observed_at": datetime.now(MOSCOW).isoformat(timespec="seconds"),
            "items": [{"item_id": uid, "quantity": amounts[uid]} for uid in ids[start:start + limit]],
            "missing_item_ids": missing, "returned_by_saby": len(ids),
            "next_offset": start + limit if start + limit < len(ids) else None,
            "complete": bool(requested) and not missing and start == 0 and limit >= len(ids),
            "coverage": "Текущие остатки одного склада. Пропуск не означает ноль."
                        + ("" if requested else " Состав прайса отдельно не сверялся.")}
