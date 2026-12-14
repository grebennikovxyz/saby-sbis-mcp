"""Profile-local metadata for documents already returned by Saby."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import os
import re
import sqlite3
from uuid import UUID

from account_views import profile_root
from client import SabyError, app_id


INN = {"type": "string", "pattern": r"^(?:[0-9]{10}|[0-9]{12})$"}
KPP = {"type": "string", "pattern": r"^[0-9]{9}$"}
TEXT = {"type": "string", "minLength": 1, "maxLength": 500}
DATE = {"type": "string", "format": "date"}
SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "inn": INN, "kpp": KPP, "party_inn": INN, "party_kpp": KPP,
        "party_id": TEXT, "party_name": {**TEXT, "description": "Часть названия без учёта регистра."},
        "document_id": {"type": "string", "format": "uuid"},
        "number": TEXT, "document_type": TEXT, "direction": TEXT,
        "date_from": DATE, "date_to": DATE,
        "offset": {"type": "integer", "minimum": 0, "maximum": 2147483647},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
    },
    "required": ["inn"],
    "if": {"properties": {"inn": {"pattern": "^[0-9]{10}$"}}},
    "then": {"required": ["kpp"]},
    "else": {"not": {"required": ["kpp"]}},
    "additionalProperties": False,
}


def scope():
    return app_id(), os.getenv("SABY_STATE_DIR")


def _path(expected=None):
    current = scope()
    if expected is not None and current != expected:
        raise SabyError("Изменился профиль Saby.")
    app, _ = current
    if not app:
        raise SabyError("Для поиска в локальном индексе выберите приложение Saby.")
    root = profile_root().resolve()
    digest = sha256(f"{root}\0{app}".encode()).hexdigest()
    return root / f"documents-{digest}.sqlite3"


def _value(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if text and len(text) <= 500 and "://" not in text and "\0" not in text:
            return text
    return None


def _details(party):
    if isinstance(party, dict):
        for key in ("СвЮЛ", "СвФЛ"):
            data = party.get(key)
            if isinstance(data, dict) and data:
                return data
    return {}


def _valid_owner(inn, kpp):
    if not isinstance(inn, str) or not re.fullmatch(INN["pattern"], inn):
        return False
    if len(inn) == 12:
        return not kpp
    return isinstance(kpp, str) and bool(re.fullmatch(KPP["pattern"], kpp))


def _metadata(doc, direction, document_type):
    owner = _details(doc.get("НашаОрганизация"))
    inn, kpp = _value(owner.get("ИНН")), _value(owner.get("КПП"))
    if not _valid_owner(inn, kpp):
        return None
    try:
        uid = str(UUID(str(doc.get("Идентификатор"))))
    except ValueError:
        return None
    party = doc.get("Контрагент")
    if not isinstance(party, dict):
        party = {}
    info = _details(party)
    name = _value(info.get("Название")) or _value(info.get("НазваниеПолное"))
    if not name and info is party.get("СвФЛ"):
        name = _value(" ".join(_value(info.get(k)) or "" for k in ("Фамилия", "Имя", "Отчество")))
    party_id = _value(party.get("Идентификатор")) or _value(info.get("Идентификатор"))
    party_inn, party_kpp = _value(info.get("ИНН")), _value(info.get("КПП"))
    raw_date = _value(doc.get("Дата"))
    try:
        pattern = "%Y-%m-%d" if raw_date and "-" in raw_date else "%d.%m.%Y"
        day = datetime.strptime(raw_date, pattern).date().isoformat() if raw_date else None
    except ValueError:
        day = None
    return (
        inn, kpp or "", uid, _value(doc.get("Номер")), day,
        _value(doc.get("Тип")) or document_type, _value(doc.get("Направление")) or direction,
        name, name.casefold() if name else None,
        party_inn if re.fullmatch(INN["pattern"], party_inn or "") else None,
        party_kpp if re.fullmatch(KPP["pattern"], party_kpp or "") else None,
        party_id,
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


# A sparse refresh can fill gaps, but a different confirmed party must never
# inherit identifiers, a name or a search key from the previous party.
_PARTY_UPDATE = ", ".join(
    f"""{field}=CASE WHEN excluded.party_id <> party_id OR excluded.party_inn <> party_inn
        OR excluded.party_kpp <> party_kpp
        OR (excluded.name_folded <> name_folded
            AND coalesce(excluded.party_id = party_id,0) = 0
            AND coalesce(excluded.party_inn = party_inn,0) = 0) THEN excluded.{field}
        ELSE coalesce(excluded.{field},{field}) END"""
    for field in ("party_name", "name_folded", "party_inn", "party_kpp", "party_id")
)


def remember(docs, *, expected, direction=None, document_type=None):
    """Return a warning if caching failed, without blocking the upstream read."""
    rows = [row for doc in docs if (row := _metadata(doc, direction, document_type))]
    if not rows:
        return None
    try:
        path = _path(expected)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                inn TEXT NOT NULL, kpp TEXT NOT NULL, document_id TEXT NOT NULL,
                number TEXT, date TEXT, document_type TEXT, direction TEXT,
                party_name TEXT, name_folded TEXT, party_inn TEXT, party_kpp TEXT,
                party_id TEXT, observed_at TEXT NOT NULL,
                PRIMARY KEY (inn, kpp, document_id))""")
            db.execute("""CREATE INDEX IF NOT EXISTS documents_by_date
                          ON documents(inn, kpp, date DESC, document_id)""")
            db.executemany(f"""INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(inn,kpp,document_id) DO UPDATE SET
                    number=coalesce(excluded.number,number),
                    date=coalesce(excluded.date,date),
                    document_type=coalesce(excluded.document_type,document_type),
                    direction=coalesce(excluded.direction,direction),
                    {_PARTY_UPDATE},
                    observed_at=excluded.observed_at""", rows)
    except (SabyError, OSError, sqlite3.Error, ValueError):
        return "Документы получены, но локальный индекс обновить не удалось."
    return None


