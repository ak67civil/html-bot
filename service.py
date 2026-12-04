"""Conversion pipeline: one HTML test file in, one or two branded PDFs out."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List

from paper import TestPaper, parse_test_html
from pdfbuilder import (KIND_COMPLETE, KIND_FILE_SUFFIX, KIND_LABELS, KIND_QUESTIONS, KIND_SOLUTIONS, build_pdf,
                        safe_filename)
from render import HtmlConverter, ImageStore

MODE_ALL = "all"
MODE_SEPARATE = "separate"
MODE_KINDS = {MODE_ALL: (KIND_COMPLETE,), MODE_SEPARATE: (KIND_QUESTIONS, KIND_SOLUTIONS)}


@dataclass
class OutputFile:
    path: str
    file_name: str
    caption: str


@dataclass
class ConversionResult:
    paper: TestPaper
    files: List[OutputFile]
    missing_images: int


def decode_html(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def fallback_title(file_name: str) -> str:
    stem = os.path.splitext(os.path.basename(file_name))[0]
    return stem.replace("_", " ").strip() or "Mock Test"


def convert_test(data: bytes, file_name: str, mode: str, brand: str, workdir: str, image_workers: int = 8) -> ConversionResult:
    """Blocking, CPU and network heavy: run it in a worker thread."""
    paper = parse_test_html(decode_html(data), fallback_title(file_name))
    store = ImageStore(os.path.join(workdir, "images"), workers=image_workers)
    os.makedirs(store.folder, exist_ok=True)
    fragments = [part for q in paper.questions for part in (q.text, q.solution, *q.options)]
    store.fetch_all(store.find_urls(fragments))
    converter = HtmlConverter(store)

    files: List[OutputFile] = []
    for kind in MODE_KINDS[mode]:
        file_name_out = safe_filename(paper.title, KIND_FILE_SUFFIX[kind])
        path = os.path.join(workdir, file_name_out)
        build_pdf(path, paper, converter, brand, kind)
        caption = (
            f"📘 <b>{_escape(paper.title)}</b>\n"
            f"{KIND_LABELS[kind]}\n"
            f"{len(paper.questions)} questions · {len(paper.sections)} section(s)\n"
            f"{_escape(brand)}"
        )
        files.append(OutputFile(path, file_name_out, caption))
    return ConversionResult(paper, files, len(store.failed))


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
