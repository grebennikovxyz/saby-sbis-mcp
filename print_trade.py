"""Локальные PDF. Счёт и платёжный QR основаны на формах elba-documents 0.5.0.
УПД со статусом 2 предназначен для оформления передачи на бумаге.
"""
import os
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext
from datetime import date
from io import BytesIO
from pathlib import Path
from threading import Lock
from xml.sax.saxutils import escape

from num2words import num2words
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, KeepTogether, LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from client import SabyError
from print_payment import NUMBER_SIGN, payment_qr, payment_text

FONT_LOCK = Lock()


def font():
    with FONT_LOCK:
        if "TradeSans" not in pdfmetrics.getRegisteredFontNames():
            candidates = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arial.ttf",
                          Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                          Path("/System/Library/Fonts/Supplemental/Arial.ttf")]
            face = next((p for p in candidates if p.is_file()), None)
            if not face:
                raise SabyError("Для кириллического PDF установите Arial или DejaVu Sans.")
            bold = {"arial.ttf":"arialbd.ttf", "Arial.ttf":"Arial Bold.ttf", "DejaVuSans.ttf":"DejaVuSans-Bold.ttf"}[face.name]
            bold_face = face.with_name(bold)
            pdfmetrics.registerFont(TTFont("TradeBold", str(bold_face if bold_face.is_file() else face)))
            pdfmetrics.registerFont(TTFont("TradeSans", str(face)))
    return "TradeSans"


def money(amount):
    return format(amount.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), ",.2f").replace(",", " ").replace(".", ",")


def p(text, size=9, align=0, bold=False):
    style = ParagraphStyle("trade", fontName="TradeBold" if bold else "TradeSans", fontSize=size,
                           leading=size*1.2, alignment=align, splitLongWords=True)
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def grid(data, widths, commands=(), **kw):
    table = Table(data, colWidths=widths, hAlign="LEFT", **kw)
    table.setStyle(TableStyle([
        ("VALIGN", (0,0), (-1,-1), "TOP"), ("LEFTPADDING", (0,0), (-1,-1), 4),
        ("RIGHTPADDING", (0,0), (-1,-1), 4), ("TOPPADDING", (0,0), (-1,-1), 2),
        ("BOTTOMPADDING", (0,0), (-1,-1), 2), *commands]))
    return table


RATES = {"none", "0", "5", "7", "10", "20", "22"}
CENT = Decimal("0.01")


def quantity_or_price(value):
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]{1,16}(?:[.,][0-9]{1,6})?", value):
            raise SabyError("Цена и количество задаются числами с точностью до шести знаков.")
        value = value.replace(",", ".")
    elif type(value) not in (int, float, Decimal):
        raise SabyError("Укажите числовые цену и количество.")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or result >= 10**16 or result.as_tuple().exponent < -6:
        raise SabyError("Проверьте цену и количество, допустимо до шести знаков после запятой.")
    return result


def line_amounts(item, included):
    if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip() for k in ("name", "unit")):
        raise SabyError("Укажите наименование и единицу измерения для каждой позиции.")
    qty = quantity_or_price(item.get("quantity"))
    price = quantity_or_price(item.get("price"))
    rate = item.get("vat")
    if qty == 0 or not isinstance(rate, str) or rate not in RATES:
        raise SabyError("Проверьте количество и ставку НДС для каждой позиции.")
    pct = Decimal(0 if rate == "none" else rate)
    base = (price * qty).quantize(CENT, rounding=ROUND_HALF_UP)
    tax = (base * pct / (100 + pct if included else 100)).quantize(CENT, rounding=ROUND_HALF_UP)
    gross = base if included else base + tax
    return dict(item, net=gross - tax, gross=gross, tax=tax,
                price=price, quantity=qty, label="Без НДС" if rate == "none" else f"{rate}%")


def party(person):
    parts = [person["name"], "ИНН " + person["inn"]]
    if person.get("kpp"):
        parts.append("КПП " + person["kpp"])
    return ", ".join([*parts, person["address"]])


def decimal_text(value):
    return format(value.normalize(), "f").replace(".", ",")


def unit_price(value):
    return money(value) if value == value.quantize(CENT) else decimal_text(value)