def search(args):
    inn, kpp = args.get("inn"), args.get("kpp")
    if not _valid_owner(inn, kpp):
        raise SabyError("Для организации укажите ИНН и КПП, для ИП только 12-значный ИНН.")
    if args.get("date_from", "") > args.get("date_to", "9999-12-31"):
        raise SabyError("Начало периода должно быть не позже конца.")
    limit, offset = args.get("limit", 50), args.get("offset", 0)
    clauses = ["inn=?", "kpp=?"]
    params = [inn, kpp or ""]
    for column in ("party_inn", "party_kpp", "party_id", "number", "document_type", "direction", "document_id"):
        if column in args:
            clauses.append(f"{column}=?")
            params.append(str(UUID(args[column])) if column == "document_id" else args[column])
    if "party_name" in args:
        clauses.append("instr(name_folded,?)>0")
        params.append(args["party_name"].casefold())
    for key, condition in (("date_from", "date>=?"), ("date_to", "date<=?")):
        if key in args:
            clauses.append(condition)
            params.append(args[key])
    rows = []
    try:
        path = _path()
        if path.is_file():
            with closing(sqlite3.connect(path, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute(
                    """SELECT document_id,number,date,document_type,direction,
                       party_name,party_inn,party_kpp,party_id,observed_at FROM documents WHERE """
                    + " AND ".join(clauses) + " ORDER BY date DESC, document_id LIMIT ? OFFSET ?",
                    [*params, limit + 1, offset],
                ).fetchall()
    except (OSError, sqlite3.Error):
        raise SabyError("Не удалось прочитать локальный индекс документов.") from None
    return {
        "source": "Локальный индекс ранее прочитанных документов Saby",
        "scope": {"inn": inn, "kpp": kpp},
        "items": [dict(row) for row in rows[:limit]],
        "has_more": len(rows) > limit,
        "next_offset": offset + limit if len(rows) > limit else None,
        "coverage": "Только документы с подтверждённым владельцем, уже прочитанные этим профилем. Данные могут устареть.",
    }
