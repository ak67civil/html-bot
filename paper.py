"""Reads an offline mock-test HTML file and turns its embedded data into a TestPaper."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional


class UnsupportedFile(ValueError):
    """The HTML file does not contain a recognisable test."""


@dataclass
class Section:
    name: str
    question_count: int = 0
    marks: float = 0.0
    positive: float = 0.0
    negative: float = 0.0
    instructions: str = ""


@dataclass
class Question:
    number: int
    section: int
    text: str
    options: List[str] = field(default_factory=list)
    answer: Optional[int] = None          # zero-based index into options
    solution: str = ""
    positive: float = 0.0
    negative: float = 0.0

    @property
    def is_numerical(self) -> bool:
        return not self.options


@dataclass
class TestPaper:
    title: str
    sections: List[Section]
    questions: List[Question]
    duration_minutes: int = 0

    @property
    def total_marks(self) -> float:
        declared = sum(section.marks for section in self.sections)
        return declared or sum(q.positive for q in self.questions)


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _extract_json(source: str, name: str):
    """Decode the JSON literal assigned to `name` (const/let/var name = [...])."""
    match = re.search(r"(?:const|let|var)\s+" + re.escape(name) + r"\s*=\s*", source)
    if not match:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(source, match.end())
        return value
    except json.JSONDecodeError:
        return None


def _has_content(value) -> bool:
    text = str(value or "")
    return bool(re.sub(r"<[^>]+>", "", text).strip()) or "<img" in text.lower()


def clean_title(raw: str) -> str:
    title = html.unescape(raw or "").strip()
    return re.sub(r"\s+", " ", title)


def parse_test_html(source: str, fallback_title: str = "Mock Test") -> TestPaper:
    raw_questions = _extract_json(source, "questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise UnsupportedFile("No questions were found in this file. It does not look like a supported test file.")

    raw_sections = _extract_json(source, "sections")
    sections: List[Section] = []
    if isinstance(raw_sections, list):
        for item in raw_sections:
            if isinstance(item, dict):
                sections.append(Section(
                    name=clean_title(str(item.get("name") or f"Section {len(sections) + 1}")),
                    question_count=int(_number(item.get("question_count"))),
                    marks=_number(item.get("marks")),
                    positive=_number(item.get("positive")),
                    negative=_number(item.get("negative")),
                    instructions=str(item.get("instructions") or ""),
                ))
    if not sections:
        sections = [Section(name="Questions")]

    questions: List[Question] = []
    for position, item in enumerate(raw_questions, start=1):
        if not isinstance(item, dict):
            continue
        option_keys = sorted(
            (key for key in item if re.fullmatch(r"option_\d+", key)),
            key=lambda key: int(key.split("_")[1]),
        )
        options = [str(item[key]) for key in option_keys if _has_content(item[key])]
        answer: Optional[int] = None
        raw_answer = str(item.get("answer") or "").strip()
        if raw_answer.isdigit() and options and 1 <= int(raw_answer) <= len(options):
            answer = int(raw_answer) - 1
        section_index = int(_number(item.get("section_idx"), 0))
        if not 0 <= section_index < len(sections):
            section_index = 0
        questions.append(Question(
            number=position,
            section=section_index,
            text=str(item.get("question") or ""),
            options=options,
            answer=answer,
            solution=str(item.get("solution_text") or ""),
            positive=_number(item.get("positive_marks")),
            negative=_number(item.get("negative_marks")),
        ))
    if not questions:
        raise UnsupportedFile("No readable questions were found in this file.")

    for index, section in enumerate(sections):
        count = sum(1 for q in questions if q.section == index)
        section.question_count = count or section.question_count
        if not section.positive:
            first = next((q for q in questions if q.section == index), None)
            if first:
                section.positive, section.negative = first.positive, first.negative

    title_match = re.search(r"<title[^>]*>(.*?)</title>", source, re.I | re.S)
    title = clean_title(title_match.group(1)) if title_match else ""
    duration = re.search(r"timeLeft\s*=\s*(\d+)", source)
    return TestPaper(
        title=title or clean_title(fallback_title) or "Mock Test",
        sections=sections,
        questions=questions,
        duration_minutes=int(duration.group(1)) // 60 if duration else 0,
    )
