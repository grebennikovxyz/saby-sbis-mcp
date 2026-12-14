"""Schemas and in-memory delivery for unsigned paper documents."""
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

from client import SabyError
from document_files import file_result
import print_m2
import print_trade


def obj(props, *required):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def text(size):
    return {"type": "string", "maxLength": size, "pattern": r"\S", "not": {"pattern": r"[\u0000-\u001f]"}}


def digits(pattern):
    return {"type": "string", "pattern": "^" + pattern + "$"}


def items(extra):
    props = {"name": text(1000), "unit": text(30), "quantity": NUMBER, **extra}
    return {"type": "array", "minItems": 1, "maxItems": 500,
            "items": obj(props, *(k for k in props if k != "unit_code"))}


DATE = {"type": "string", "format": "date", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
NUMBER = {"anyOf": [{"type": "number", "minimum": 0, "exclusiveMaximum": 10**16},
                    digits(r"[0-9]{1,16}(?:[.,][0-9]{1,6})?")]}
PARTY = {"name": text(160), "inn": digits("[0-9]{10}(?:[0-9]{2})?"),
         "kpp": digits("[0-9]{4}[0-9A-Z]{2}[0-9]{3}")}
COMPANY = obj({**PARTY, "address": text(400)}, "name", "inn", "address")
SIGNATORY = {**COMPANY["properties"], "signer_name": text(100), "signer_role": text(100)}
BANK = {"name": text(45), "bik": digits("[0-9]{9}"), "account": digits("[0-9]{20}"),
        "corr_account": digits("[0-9]{20}")}
COMMON = {"number": text(40), "date": DATE, "basis": text(300)}
TRADE = {**COMMON, "seller": obj({**SIGNATORY, "phone": text(60), "email": text(120), "website": text(150)},
                                 "name", "inn", "address"),
         "buyer": obj(SIGNATORY, "name", "inn", "address"),
         "items": items({"price": NUMBER, "vat": {"enum": sorted(print_trade.RATES)},
                         "unit_code": digits("[0-9]{3,4}")}),
         "prices_include_vat": {"type": "boolean"}, "comment": text(1000)}
REQUIRED = ("number", "date", "seller", "buyer", "items", "prices_include_vat")
REP = {"name": text(120), "position": text(100), "passport_series": digits("[0-9]{2} ?[0-9]{2}"),
       "passport_number": digits("[0-9]{6}"), "issued_by": text(300), "issued_on": DATE}
MANUAL = obj({"name": REP["name"], "position": REP["position"], "fill_passport_by_hand": {"const": True}},
             "name", "position", "fill_passport_by_hand")
M2 = obj({**COMMON, "valid_until": DATE, "representative": {"oneOf": [obj(REP, *REP), MANUAL]},
          "organization": COMPANY, "okpo": digits("[0-9]{8}(?:[0-9]{2})?"),
          "consumer": COMPANY, "payer": COMPANY,
          "bank": obj({"name": text(160), "account": BANK["account"]}, "name", "account"),
          "supplier": obj(PARTY, "name"), "items": items({}), "director": text(100), "accountant": text(100)},
         *COMMON, "valid_until", "representative", "organization", "okpo", "bank", "supplier", "items")

FORMS = {
    "print_invoice": ("Локальный PDF счёта на оплату в рублях с QR. Укажите банк продавца и ставку каждой позиции.",
                      obj({**TRADE, "bank": obj(BANK, *BANK)}, *REQUIRED, "bank")),
    "print_upd": ("Бумажный УПД со статусом 2 для проверки и печати, без ЭДО и подписей.",
                  obj(TRADE, *REQUIRED, "basis")),
    "print_m2": ("Локальная М-2 для печати с корешком и оборотом. Для диктовки или проверенных позиций счёта. "
                 "По умолчанию плательщик и потребитель совпадают с доверителем. Банк плательщика.", M2),
}


def render(name, args):
    validator = Draft202012Validator(FORMS[name][1], format_checker=FormatChecker())
    err = next(validator.iter_errors(args), None)
    if err:
        # Never include values, unknown parameter names or the original validation error.
        path = list(map(str, err.absolute_path))
        if err.validator == "required":
            path.extend(k for k in err.validator_value if k not in err.instance)
        raise SabyError("Проверьте поля печатной формы" + (" (" + ".".join(path) + ")" if path else "") + ".")
    kind = name.removeprefix("print_")
    data = print_m2.render(args) if kind == "m2" else print_trade.render(kind, args)
    filename = kind + ".pdf"
    return file_result(f"saby://print/{uuid4()}/{filename}", filename, "application/pdf", data,
                       description=f"{filename} · PDF для проверки и печати. Без подписи и отправки.")
