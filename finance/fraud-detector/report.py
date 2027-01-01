"""PDF ranking of companies by accounting red flags."""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from detector import HIGH, LABELS, MEDIUM, Result

INK = colors.HexColor("#1b2430")
MUTED = colors.HexColor("#667085")
RULE = colors.HexColor("#d9dee6")
TRACK = colors.HexColor("#edf0f4")
LEVEL = {
    "要精査": colors.HexColor("#b42335"), "注意": colors.HexColor("#b7791f"),
    "低": colors.HexColor("#667085"), "判定不可": colors.HexColor("#98a2b3"),
}
PROFIT, CASH = colors.HexColor("#b7791f"), colors.HexColor("#2463a8")
FONT = "IPAexGothic"
DETAILS = 5


def register_font() -> None:
    # japanize-matplotlib is used only for the IPAex font it ships, so the
    # Japanese text is embedded and looks the same on every device.
    spec = importlib.util.find_spec("japanize_matplotlib")
    if spec is None or spec.origin is None:
        raise OSError("日本語フォントがありません: pip install -r requirements.txt")
    pdfmetrics.registerFont(TTFont(FONT, Path(spec.origin).parent / "fonts" / "ipaexg.ttf"))


def style(size: float, color=INK, **kw) -> ParagraphStyle:
    return ParagraphStyle("s", fontName=FONT, fontSize=size, leading=size * 1.5, textColor=color, wordWrap="CJK", **kw)


def bar(score: float | None, color, width: float) -> Drawing:
    d = Drawing(width, 8)
    d.add(Rect(0, 1, width, 6, fillColor=TRACK, strokeColor=None))
    if score:
        d.add(Rect(0, 1, width * score / 100, 6, fillColor=color, strokeColor=None))
    return d


def mark(score: float | None) -> str:
    return "–" if score is None else f"{score:.0f}"


def profit_cash_chart(r: Result) -> Drawing | None:
    points = [
        (y.year, y.get("net_income") / 1e8, y.get("operating_cf") / 1e8)
        for y in r.company.years
        if y.get("net_income") is not None and y.get("operating_cf") is not None
    ]
    if len(points) < 2:
        return None
    w, h = 62 * mm, 36 * mm
    d = Drawing(w, h)
    p = LinePlot()
    p.x, p.y, p.width, p.height = 30, 16, w - 40, h - 36
    p.data = [[(y, a) for y, a, _ in points], [(y, b) for y, _, b in points]]
    for i, c in enumerate((PROFIT, CASH)):
        p.lines[i].strokeColor, p.lines[i].strokeWidth = c, 1.8
    amounts = [v for _, *pair in points for v in pair]
    low, high = min(0, *amounts), max(0, *amounts)
    for axis in (p.xValueAxis, p.yValueAxis):
        axis.labels.fontName, axis.labels.fontSize, axis.labels.fillColor = FONT, 6.5, MUTED
        axis.strokeColor = RULE
    p.xValueAxis.valueSteps = [y for y, *_ in points]
    p.xValueAxis.labelTextFormat = "%d"
    p.xValueAxis.labels.dy = -2
    p.xValueAxis.joinAxisMode = "bottom"
    p.yValueAxis.valueMin, p.yValueAxis.valueMax = low, (high if high > low else low + 1)
    p.yValueAxis.maximumTicks = 4
    p.yValueAxis.labelTextFormat = lambda v: f"{v:,.0f}" if high - low >= 5 else f"{v:,.1f}"
    p.yValueAxis.visibleGrid, p.yValueAxis.gridStrokeColor = True, RULE
    d.add(p)
    for x, text, c in ((30, "純利益", PROFIT), (62, "営業CF", CASH), (96, "(億円)", MUTED)):
        d.add(String(x, h - 9, text, fontName=FONT, fontSize=7, fillColor=c))
    return d


