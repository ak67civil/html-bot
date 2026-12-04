"""Builds the branded PDFs: complete edition, question paper and answer key with solutions."""
from __future__ import annotations

import logging
import os
import re
from typing import List

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageBreak, PageTemplate, Paragraph,
                                Spacer, Table, TableStyle)
from reportlab.platypus.doctemplate import LayoutError

from paper import Question, TestPaper
from render import HtmlConverter, indent

log = logging.getLogger(__name__)

KIND_COMPLETE, KIND_QUESTIONS, KIND_SOLUTIONS = "complete", "questions", "solutions"
KIND_LABELS = {
    KIND_COMPLETE: "Complete Edition · Questions, Answers & Solutions",
    KIND_QUESTIONS: "Question Paper",
    KIND_SOLUTIONS: "Answer Key & Solutions",
}
KIND_FILE_SUFFIX = {KIND_COMPLETE: "", KIND_QUESTIONS: " - Question Paper", KIND_SOLUTIONS: " - Answer Key and Solutions"}

PRIMARY = colors.HexColor("#2f2d7a")
ACCENT = colors.HexColor("#e11d48")
SOFT = colors.HexColor("#eef0fb")
GREEN = colors.HexColor("#15803d")
GREEN_SOFT = colors.HexColor("#e7f6ec")
GREY = colors.HexColor("#6b7280")
LINE = colors.HexColor("#c9cdd8")

PAGE_W, PAGE_H = A4
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 16 * mm, 24 * mm, 20 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X

FONT, FONT_B, FONT_I, FONT_BI = "DejaVu", "DejaVu-Bold", "DejaVu-Italic", "DejaVu-BoldItalic"
_FONT_FILES = {
    FONT: "DejaVuSans.ttf", FONT_B: "DejaVuSans-Bold.ttf",
    FONT_I: "DejaVuSans-Oblique.ttf", FONT_BI: "DejaVuSans-BoldOblique.ttf",
}
_fonts_ready = False


def register_fonts() -> None:
    """Register DejaVu Sans, looking next to the code first and then in the system font folders."""
    global _fonts_ready
    if _fonts_ready:
        return
    here = os.path.dirname(os.path.abspath(__file__))
    folders = [here, os.path.join(here, "fonts"), "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu"]
    try:  # the matplotlib package ships the same DejaVu fonts, so no font files need to be uploaded
        import importlib.util
        spec = importlib.util.find_spec("matplotlib")
        if spec and spec.submodule_search_locations:
            folders.append(os.path.join(list(spec.submodule_search_locations)[0], "mpl-data", "fonts", "ttf"))
    except Exception:
        pass
    for name, filename in _FONT_FILES.items():
        for folder in folders:
            candidate = os.path.join(folder, filename)
            if os.path.exists(candidate):
                pdfmetrics.registerFont(TTFont(name, candidate))
                break
        else:
            raise RuntimeError(f"Font file {filename} was not found. Add matplotlib to requirements.txt or upload the font.")
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_B, italic=FONT_I, boldItalic=FONT_BI)
    _fonts_ready = True


def safe_filename(name: str, suffix: str = "", extension: str = ".pdf") -> str:
    base = name.replace("|", "-").replace("&", "and")
    base = re.sub(r'[\\/:*?"<>]+', " ", base)
    base = re.sub(r"\s+", " ", base).strip(" .-") or "Test"
    return base[:120].strip() + suffix + extension


def brand_markup(brand: str) -> str:
    return brand.replace("♥", f'<font color="{ACCENT.hexval().replace("0x", "#")}">♥</font>')


def draw_brand(c, x: float, y: float, brand: str, size: float, anchor: str = "left", base=PRIMARY, heart=ACCENT,
               alpha: float = 1.0) -> None:
    """Draw the brand text; the heart is always drawn in the accent colour."""
    parts = re.split("(♥)", brand)
    c.setFont(FONT_B, size)
    total = sum(stringWidth(p, FONT_B, size) for p in parts)
    cursor = x - total / 2 if anchor == "center" else x - total if anchor == "right" else x
    for part in parts:
        if not part:
            continue
        c.setFillColor(heart if part == "♥" else base, alpha=alpha)
        c.drawString(cursor, y, part)
        cursor += stringWidth(part, FONT_B, size)