def render(kind, data):
    """Render from supplied fields only. No signed document or remote record is created."""
    if kind not in ("invoice", "upd") or not isinstance(data, dict):
        raise SabyError("Выберите печатную форму счёта или УПД.")
    try:
        day = date.fromisoformat(data["date"])
        if day.isoformat() != data["date"]:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise SabyError("Укажите дату документа в формате ГГГГ-ММ-ДД.") from exc
    if not isinstance(data.get("number"), str) or not data["number"].strip():
        raise SabyError("Заполните номер документа.")
    for key in ("seller", "buyer"):
        side = data.get(key)
        if not isinstance(side, dict) or not all(isinstance(side.get(k), str) and side[k].strip()
                                                 for k in ("name", "inn", "address")):
            raise SabyError("Укажите наименование, ИНН и адрес каждой стороны.")
        kpp = side.get("kpp")
        if not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", side["inn"]) or (
                kpp and (not isinstance(kpp, str) or not re.fullmatch(r"[0-9]{4}[0-9A-Z]{2}[0-9]{3}", kpp))):
            raise SabyError("Проверьте ИНН и КПП сторон.")
    if kind == "invoice" and not isinstance(data.get("bank"), dict):
        raise SabyError("Для счёта нужны банковские реквизиты продавца.")
    if kind == "upd" and not (isinstance(data.get("basis"), str) and data["basis"].strip()):
        raise SabyError("Для УПД укажите основание передачи.")
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise SabyError("В документе должно быть от 1 до 500 позиций.")
    included = data.get("prices_include_vat")
    if not isinstance(included, bool):
        raise SabyError("Укажите, включён ли НДС в цены.")
    with localcontext() as context:
        context.prec = 48
        rows = [line_amounts(item, included) for item in items]
        total = sum(item["gross"] for item in rows)
        if total >= 10**16:
            raise SabyError("Сумма документа превышает 18 цифр в копейках.")
        font()
        build = _invoice if kind == "invoice" else _upd
        return build(data, day, rows, total)


