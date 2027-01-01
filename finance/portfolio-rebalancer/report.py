"""One-page PDF of a rebalance plan."""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line as Rule, Rect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from rebalance import Plan, money, quantity_text

INK = colors.HexColor("#1b2430")
MUTED = colors.HexColor("#667085")
RULE = colors.HexColor("#d9dee6")
BEFORE = colors.HexColor("#b4bdca")
AFTER = colors.HexColor("#2463a8")
BUY = colors.HexColor("#16794c")
SELL = colors.HexColor("#b42335")
FONT = "IPAexGothic"


def register_font() -> None:
    # japanize-matplotlib is used only for the IPAex font it ships, so the
    # Japanese text is embedded and looks the same on every device.
    spec = importlib.util.find_spec("japanize_matplotlib")
    if spec is None or spec.origin is None:
        raise OSError("日本語フォントがありません: pip install -r requirements.txt")
    pdfmetrics.registerFont(TTFont(FONT, Path(spec.origin).parent / "fonts" / "ipaexg.ttf"))


def style(size: float, color=INK, **kw) -> ParagraphStyle:
    return ParagraphStyle("s", fontName=FONT, fontSize=size, leading=size * 1.5, textColor=color, **kw)


def weight_bar(line, scale: float, width: float = 58 * mm) -> Drawing:
    """Grey = before, blue = after, vertical tick = target."""
    d = Drawing(width, 16)
    d.add(Rect(0, 9, width * float(line.weight_before) / scale, 5, fillColor=BEFORE, strokeColor=None))
    d.add(Rect(0, 2, width * float(line.weight_after) / scale, 5, fillColor=AFTER, strokeColor=None))
    x = width * float(line.holding.target) / scale
    d.add(Rule(x, 0, x, 16, strokeColor=INK, strokeWidth=1.2))
    return d


def grid(rows, widths, right_from: int, extra=()) -> Table:
    return Table(rows, colWidths=widths, repeatRows=1, style=TableStyle([
        ("FONT", (0, 0), (-1, -1), FONT, 9.5),
        ("FONT", (0, 0), (-1, 0), FONT, 8),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (right_from, 0), (-1, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (0, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        *extra,
    ]))


def write_pdf(plan: Plan, path: str, currency: str = "$", today: date | None = None) -> None:
    register_font()
    day = today or date.today()
    pct = lambda w: f"{w * 100:.1f}%"
    label = lambda h: Paragraph(
        escape(h.ticker) + (f'<br/><font size="7" color="#667085">{escape(h.name)}</font>' if h.name else ""),
        style(9.5),
    )
    heading = lambda text: Paragraph(text, style(12, spaceBefore=14, spaceAfter=5))

    story = [
        Paragraph("リバランス計画", style(20)),
        Paragraph(
            f"{day:%Y-%m-%d}　総資産 {escape(money(plan.total, currency))}　"
            f"最大のズレ {pct(plan.max_drift_before)} → {pct(plan.max_drift_after)}",
            style(9.5, MUTED),
        ),
        heading("売買する内容"),
    ]

    trades = sorted(plan.trades, key=lambda l: l.quantity > 0)  # sells fund the buys
    if trades:
        rows = [["売買", "銘柄", "数量", "価格", "金額"]]
        tint = []
        for i, l in enumerate(trades, start=1):
            buy = l.quantity > 0
            rows.append([
                "買い" if buy else "売り", label(l.holding), quantity_text(l.quantity),
                f"{currency}{l.holding.price:,f}", money(abs(l.amount), currency),
            ])
            tint.append(("TEXTCOLOR", (0, i), (0, i), BUY if buy else SELL))
        story.append(grid(rows, [18 * mm, 57.7 * mm, 28 * mm, 32 * mm, 34 * mm], 2, tint))
    else:
        story.append(Paragraph("売買は不要です。", style(9.5)))
    story += [
        Spacer(1, 6),
        Paragraph(
            escape(f"売却計 {money(plan.sold, currency)}　購入計 {money(plan.bought, currency)}　"
                   f"売買後の現金 {money(plan.cash_after, currency)}"),
            style(9.5),
        ),
        heading("比率の変化"),
        Paragraph("灰色 = 現在　青 = 売買後　縦線 = 目標", style(8, MUTED, spaceAfter=3)),
    ]

    scale = float(max(max(l.weight_before, l.weight_after, l.holding.target) for l in plan.lines))
    rows = [["銘柄", "", "現在", "売買後", "目標", "ズレ"]]
    for l in plan.lines:
        rows.append([
            label(l.holding), weight_bar(l, scale), pct(l.weight_before), pct(l.weight_after),
            pct(l.holding.target), f"{l.drift_before * 100:+z.1f} → {l.drift_after * 100:+z.1f}",
        ])
    story += [
        grid(rows, [38.7 * mm, 63 * mm, 15 * mm, 15 * mm, 14 * mm, 24 * mm], 2),
        heading("注意"),
        Paragraph(
            "入力した価格での計算です。手数料・税金・為替・約定価格のずれは含みません。"
            "数量は売買単位に丸めるため、目標とぴったり同じにはなりません。投資助言ではありません。",
            style(8.5, MUTED),
        ),
    ]
    SimpleDocTemplate(
        path, pagesize=A4, title="リバランス計画",
        leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
    ).build(story)