def make_canvas(meta: dict):
    class BrandedCanvas(rl_canvas.Canvas):
        """Two-pass canvas: knows the page count, and stamps the watermark above all content."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_pages: List[dict] = []

        def showPage(self):
            self._saved_pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved_pages)
            for state in self._saved_pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int) -> None:
            page = self._pageNumber
            brand, title, kind = meta["brand"], meta["title"], meta["kind"]
            self.saveState()
            self.translate(PAGE_W / 2, PAGE_H / 2)
            self.rotate(35)
            for row in range(-9, 10):
                for col in range(-5, 6):
                    offset = (row % 2) * 120
                    draw_brand(self, col * 240 + offset, row * 105, brand, 19, anchor="center", alpha=0.085)
            self.restoreState()

            self.saveState()
            self.setStrokeColor(LINE)
            self.setLineWidth(0.5)
            if page > 1:
                self.line(MARGIN_X, PAGE_H - 17 * mm, PAGE_W - MARGIN_X, PAGE_H - 17 * mm)
                self.setFont(FONT, 7.5)
                self.setFillColor(GREY)
                shown = title if stringWidth(title, FONT, 7.5) < 330 else title[:60] + "…"
                self.drawString(MARGIN_X, PAGE_H - 14.5 * mm, shown)
                draw_brand(self, PAGE_W - MARGIN_X, PAGE_H - 14.5 * mm, brand, 9, anchor="right")
            self.line(MARGIN_X, 14 * mm, PAGE_W - MARGIN_X, 14 * mm)
            self.setFont(FONT, 7.5)
            self.setFillColor(GREY)
            self.drawString(MARGIN_X, 9.5 * mm, KIND_LABELS[kind])
            self.drawRightString(PAGE_W - MARGIN_X, 9.5 * mm, f"Page {page} of {total}")
            draw_brand(self, PAGE_W / 2, 9.5 * mm, brand, 8, anchor="center")
            self.restoreState()

    return BrandedCanvas


def build_styles() -> dict:
    register_fonts()
    body = ParagraphStyle("body", fontName=FONT, fontSize=9.5, leading=14, textColor=colors.HexColor("#111827"),
                          alignment=TA_LEFT, autoLeading="max")
    label_w = stringWidth("(D)", FONT_B, 9.5) + 8
    return {
        "body": body,
        "option": ParagraphStyle("option", parent=body, leftIndent=label_w + 6, bulletIndent=6, bulletFontName=FONT_B,
                                 bulletFontSize=9.5, bulletColor=PRIMARY, spaceAfter=3),
        "option_ok": ParagraphStyle("option_ok", parent=body, leftIndent=label_w + 6, bulletIndent=6, bulletFontName=FONT_B,
                                    bulletFontSize=9.5, bulletColor=GREEN, backColor=GREEN_SOFT, borderPadding=(3, 3, 3, 3),
                                    spaceBefore=2, spaceAfter=5),
        "qhead": ParagraphStyle("qhead", parent=body, fontName=FONT_B, textColor=PRIMARY, spaceBefore=12, spaceAfter=4, keepWithNext=1),
        "section": ParagraphStyle("section", parent=body, fontName=FONT_B, fontSize=11.5, leading=16, textColor=colors.white,
                                  backColor=PRIMARY, borderPadding=(6, 8, 6, 8), spaceBefore=10, spaceAfter=10, keepWithNext=1),
        "answer": ParagraphStyle("answer", parent=body, fontName=FONT_B, textColor=GREEN, spaceBefore=4, spaceAfter=2),
        "label": ParagraphStyle("label", parent=body, fontName=FONT_B, fontSize=8.5, textColor=PRIMARY, spaceBefore=4,
                                spaceAfter=2, keepWithNext=1),
        "note": ParagraphStyle("note", parent=body, fontName=FONT_I, fontSize=8.5, textColor=GREY),
        "title": ParagraphStyle("title", parent=body, fontName=FONT_B, fontSize=24, leading=30, textColor=PRIMARY, alignment=TA_CENTER),
        "subtitle": ParagraphStyle("subtitle", parent=body, fontSize=12, leading=18, textColor=GREY, alignment=TA_CENTER),
        "brand": ParagraphStyle("brand", parent=body, fontName=FONT_B, fontSize=30, leading=38, textColor=PRIMARY, alignment=TA_CENTER),
        "h2": ParagraphStyle("h2", parent=body, fontName=FONT_B, fontSize=12, leading=16, textColor=PRIMARY, spaceBefore=14, spaceAfter=6),
        "cell": ParagraphStyle("cell", parent=body, fontSize=9, leading=12),
        "cell_b": ParagraphStyle("cell_b", parent=body, fontName=FONT_B, fontSize=9, leading=12),
    }


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt(value: float) -> str:
    return f"{value:g}"


def _duration(minutes: int) -> str:
    if not minutes:
        return "—"
    hours, mins = divmod(minutes, 60)
    return " ".join(part for part in (f"{hours} h" if hours else "", f"{mins} min" if mins else "") if part)


class PaperPdf:
    def __init__(self, paper: TestPaper, converter: HtmlConverter, brand: str, kind: str, image_cap: float = 420.0):
        self.paper, self.converter, self.brand, self.kind = paper, converter, brand, kind
        self.styles = build_styles()
        self.image_cap = image_cap

    # ------------------------------------------------------------ helpers
    def _convert(self, fragment, style_name="body", bullet="", width=CONTENT_W):
        return self.converter.convert(fragment, width, self.styles[style_name], bullet=bullet, max_image_height=self.image_cap)

    def _letter(self, index: int) -> str:
        return chr(ord("A") + index)

    # -------------------------------------------------------------- cover
    def cover(self) -> list:
        st, paper = self.styles, self.paper
        story: list = [Spacer(1, 38 * mm), Paragraph(brand_markup(self.brand), st["brand"]), Spacer(1, 6 * mm)]
        story += [Paragraph(_escape(paper.title), st["title"]), Spacer(1, 4 * mm),
                  Paragraph(KIND_LABELS[self.kind], st["subtitle"]), Spacer(1, 14 * mm)]

        info = [["Total questions", str(len(paper.questions))], ["Total marks", _fmt(paper.total_marks)],
                ["Duration", _duration(paper.duration_minutes)], ["Sections", str(len(paper.sections))]]
        info_table = Table([[Paragraph(a, st["cell_b"]), Paragraph(b, st["cell"])] for a, b in info],
                           colWidths=[55 * mm, 55 * mm], hAlign="CENTER")
        info_table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (0, -1), SOFT),
                                        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        story += [info_table, Spacer(1, 8 * mm)]

        rows = [[Paragraph(h, st["cell_b"]) for h in ("Section", "Questions", "Marks", "Correct", "Incorrect")]]
        for section in paper.sections:
            rows.append([Paragraph(_escape(section.name), st["cell"]), Paragraph(str(section.question_count), st["cell"]),
                         Paragraph(_fmt(section.marks) if section.marks else "—", st["cell"]),
                         Paragraph(f"+{_fmt(section.positive)}", st["cell"]), Paragraph(f"−{_fmt(section.negative)}", st["cell"])])
        table = Table(rows, colWidths=[62 * mm, 24 * mm, 24 * mm, 24 * mm, 26 * mm], hAlign="CENTER", repeatRows=1)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                                   ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        story += [table, Spacer(1, 10 * mm)]
        note = {
            KIND_QUESTIONS: "Attempt every question carefully. Marks are awarded and deducted as shown against each section.",
            KIND_SOLUTIONS: "Use this document together with the question paper to check your attempt.",
            KIND_COMPLETE: "Every question is followed by its correct answer and the detailed solution.",
        }[self.kind]
        story += [Paragraph(note, st["note"]), PageBreak()]
        return story

    # ---------------------------------------------------------- questions
    def section_bar(self, index: int) -> list:
        section = self.paper.sections[index]
        count = sum(1 for q in self.paper.questions if q.section == index)
        return [Paragraph(f"{_escape(section.name)} &nbsp;·&nbsp; <font size=9>{count} questions</font>", self.styles["section"])]

    def question_head(self, q: Question) -> Paragraph:
        kind = "Numerical" if q.is_numerical else "MCQ"
        marks = f"+{_fmt(q.positive)} / −{_fmt(q.negative)}" if q.positive or q.negative else ""
        meta = f'<font size="7.5" color="#6b7280">&nbsp;&nbsp;{kind}{" · " + marks if marks else ""}</font>'
        return Paragraph(f"Q.{q.number}{meta}", self.styles["qhead"])

    def options(self, q: Question, mark_correct: bool) -> list:
        flow: list = []
        for index, option in enumerate(q.options):
            correct = mark_correct and q.answer == index
            flow += self._convert(option, "option_ok" if correct else "option", bullet=f"({self._letter(index)})",
                                  width=CONTENT_W - 30)
        return flow

    def answer_line(self, q: Question) -> list:
        if q.is_numerical:
            return [Paragraph("Answer: numerical value — the key is not included in the source file; see the solution.", self.styles["note"])]
        if q.answer is None:
            return [Paragraph("Correct answer: not provided in the source file.", self.styles["note"])]
        return [Paragraph(f"Correct Answer: ({self._letter(q.answer)})", self.styles["answer"])]

    def solution(self, q: Question) -> list:
        body = self._convert(q.solution, width=CONTENT_W - 12)
        flow: list = [Paragraph("SOLUTION", self.styles["label"])]
        flow += indent(body, 6) if body else [Paragraph("Solution is not available in the source file.", self.styles["note"])]
        return flow

    def question_block(self, q: Question) -> list:
        flow: list = [self.question_head(q)] + self._convert(q.text)
        flow.append(Spacer(1, 3))
        if self.kind == KIND_SOLUTIONS:
            if q.answer is not None:
                flow += self._convert(q.options[q.answer], "option_ok", bullet=f"({self._letter(q.answer)})", width=CONTENT_W - 30)
            else:
                flow += self.answer_line(q)
            flow += self.solution(q)
            return flow
        flow += self.options(q, mark_correct=self.kind == KIND_COMPLETE)
        if self.kind == KIND_QUESTIONS:
            if q.is_numerical:
                flow.append(Paragraph("<i>Numerical answer type — write the value in the space provided.</i>   Answer: ____________", self.styles["note"]))
            return flow
        flow += self.answer_line(q)
        flow += self.solution(q)
        return flow

    def questions_story(self) -> list:
        story: list = []
        current = -1
        for q in self.paper.questions:
            if q.section != current:
                current = q.section
                story += self.section_bar(current)
            story += self.question_block(q)
        return story

    # ---------------------------------------------------------- answer key
    def answer_key(self) -> list:
        st = self.styles
        story: list = [Paragraph("Answer Key", st["h2"])]
        for index, section in enumerate(self.paper.sections):
            items = [q for q in self.paper.questions if q.section == index]
            if not items:
                continue
            story.append(Paragraph(_escape(section.name), st["label"]))
            per_row = 6
            data = []
            for start in range(0, len(items), per_row):
                chunk = items[start:start + per_row]
                row = []
                for q in chunk:
                    answer = "NAT" if q.is_numerical else (self._letter(q.answer) if q.answer is not None else "—")
                    row += [Paragraph(f"<b>{q.number}</b>", st["cell"]), Paragraph(f"<b>{answer}</b>", st["cell"])]
                row += [""] * (per_row * 2 - len(row))
                data.append(row)
            table = Table(data, colWidths=[CONTENT_W / (per_row * 2)] * (per_row * 2), hAlign="LEFT")
            style = [("GRID", (0, 0), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 3),
                     ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("ALIGN", (0, 0), (-1, -1), "CENTER")]
            for col in range(0, per_row * 2, 2):
                style.append(("BACKGROUND", (col, 0), (col, -1), SOFT))
                style.append(("TEXTCOLOR", (col + 1, 0), (col + 1, -1), GREEN))
            table.setStyle(TableStyle(style))
            story += [table, Spacer(1, 6)]
        story.append(Paragraph("NAT = numerical answer type; the value is given in the solution.", st["note"]))
        return story

    # ----------------------------------------------------------------- build
    def build(self, path: str) -> None:
        register_fonts()
        meta = {"brand": self.brand, "title": self.paper.title, "kind": self.kind}
        doc = BaseDocTemplate(path, pagesize=A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X, topMargin=MARGIN_TOP,
                              bottomMargin=MARGIN_BOTTOM, title=f"{self.paper.title} — {KIND_LABELS[self.kind]}",
                              author=self.brand.replace("♥", "").strip(), subject=KIND_LABELS[self.kind], creator=self.brand)
        frame = Frame(MARGIN_X, MARGIN_BOTTOM, CONTENT_W, PAGE_H - MARGIN_TOP - MARGIN_BOTTOM, id="main", leftPadding=0,
                      rightPadding=0, topPadding=0, bottomPadding=0)
        doc.addPageTemplates([PageTemplate(id="page", frames=[frame])])
        story = self.cover()
        if self.kind == KIND_SOLUTIONS:
            story += self.answer_key() + [PageBreak()]
        elif self.kind == KIND_COMPLETE:
            story += self.answer_key() + [PageBreak()]
        story += self.questions_story()
        doc.build(story, canvasmaker=make_canvas(meta))


def build_pdf(path: str, paper: TestPaper, converter: HtmlConverter, brand: str, kind: str) -> None:
    """Build one PDF. A page-filling image can break the layout, so retry once with smaller images."""
    for cap in (420.0, 230.0):
        try:
            PaperPdf(paper, converter, brand, kind, image_cap=cap).build(path)
            return
        except LayoutError:
            log.warning("Layout error with image cap %s; retrying smaller", cap)
    PaperPdf(paper, converter, brand, kind, image_cap=120.0).build(path)