def _invoice(bill, day, items, total):
    width = 537
    details = bill["seller"]
    seller = details["name"]
    bank = bill["bank"]
    qr = payment_qr(payment_text(bill, total))
    months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
    title = f"Счёт на оплату {NUMBER_SIGN} {bill['number']} от {day.day} {months[day.month-1]} {day.year}"
    stream = BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=23, rightMargin=23, topMargin=30,
                            bottomMargin=30, title=title, author=seller)
    header = [p(seller), Spacer(1, 8)]
    if details.get("address"):
        header.extend([p(details["address"]), Spacer(1, 8)])
    for key, label in [("phone","Телефон"), ("email","Эл. почта"), ("website","Сайт")]:
        if details.get(key):
            header.append(p(f"{label}: {details[key]}"))
    content = [grid([[header]], [width], minRowHeights=[116])]
    account_label = f"Сч. {NUMBER_SIGN}"
    content.append(grid([
        [p(bank["name"]), "", p("БИК"), p(bank["bik"])],
        ["", "", p(account_label), p(bank["corr_account"])],
        [p("Банк получателя",8), "", "", ""],
        [p(f"ИНН   {details.get('inn') or ''}"), p(f"КПП   {details.get('kpp') or ''}"),
         p(account_label), p(bank["account"])],
        [p(seller), "", "", ""],
        [p("Получатель",8), "", "", ""]],
        [157,162,44,174], [
            ("BOX",(0,0),(-1,-1),.6,colors.black),
            ("SPAN",(0,0),(1,1)), ("SPAN",(0,2),(1,2)), ("SPAN",(0,4),(1,4)),
            ("SPAN",(3,1),(3,2)), ("SPAN",(3,3),(3,5)),
            ("LINEBEFORE",(2,0),(2,5),.5,colors.black), ("LINEBEFORE",(3,0),(3,5),.5,colors.black),
            ("LINEBEFORE",(1,3),(1,3),.5,colors.black),
            ("LINEABOVE",(2,1),(3,1),.5,colors.black), ("LINEABOVE",(0,3),(3,3),.6,colors.black)],
        minRowHeights=[17,16,16,17,16,16]))
    with_tax = any(row["vat"] != "none" for row in items)
    price_label = "Цена без НДС" if with_tax and not bill["prices_include_vat"] else "Цена"
    rows = [[p(v, align=1) for v in (NUMBER_SIGN, "Товары (работы, услуги)", "Кол-во", "Ед.", price_label, "Сумма")]]
    amounts_by_rate = {}
    for index, item in enumerate(items, 1):
        rate = item["label"]
        amount = item["gross"] if item["vat"] == "none" else item["tax"]
        amounts_by_rate[rate] = amounts_by_rate.get(rate, Decimal(0)) + amount
        description = item["name"]
        if with_tax:
            description += "\n" + ("Без НДС" if item["vat"] == "none" else f"НДС {rate}")
        values = (index, description, decimal_text(item["quantity"]), item["unit"],
                  unit_price(item["price"]), money(item["gross"]))
        rows.append([p(v, align=(1,0,2,1,2,2)[i]) for i,v in enumerate(values)])
    parties = grid([[p("Поставщик:"), p(seller)], [p("Покупатель:"),p(party(bill["buyer"]))]],
                   [64, width-64-qr.width-91])
    block = grid([[parties, qr, [p("Оплата по QR",9,bold=True), Spacer(1,5),
                               p("Отсканируйте код с помощью банковского приложения",8)]]],
                 [width-qr.width-91, qr.width, 91], [
                     ("LEFTPADDING",(0,0),(1,0),0), ("RIGHTPADDING",(0,0),(1,0),0),
                     ("VALIGN",(2,0),(2,0),"MIDDLE")])
    content.extend([Spacer(1,18), p(title,14.5,1,True), Spacer(1,12), block, Spacer(1,18)])
    items = LongTable(rows, colWidths=[25,278,53,46,64,71], repeatRows=1, splitInRow=1, hAlign="LEFT")
    items.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.55,colors.black),("VALIGN",(0,0),(-1,-1),"TOP"),
                               ("TOPPADDING",(0,0),(-1,-1),2),("BOTTOMPADDING",(0,0),(-1,-1),2),
                               ("LEFTPADDING",(0,0),(-1,-1),4),("RIGHTPADDING",(0,0),(-1,-1),4)]))
    content.extend([items, Spacer(1,10)])
    summary = [[p("Итого к оплате:",align=2,bold=True),p(money(total),align=2,bold=True)]]
    for rate, value in amounts_by_rate.items():
        caption = "Без НДС" if rate == "Без НДС" else f"В том числе НДС {rate}:"
        summary.append([p(caption, align=2), p(money(value), align=2)])
    words = num2words(total, lang="ru", to="currency", currency="RUB", cents=False, separator=" ").capitalize()
    closing = [grid(summary,[width-86,86]),Spacer(1,16),p("Всего к оплате: "+words+".",10),
               Spacer(1,6),HRFlowable(width="100%", thickness=1.2, color=colors.black)]
    content.append(KeepTogether(closing))
    if bill.get("basis"):
        content.extend([Spacer(1, 8), p(f"Основание: {bill['basis']}")])
    if bill.get("comment"):
        content.extend([Spacer(1,8),p(bill["comment"])])
    content.append(KeepTogether([Spacer(1,35),grid([
        [p("Поставщик"),p(details.get("signer_role",""),align=1),"",p(details.get("signer_name",""),align=1)],
        ["",p("должность",8,1),p("подпись",8,1),p("расшифровка подписи",8,1)]],
        [74,193,121,149], [("LINEBELOW",(1,0),(-1,0),.45,colors.black)])]))
    doc.build(content)
    return stream.getvalue()


def _upd_items(items, total, included):
    widths = [24, 205, 41, 42, 61, 80, 90, 52, 85, 95]
    exempt = all(item["vat"] == "none" for item in items)
    price = "Цена с НДС" if included and not exempt else "Цена без НДС"
    columns = ("№", "Наименование товара,\nработы или услуги", "Код\nОКЕИ", "Ед.\nизм.",
               "Количество", price,
               "Стоимость\nбез НДС", "Ставка\nНДС", "Сумма НДС", "Стоимость\nс НДС")
    rows = [[p(label, 8, 1, True) for label in columns]]
    for index, item in enumerate(items, 1):
        values = (index, item["name"], item.get("unit_code") or "—", item["unit"],
                  decimal_text(item["quantity"]), unit_price(item["price"]), money(item["net"]),
                  item["label"], "—" if item["vat"] == "none" else money(item["tax"]), money(item["gross"]))
        rows.append([p(value, 8.5, align) for value, align in zip(values, (1,0,1,1,2,2,2,1,2,2))])
    tax = sum(item["tax"] for item in items)
    tax_sum = "Без НДС" if exempt else money(tax)
    rows.append([p("Всего по документу", 9, 2, True), "", "", "", "", "",
                 p(money(total - tax), 9, 2, True), "", p(tax_sum, 9, 2, True), p(money(total), 9, 2, True)])
    table = LongTable(rows, colWidths=widths, repeatRows=1, hAlign="LEFT", splitInRow=1)
    table.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), .5, colors.black),
        ("SPAN", (0,-1), (5,-1)), ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 3), ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        ("LEFTPADDING", (0,0), (-1,-1), 3), ("RIGHTPADDING", (0,0), (-1,-1), 3),
    ]))
    return table