def detail(r: Result) -> KeepTogether:
    color = LEVEL[r.level]
    left = []
    for k, c in r.checks.items():
        left.append([
            Paragraph(LABELS[k], style(8.5)), bar(c.score, color, 20 * mm),
            Paragraph(mark(c.score), style(8.5)), Paragraph(escape(c.evidence), style(8, MUTED)),
        ])
    left.append([Paragraph("数字の偏り", style(8.5)), "", "", Paragraph(f"{escape(r.benford)} 参考・点数外", style(8, MUTED))])
    checks = Table(left, colWidths=[20 * mm, 22 * mm, 9 * mm, 58 * mm], style=TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]))
    return KeepTogether([
        Paragraph(
            f'{escape(r.company.name)} <font size="8" color="#667085">{escape(r.company.code)}</font>　'
            f'<font color="{color.hexval().replace("0x", "#")}">{mark(r.score)}点 {r.level}</font>',
            style(11, spaceBefore=8, spaceAfter=3),
        ),
        Table([[checks, profit_cash_chart(r) or ""]], colWidths=[110 * mm, 64 * mm], style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
        ])),
    ])


def write_pdf(results: list[Result], path: str, note: str = "", today: date | None = None) -> None:
    register_font()
    years = [y.year for r in results for y in r.company.years]
    count = lambda level: sum(r.level == level for r in results)
    story = [
        Paragraph("決算の不自然さランキング", style(19)),
        Paragraph(
            f"{today or date.today():%Y-%m-%d}　{len(results)}社　{min(years)}〜{max(years)}年　"
            f"要精査 {count('要精査')}社・注意 {count('注意')}社・判定不可 {count('判定不可')}社",
            style(9, MUTED),
        ),
        Paragraph(
            "点数は「決算書を詳しく読むべき順」です。不正を示すものではありません。",
            style(9.5, spaceBefore=4, spaceAfter=4),
        ),
    ]
    if note:
        story.append(Paragraph(escape(note), style(9.5, LEVEL["要精査"], spaceAfter=4)))

    rows = [["", "企業", "点数", "", "判定", *LABELS.values()]]
    tint = []
    for i, r in enumerate(results, start=1):
        rows.append([
            str(i), Paragraph(f'{escape(r.company.name)} <font size="7" color="#667085">{escape(r.company.code)}</font>', style(8.5)),
            mark(r.score), bar(r.score, LEVEL[r.level], 24 * mm), r.level,
            *(mark(c.score) for c in r.checks.values()),
        ])
        tint.append(("TEXTCOLOR", (4, i), (4, i), LEVEL[r.level]))
    story.append(Table(
        rows, repeatRows=1,
        colWidths=[8 * mm, 54 * mm, 11 * mm, 27 * mm, 17 * mm, 13 * mm, 16 * mm, 16 * mm, 12 * mm],
        style=TableStyle([
            ("FONT", (0, 0), (-1, -1), FONT, 8.5), ("FONT", (0, 0), (-1, 0), FONT, 7),
            ("TEXTCOLOR", (0, 0), (-1, -1), INK), ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
            ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (2, 0), (2, -1), "RIGHT"), ("ALIGN", (5, 0), (-1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (0, -1), 0), ("LEFTPADDING", (5, 0), (-1, -1), 1),
            ("RIGHTPADDING", (5, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5), *tint,
        ]),
    ))
    top = [r for r in results if r.score is not None and r.score >= MEDIUM][:DETAILS]
    if top:
        story.append(Paragraph("上位企業の内訳", style(13, spaceBefore=14)))
        story += [detail(r) for r in top]
    story += [
        Spacer(1, 8),
        Paragraph(
            f"点数 = (最も高い項目 + 加重平均) ÷ 2。{HIGH}点以上は要精査、{MEDIUM}点以上は注意。"
            "買収、会計基準の変更、急成長、長期請負でも点数は上がります。"
            "金融業は決算書の構造が違うため対象外です。",
            style(8, MUTED),
        ),
    ]
    SimpleDocTemplate(
        path, pagesize=A4, title="決算の不自然さランキング",
        leftMargin=18 * mm - 6, rightMargin=18 * mm - 6, topMargin=15 * mm, bottomMargin=15 * mm,
    ).build(story)
