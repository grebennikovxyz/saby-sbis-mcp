"""Read-only contractor lookup. Only an explicit empty Elba page permits DaData."""
import asyncio
import json
import os
import re
from uuid import UUID

import httpx

from client import SabyError

ELBA = "https://elba-api.kontur.ru/v1"
DADATA = "https://suggestions.dadata.ru/suggestions/api/4_1/rs"
LOOKUP_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "organization_id": {"type": "string", "format": "uuid", "description": "Своя организация в Эльбе."},
        "inn": {"type": "string", "pattern": "^(?:[0-9]{10}|[0-9]{12})$"},
        "kpp": {"type": "string", "pattern": "^[0-9]{4}[0-9A-Z]{2}[0-9]{3}$"},
        "name": {"type": "string", "maxLength": 160, "pattern": r"\S",
                 "description": "Только название организации, без иных данных из документа."},
    },
    "oneOf": [{"required": ["inn"]}, {"required": ["name"]}],
    "dependentRequired": {"kpp": ["inn"]},
}


def setup():
    return {"elba_configured": bool(os.getenv("ELBA_API_TOKEN", "").strip()),
            "dadata_configured": bool(os.getenv("DADATA_API_KEY", "").strip()),
            "registration": "https://dadata.ru/registration/", "key_page": "https://dadata.ru/profile/#info",
            "message": "В окружении MCP укажите ELBA_API_TOKEN и отдельно DADATA_API_KEY. Не присылайте ключи в чат."}


async def _request(http, url, headers, body=None):
    provider = "Эльба" if url.startswith(ELBA + "/") else "DaData"
    try:
        async with http.stream("GET" if body is None else "POST", url, headers=headers,
                               json=body, follow_redirects=False, timeout=18) as response:
            if response.status_code not in (200, 202):
                raise SabyError(f"{provider} вернула ошибку HTTP {response.status_code}. Проверьте доступ.")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 8_000_000:
                    raise SabyError(f"{provider} вернула слишком большой ответ. Уточните ИНН.")
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("error") or data.get("errors"):
                raise ValueError
            return data
    except (httpx.HTTPError, ValueError, RecursionError):
        raise SabyError(f"{provider} не вернула корректный ответ. Поиск остановлен.") from None


def _rows(data, field):
    rows = data.get(field)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise SabyError("В ответе нет подтверждённого списка. Поиск остановлен.")
    return rows


def _elba_card(row, *, own=False):
    try:
        uid = str(UUID(str(row.get("id"))))
    except ValueError:
        raise SabyError("Эльба вернула карточку без идентификатора.") from None
    card = {field: row[field] for field in ("inn", "kpp", "name", "shortName", "address", "ogrn")
            if isinstance(row.get(field), str) and row[field].strip()}
    if not own and not card.get("name"):
        raise SabyError("Эльба вернула карточку без названия.")
    return {**card, "elba_id": uid}


async def _elba(http, headers, org, filters):
    cards = {}
    for offset in range(0, 5000, 100):
        page = await _request(http, f"{ELBA}/organizations/{org}/contractors/search", headers,
                              {"filter": filters, "offset": offset, "limit": 100})
        if "contractors" not in page and "id" in page:
            try:
                task = UUID(str(page["id"]))
            except ValueError:
                raise SabyError("Эльба не подтвердила задачу поиска.") from None
            state = page
            for attempt in range(16):
                if state.get("type") != "searchContractors" or state.get("id") != str(task):
                    raise SabyError("Эльба не подтвердила задачу поиска.")
                if state.get("status") == "completed" and isinstance(state.get("result"), dict):
                    page = state["result"]
                    break
                if state.get("status") != "inProcess":
                    raise SabyError("Поиск в Эльбе завершился ошибкой.")
                if attempt:
                    await asyncio.sleep(min(0.25 * attempt, 1.5))
                state = await _request(http, f"{ELBA}/long-running-tasks/{task}", headers)
            else:
                raise SabyError("Эльба ещё выполняет поиск. Повторите позже.")
        if set(page) != {"contractors"}:
            raise SabyError("Эльба не подтвердила полный результат поиска.")
        rows = _rows(page, "contractors")
        for row in rows:
            card = _elba_card(row)
            if card["elba_id"] in cards or any(card.get(f) != filters[f] for f in ("inn", "kpp") if f in filters):
                raise SabyError("Эльба вернула повтор или карточку с другими реквизитами. Проверьте выбор.")
            cards[card["elba_id"]] = card
        if len(rows) < 100:
            return list(cards.values())
    raise SabyError("Слишком много карточек в Эльбе. Уточните поиск по ИНН и КПП.")


async def _dadata(http, filters, key):
    action = "findById" if "inn" in filters else "suggest"
    body = {"query": filters.get("inn") or filters["name"], "count": 20}
    if "kpp" in filters:
        body["kpp"] = filters["kpp"]
    reply = await _request(http, f"{DADATA}/{action}/party",
                           {"Authorization": f"Token {key}", "Accept": "application/json"}, body)
    items = []
    for candidate in _rows(reply, "suggestions"):
        data = candidate.get("data")
        if not isinstance(data, dict) or not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", str(data.get("inn"))):
            raise SabyError("DaData вернула неполную карточку.")
        if any(data.get(f) != filters[f] for f in ("inn", "kpp") if f in filters):
            raise SabyError("DaData вернула другие реквизиты. Уточните ИНН и КПП.")
        def field(key, sub):
            return data[key].get(sub) if isinstance(data.get(key), dict) else None
        name = field("name", "short_with_opf") or field("name", "full_with_opf") or candidate.get("value")
        if not isinstance(name, str) or not name.strip():
            raise SabyError("DaData вернула карточку без названия.")
        items.append({"name": name, "inn": data["inn"], "kpp": data.get("kpp"), "ogrn": data.get("ogrn"),
                      "address": field("address", "value"), "status": field("state", "status")})
    return items


async def search(args, http):
    key = os.getenv("ELBA_API_TOKEN", "").strip()
    if not key:
        return {**setup(), "status": "elba_key_required"}
    headers = {"X-Kontur-ApiKey": key}
    if org := args.get("organization_id"):
        org = str(UUID(org))
    else:
        orgs = []
        for offset in range(0, 5000, 100):
            page = await _request(http, f"{ELBA}/organizations?limit=100&offset={offset}", headers)
            rows = _rows(page, "organizations")
            orgs.extend(_elba_card(row, own=True) for row in rows)
            if len(rows) < 100:
                break
        if not orgs:
            raise SabyError("Этому ключу Эльбы недоступны организации.")
        if len(orgs) > 1:
            return {"status": "choose_organization", "source": "elba", "organizations": orgs}
        org = orgs[0]["elba_id"]
    filters = {field: args[field].strip() for field in ("name", "inn", "kpp") if field in args}
    items = await _elba(http, headers, org, filters)
    source = "elba"
    if not items:
        dadata = os.getenv("DADATA_API_KEY", "").strip()
        if not dadata:
            return {**setup(), "status": "dadata_key_required", "source": "elba", "items": []}
        items = await _dadata(http, filters, dadata)
        source = "dadata"
    status = "not_found"
    if items:
        status = "found" if len(items) == 1 and "inn" in filters else "choice_required"
    return {"source": source, "organization_id": org, "status": status, "items": items}
