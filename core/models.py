"""Domain models for SQLCheck Web."""
from __future__ import annotations

import string
from dataclasses import asdict, dataclass, field
from typing import Any


def set_labels_for_count(set_count: int) -> list[str]:
    count = max(1, min(26, int(set_count or 1)))
    return list(string.ascii_uppercase[:count])


@dataclass
class ClassRoom:
    id: int | None
    name: str
    section: str = ""
    term: str = ""
    instructor: str = ""
    description: str = ""
    created_at: str = ""
    exam_count: int = 0
    submission_count: int = 0
    avg_percentage: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Exam:
    id: int | None
    class_id: int
    title: str
    set_count: int = 1
    problem_files: list[str] = field(default_factory=list)
    set_problem_files: dict[str, list[str]] = field(default_factory=dict)
    raw_extracted_text: str = ""
    schema_description: str = ""
    schema_sql: str = ""
    seed_sql: str = ""
    total_points: float = 0.0
    answer_key_generated: bool = False
    created_at: str = ""
    question_count: int = 0
    submission_count: int = 0

    @property
    def available_sets(self) -> list[str]:
        return set_labels_for_count(self.set_count)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["available_sets"] = self.available_sets
        return d


@dataclass
class Question:
    id: int | None
    exam_id: int
    question_number: str
    prompt_text: str
    points: float = 5.0
    question_type: str = "SELECT"
    answer_sql: str = ""
    alt_answers: list[str] = field(default_factory=list)
    rubric: dict[str, Any] = field(default_factory=dict)
    explanation: str = ""
    sort_order: int = 0
    set_label: str = "A"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BookletPage:
    id: int | None
    submission_id: int | None
    page_number: int
    image_path: str
    ocr_text: str = ""
    rotation: int = 0
    thumb_data: str = ""  # data:image/jpeg;base64,... for serverless-safe preview

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StudentAnswer:
    id: int | None
    submission_id: int | None
    question_id: int
    question_number: str = ""
    max_points: float = 0.0
    extracted_sql: str = ""
    source_pages: str = ""
    score: float = 0.0
    status: str = "pending"
    syntax_valid: bool = True
    execution_match: bool | None = None
    feedback: str = ""
    manual_override: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Submission:
    id: int | None
    exam_id: int
    student_name: str
    student_id: str = ""
    exam_set: str = "A"
    set_auto_detected: bool = False
    set_detection_note: str = ""
    total_score: float = 0.0
    max_score: float = 0.0
    percentage: float = 0.0
    passed: bool = False
    page_count: int = 0
    grading_engine: str = "hybrid"
    notes: str = ""
    scanned_at: str = ""
    pages: list[BookletPage] = field(default_factory=list)
    answers: list[StudentAnswer] = field(default_factory=list)

    def to_dict(self, include_page_thumbs: bool = True) -> dict[str, Any]:
        d = asdict(self)
        if not include_page_thumbs:
            for p in d.get("pages", []):
                p["thumb_data"] = ""
        return d


@dataclass
class QuestionAnalytics:
    question_id: int
    question_number: str
    prompt_text: str
    max_points: float
    avg_score: float
    avg_percentage: float
    full_credit_count: int
    partial_credit_count: int
    zero_credit_count: int
    common_issue: str = ""
    set_label: str = "A"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExamSummary:
    class_name: str
    class_section: str
    exam_id: int
    exam_title: str
    set_count: int
    active_set_filter: str
    max_points: float
    passing_threshold: float
    total_students: int
    average_score: float
    average_percentage: float
    highest_score: float
    lowest_score: float
    median_score: float
    pass_count: int
    fail_count: int
    pass_rate: float
    total_pages_scanned: int
    set_counts: dict[str, int] = field(default_factory=dict)
    score_brackets: dict[str, int] = field(default_factory=dict)
    submissions: list[Submission] = field(default_factory=list)
    question_analytics: list[QuestionAnalytics] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for sub in d.get("submissions", []):
            for p in sub.get("pages", []):
                p["thumb_data"] = ""
        return d
