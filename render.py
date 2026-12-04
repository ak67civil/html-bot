"""Turns the HTML fragments of a test (questions, options, solutions) into PDF flowables."""
from __future__ import annotations

import html as html_lib
import io
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

import requests
from lxml import html as lxml_html
from PIL import Image as PILImage
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Flowable, Indenter, Paragraph, Spacer, Table, TableStyle
from reportlab.platypus import Image as RLImage

log = logging.getLogger(__name__)

IMG_SRC_RE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']?([^"'\s>]+)""", re.I)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "center", "section"}
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
MAX_IMAGE_PIXELS = 1600


@dataclass
class StoredImage:
    path: str
    width_px: int
    height_px: int


class ImageStore:
    """Downloads every image of a test once, in parallel, and keeps a re-encoded copy on disk."""

    def __init__(self, folder: str, workers: int = 8, timeout: int = 20):
        self.folder = folder
        self.workers = max(1, workers)
        self.timeout = timeout
        self.images: Dict[str, Optional[StoredImage]] = {}
        self.failed: List[str] = []

    @staticmethod
    def find_urls(fragments: Iterable[str]) -> List[str]:
        seen: Dict[str, None] = {}
        for fragment in fragments:
            for url in IMG_SRC_RE.findall(fragment or ""):
                url = html_lib.unescape(url).strip()
                if url.lower().startswith(("http://", "https://")):
                    seen.setdefault(url, None)
        return list(seen)

    def fetch_all(self, urls: Iterable[str]) -> None:
        urls = [u for u in urls if u not in self.images]
        if not urls:
            return
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for url, stored in zip(urls, pool.map(self._fetch_one, enumerate(urls))):
                self.images[url] = stored
                if stored is None:
                    self.failed.append(url)

    def _download(self, url: str) -> bytes:
        last_error: Optional[Exception] = None
        for _ in range(3):
            try:
                response = requests.get(url, timeout=self.timeout, headers={"User-Agent": USER_AGENT})
                response.raise_for_status()
                return response.content
            except Exception as exc:  # network errors are retried, then reported
                last_error = exc
        raise last_error  # type: ignore[misc]

    def _fetch_one(self, item) -> Optional[StoredImage]:
        index, url = item
        try:
            return self._store(index, self._download(url))
        except Exception as exc:
            log.warning("Image skipped (%s): %s", exc.__class__.__name__, url)
            return None

    def _store(self, index: int, data: bytes) -> StoredImage:
        with PILImage.open(io.BytesIO(data)) as source:
            source.load()
            image = source
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                image = image.convert("RGBA")
                canvas = PILImage.new("RGB", image.size, (255, 255, 255))
                canvas.paste(image, mask=image.split()[-1])
                image = canvas
            else:
                image = image.convert("RGB")
            if max(image.size) > MAX_IMAGE_PIXELS:
                image.thumbnail((MAX_IMAGE_PIXELS, MAX_IMAGE_PIXELS))
            crisp = image.size[0] < 500
            extension = "png" if crisp else "jpg"
            path = os.path.join(self.folder, f"img_{index}.{extension}")
            if crisp:
                image.save(path, "PNG", optimize=True)
            else:
                image.save(path, "JPEG", quality=88, optimize=True)
            return StoredImage(path, image.size[0], image.size[1])


def _px(value) -> Optional[float]:
    match = re.match(r"\s*([\d.]+)", str(value or ""))
    return float(match.group(1)) if match else None


def _clean(text: str) -> str:
    text = CONTROL_RE.sub("", text.replace("\xa0", " ").replace("​", ""))
    return re.sub(r"\s+", " ", text)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class HtmlConverter:
    """Converts an HTML fragment into reportlab flowables."""

    def __init__(self, images: ImageStore):
        self.images = images

    def convert(
        self,
        fragment: str,
        width: float,
        style: ParagraphStyle,
        bullet: str = "",
        max_image_height: float = 420.0,
    ) -> List[Flowable]:
        flowables: List[Flowable] = []
        buffer: List[str] = []
        pending_bullet = [bullet]

        def flush(force_bullet: bool = False) -> None:
            markup = "".join(buffer).strip()
            buffer.clear()
            markup = re.sub(r"^(<br/>|\s)+|(<br/>|\s)+$", "", markup)
            if not markup and not (force_bullet and pending_bullet[0]):
                return
            label = pending_bullet[0] or None
            pending_bullet[0] = ""
            try:
                flowables.append(Paragraph(markup or "&nbsp;", style, bulletText=label))
            except Exception:
                plain = re.sub(r"<[^>]+>", "", markup)
                flowables.append(Paragraph(_escape(html_lib.unescape(plain)) or "&nbsp;", style, bulletText=label))

        def image_markup(node) -> str:
            url = html_lib.unescape((node.get("src") or "").strip())
            stored = self.images.images.get(url)
            if not stored:
                return ""
            natural_w, natural_h = stored.width_px * 0.75, stored.height_px * 0.75
            attr_w, attr_h = _px(node.get("width")), _px(node.get("height"))
            if attr_w and attr_h:
                target_w, target_h = attr_w * 0.75, attr_h * 0.75
                if max(target_w, target_h) < 14:     # tracking pixels and spacers
                    return ""
            elif attr_w:
                target_w, target_h = attr_w * 0.75, attr_w * 0.75 * natural_h / natural_w
            else:
                target_w, target_h = natural_w, natural_h
            scale = min(1.0, width / target_w, max_image_height / target_h)
            target_w, target_h = max(target_w * scale, 4), max(target_h * scale, 4)
            return f'<img src="{_escape(stored.path)}" width="{target_w:.1f}" height="{target_h:.1f}" valign="middle"/>'

        def style_wrappers(node):
            css = (node.get("style") or "").lower()
            opens, closes = "", ""
            if re.search(r"font-weight\s*:\s*(bold|[6-9]00)", css):
                opens, closes = opens + "<b>", "</b>" + closes
            if re.search(r"font-style\s*:\s*italic", css):
                opens, closes = opens + "<i>", "</i>" + closes
            if re.search(r"text-decoration\s*:\s*underline", css):
                opens, closes = opens + "<u>", "</u>" + closes
            return opens, closes

        def walk(node) -> None:
            tag = node.tag if isinstance(node.tag, str) else ""
            tag = tag.lower()
            if tag in ("script", "style", "head"):
                return
            if tag == "table":
                flush()
                table = self._table(node, width, style, walk_text=_clean)
                if table is not None:
                    flowables.append(table)
                    flowables.append(Spacer(1, 4))
                return
            if tag == "img":
                buffer.append(image_markup(node))
                return
            if tag == "br":
                buffer.append("<br/>")
                return
            is_block = tag in BLOCK_TAGS
            if is_block:
                flush()
                if tag == "li":
                    buffer.append("• ")
            opens, closes = style_wrappers(node)
            mapping = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "sub": "sub", "sup": "super"}
            if tag in mapping:
                opens, closes = f"<{mapping[tag]}>" + opens, closes + f"</{mapping[tag]}>"
            buffer.append(opens)
            if node.text:
                buffer.append(_escape(_clean(node.text)))
            for child in node:
                walk(child)
                if child.tail:
                    buffer.append(_escape(_clean(child.tail)))
            buffer.append(closes)
            if is_block:
                flush()

        fragment = (fragment or "").strip()
        if fragment:
            try:
                root = lxml_html.fragment_fromstring(fragment, create_parent="div")
                if root.text:
                    buffer.append(_escape(_clean(root.text)))
                for child in root:
                    walk(child)
                    if child.tail:
                        buffer.append(_escape(_clean(child.tail)))
            except Exception:
                log.warning("Fragment could not be parsed; falling back to plain text")
                buffer.append(_escape(_clean(html_lib.unescape(re.sub(r"<[^>]+>", " ", fragment)))))
        flush(force_bullet=True)
        return flowables

    def _table(self, node, width: float, style: ParagraphStyle, walk_text) -> Optional[Flowable]:
        small = ParagraphStyle("cell", parent=style, fontSize=max(style.fontSize - 1, 7), leading=max(style.leading - 1.5, 9))
        rows = []
        for row in node.iter("tr"):
            cells = [c for c in row if isinstance(c.tag, str) and c.tag.lower() in ("td", "th")]
            if not cells:
                continue
            rendered = []
            for cell in cells:
                inner = self.convert(lxml_html.tostring(cell, encoding="unicode"), width / max(len(cells), 1) - 8, small,
                                     max_image_height=120)
                rendered.append(inner or "")
            rows.append(rendered)
        if not rows:
            return None
        columns = max(len(r) for r in rows)
        rows = [r + [""] * (columns - len(r)) for r in rows]
        table = Table(rows, colWidths=[width / columns] * columns, hAlign="LEFT", repeatRows=0)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, "#b8bcc8"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return table


def indent(flowables: List[Flowable], points: float) -> List[Flowable]:
    """Wrap flowables in a left indent."""
    if not flowables:
        return []
    return [Indenter(left=points), *flowables, Indenter(left=-points)]
