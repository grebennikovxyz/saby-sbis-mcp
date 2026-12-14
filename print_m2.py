"""Paper M-2, a detachable receipt and the power of attorney with its reverse."""
from datetime import date
from io import BytesIO

from num2words import num2words
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import HRFlowable, KeepTogether, PageBreak, SimpleDocTemplate, Spacer

from client import SabyError
from print_trade import font, grid, p, party, quantity_or_price

BORDER = [("GRID", (0, 0), (-1, -1), .55, colors.black),
          ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
WIDTH = 527


def _date(value):
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        raise SabyError("Проверьте даты выдачи паспорта и доверенности и срок её действия.") from None


def _goods(items):
    if not 1 <= len(items) <= 500:
        raise SabyError("Укажите от 1 до 500 позиций из документа поставщика.")
    rows = [[p(t, 9, 1, True) for t in ("№ п/п", "Материальные ценности", "Ед. изм.", "Количество прописью")],
            [p(i, 8, 1) for i in range(1, 5)]]
    for i, item in enumerate(items, 1):
        qty = quantity_or_price(item["quantity"])
        if qty <= 0:
            raise SabyError("Количество должно быть больше нуля.")
        value = int(qty) if qty == qty.to_integral_value() else qty.normalize()
        words = num2words(value, lang="ru").capitalize()
        rows.append([p(i, 9, 1), p(item["name"], 9.5), p(item["unit"], 9, 1), p(words, 9.5)])
    return grid(rows, [36, 224, 55, 212], BORDER, repeatRows=2,
                minRowHeights=[24, 15] + [26] * len(items), splitInRow=1)


def _stub(number, day, until, rep, supplier, basis):
    headings = ("Номер доверенности", "Дата выдачи", "Срок действия по",
                "Должность и фамилия лица, которому выдана доверенность", "Расписка в получении доверенности",
                "Поставщик", "Номер и дата документа, по которому получают ценности",
                "Номер и дата документа, подтверждающего выполнение поручения")
    fields = (number, day, until, rep["position"] + "\n" + rep["name"], "", supplier, basis, "")
    return grid([[p(h, 7.6, 1) for h in headings], [p(v, 8, 1) for v in fields]],
                [59, 50, 50, 81, 61, 72, 75, 79], BORDER, minRowHeights=[60, 52])


def _field(label, value):
    return grid([[p(label, 9), p(value, 10)]], [125, WIDTH - 125], [
        ("LINEBELOW", (1, 0), (1, 0), .45, colors.black),
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ], minRowHeights=[27])


def _signatures(data):
    rows = []
    for role, key in (("Руководитель", "director"), ("Главный бухгалтер", "accountant")):
        rows.extend([[p(role, 10, bold=True), "", p(data.get(key, ""), 10, 1)],
                     ["", p("подпись", 8, 1), p("расшифровка подписи", 8, 1)]])
    return KeepTogether([
        Spacer(1, 36),
        p("Подпись лица, получившего доверенность  _____________________________  удостоверяем.", 10),
        Spacer(1, 15), grid(rows, [133, 157, 237], [
            ("LINEBELOW", (1, i), (2, i), .5, colors.black) for i in (0, 2)] +
            [("VALIGN", (0, 0), (-1, -1), "BOTTOM")], minRowHeights=[34, 15, 34, 15]),
        Spacer(1, 24), p("М. П.", 10),
    ])


def render(data):
    font()
    rep = data["representative"]
    number = data["number"]
    day, until = _date(data["date"]), _date(data["valid_until"])
    if rep.get("fill_passport_by_hand") is True:
        passport, issued_by, passport_date = "Серия __________      № ______________", "", ""
    else:
        passport = f"Серия   {rep['passport_series']}      № {rep['passport_number']}"
        issued_by, passport_date = rep["issued_by"], _date(rep["issued_on"])
    if data["valid_until"] < data["date"] or rep.get("issued_on", "") > data["date"]:
        raise SabyError("Срок не может закончиться до выдачи доверенности. Проверьте также дату выдачи паспорта.")
    org = data["organization"]
    supplier = data["supplier"]
    source = supplier["name"]
    if supplier.get("inn"):
        source += ", ИНН " + supplier["inn"]
    if supplier.get("kpp"):
        source += ", КПП " + supplier["kpp"]
    bank = data["bank"]
    goods = _goods(data["items"])
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=28, rightMargin=28, topMargin=24,
                            bottomMargin=30, title="Доверенность М-2", author=org["name"])
    code = grid([[p("Форма по ОКУД", 8), p("0315001", 9, 1)],
                 [p("по ОКПО", 8, 2), p(data["okpo"], 9, 1)]], [75, 72],
                [("GRID", (1, 0), (1, -1), .5, colors.black)])
    stub = _stub(number, day, until, rep, supplier["name"], data["basis"])
    # Leave the back of the receipt blank when printing on both sides, long edge.
    back_margin = stub.wrap(WIDTH, A4[1])[1] + 68
    story = [
        p("Корешок доверенности", 9, bold=True), Spacer(1, 6),
        stub,
        Spacer(1, 14), p("Линия отреза", 8, 1), Spacer(1, 3),
        HRFlowable(width="100%", thickness=.6, dash=(4, 3), color=colors.black),
        Spacer(1, 12), p("Типовая межотраслевая форма № М-2", 8, 2, True),
        p("Утверждена постановлением Госкомстата России от 30.10.1997 № 71а", 8, 2),
        Spacer(1, 12), grid([[p("Организация    " + org["name"], 10, bold=True), code]],
                           [372, 155], [("VALIGN", (0, 0), (-1, -1), "MIDDLE")]),
        Spacer(1, 17), p("ДОВЕРЕННОСТЬ № " + number, 15, 1, True), Spacer(1, 8),
        p(f"Дата выдачи   {day} г.                         Действительна по   {until} г.", 11, 1),
        Spacer(1, 15), _field("Потребитель", party(data.get("consumer", org))),
        _field("Плательщик", party(data.get("payer", org))),
        _field("Счёт плательщика", f"№ {bank['account']}, {bank['name']}"),
        Spacer(1, 13), _field("Доверенность выдана", rep["position"] + ", " + rep["name"]),
        _field("Паспорт", passport),
        _field("Кем выдан", issued_by), _field("Дата выдачи паспорта", passport_date),
        Spacer(1, 13), _field("На получение от", source),
        _field("Основание получения", data["basis"]),
        PageBreak(), Spacer(1, back_margin), p("Оборотная сторона формы № М-2", 8, 2), Spacer(1, 18),
        p("Перечень материальных ценностей, подлежащих получению", 12, 1, True),
        Spacer(1, 14), goods, _signatures(data),
    ]

    def footer(canvas, current):
        if current.page == 2 and any(isinstance(obj, PageBreak) for obj in story):
            raise SabyError("Реквизиты не уместились на лицевой стороне. Сократите текст без потери смысла.")
        canvas.setFont("TradeSans", 8)
        canvas.drawString(34, 18, f"Доверенность № {number} от {day}")
        canvas.drawRightString(A4[0] - 34, 18, f"Стр. {current.page}")

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