def _signatures(person, seller):
    action = ("Товар передал, услуги, результаты работ сдал [10]" if seller else
              "Товар получил, услуги, результаты работ принял [15]")
    when = "Дата отгрузки, передачи [11]" if seller else "Дата получения, приёмки [16]"
    info = "Иные сведения об отгрузке [12]" if seller else "Иные сведения о получении [17]"
    responsibility = "Ответственный за правильность оформления " + ("[13]" if seller else "[18]")
    title = "Экономический субъект " + ("[14]" if seller else "[19]")

    def row(role="", name=""):
        return grid([[p(role, 8, 1), "", p(name, 8, 1)],
                     [p("должность", 7, 1), p("подпись", 7, 1), p("Ф. И. О.", 7, 1)]],
                    [134, 93, 148], [("LINEBELOW", (0,0), (-1,0), .45, colors.black)],
                    minRowHeights=[21, 10])

    return [p(action, 9, bold=True), row(person.get("signer_role", ""), person.get("signer_name", "")),
            Spacer(1, 3), p(when + "  «____» ______________ 20____ г.", 8.5),
            Spacer(1, 7), p(info + "  __________________________________________", 8),
            Spacer(1, 8), p(responsibility, 9, bold=True), row(), Spacer(1, 2),
            p(f"{title}    {person['name']}", 8.5)]


def _upd(data, day, items, total):
    stream = BytesIO()
    title = f"Универсальный передаточный документ № {data['number']} от {day:%d.%m.%Y}"
    doc = SimpleDocTemplate(stream, pagesize=landscape(A4), leftMargin=23, rightMargin=23,
                            topMargin=19, bottomMargin=23, title=title, author=data["seller"]["name"])
    heading = grid([[p(title, 14, bold=True), p("Статус 2", 11, 1, True)]], [689, 86],
                   [("BOX", (1,0), (1,0), .75, colors.black), ("VALIGN", (0,0), (-1,0), "MIDDLE")])
    details = grid([
        [p("Продавец", bold=True), p(party(data["seller"]))],
        [p("Покупатель", bold=True), p(party(data["buyer"]))],
        [p("Валюта", bold=True), p("Российский рубль, код 643")],
    ], [80, 695])
    columns = grid([[_signatures(data["seller"], True), _signatures(data["buyer"], False)]],
                   [387.5, 387.5], [("LINEBEFORE", (1,0), (1,0), .5, colors.black),
                                    ("LINEABOVE", (0,0), (-1,0), .75, colors.black),
                                    ("TOPPADDING", (0,0), (-1,0), 7)])
    content = [heading, Spacer(1, 3), p("Первичный передаточный документ", 9),
               Spacer(1, 4), details, Spacer(1, 8),
               _upd_items(items, total, data["prices_include_vat"]), Spacer(1, 8),
               p(f"Основание передачи (сдачи) / получения (приёмки) [8]    {data['basis']}", 9),
               Spacer(1, 5), p("Данные о транспортировке и грузе [9]    " + "_" * 112, 8)]
    if data.get("comment"):
        content.extend([Spacer(1, 6), p(data["comment"], 9)])
    content.extend([Spacer(1, 8), columns])

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("TradeSans", 8)
        canvas.drawString(30, 14, f"УПД № {data['number']} от {day:%d.%m.%Y}")
        canvas.drawRightString(810, 14, f"Стр. {doc.page}")
        canvas.restoreState()

    doc.build(content, onFirstPage=footer, onLaterPages=footer)
    return stream.getvalue()
