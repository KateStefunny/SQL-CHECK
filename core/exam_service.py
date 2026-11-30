"""High-level exam orchestration service for SQLCheck Web (Vercel serverless + local ready)."""
from __future__ import annotations

import base64
import re
import shutil
import statistics
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from core.config import (
    BOOKLET_UPLOADS_DIR,
    PROBLEM_UPLOADS_DIR,
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_PDF_EXTS,
    ensure_directories,
)
from core.database import Database
from core.document_parser import (
    clean_handwritten_ocr_sql,
    detect_exam_set_by_content,
    detect_exam_set_from_text,
    extract_pdf_content,
    parse_multipage_booklet_text_offline,
    parse_problem_text_offline,
    preprocess_image_bytes,
    read_problem_files_locally,
    run_handwriting_ocr_offline,
    save_rotated_image,
)
from core.gemini_engine import GeminiEngine
from core.models import (
    BookletPage,
    ClassRoom,
    Exam,
    ExamSummary,
    Question,
    QuestionAnalytics,
    StudentAnswer,
    Submission,
    set_labels_for_count,
)
from core.sql_grader import (
    execute_and_compare_sqlite,
    fuse_hybrid_grade,
    generate_answer_key_offline,
    grade_question_structural,
)


def _bytes_to_data_url(data: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _data_url_to_bytes(data_url: str) -> tuple[str, bytes] | None:
    if not data_url or "," not in data_url:
        return None
    header, b64 = data_url.split(",", 1)
    mime = "image/jpeg"
    if ":" in header and ";" in header:
        mime = header.split(":", 1)[1].split(";", 1)[0]
    try:
        return mime, base64.b64decode(b64)
    except Exception:
        return None


def _canon_qnum_key(s: str) -> str:
    """Normalize a question number label ('Q1', '1.', 'DQL 1', '#1', 'QDQL-1') for resilient matching."""
    t = (s or "").strip().upper()
    t = re.sub(r"^(?:QUESTION|ITEM|NO\.?|#)\s*", "", t)
    t = re.sub(r"^Q(?=[\dA-Z])", "", t)
    t = re.sub(r"[\s_]+", "-", t)
    t = t.strip(" .):-#")
    return t


def _resolve_question_number(raw_qnum: str, questions: list[Question], already_used: set[str] | None = None) -> str:
    """Resolve an OCR/AI-returned question number ('Q1', '1.', 'DQL 1', etc.) to the exact DB question_number."""
    raw = (raw_qnum or "").strip()
    if not raw or not questions:
        return raw

    # 1. Exact match
    for q in questions:
        if q.question_number.strip() == raw:
            return q.question_number

    # 2. Case-insensitive / canonical normalized match (handles 'Q1' -> '1', 'dql 1' -> 'DQL-1', '1.' -> '1')
    canon_raw = _canon_qnum_key(raw)
    for q in questions:
        if _canon_qnum_key(q.question_number) == canon_raw:
            return q.question_number

    # 3. Numeric suffix fallback (e.g., AI returned 'DQL-1' for an exam numbered '1','2','3' OR '1' for 'DQL-1')
    num_m = re.search(r"(\d+[A-Z]?)$", canon_raw)
    if num_m:
        num_part = num_m.group(1)
        exact_num_matches = [q.question_number for q in questions if _canon_qnum_key(q.question_number) == num_part]
        if len(exact_num_matches) == 1:
            return exact_num_matches[0]
        suffix_matches = [
            q.question_number
            for q in questions
            if re.search(rf"(?:^|-){re.escape(num_part)}$", _canon_qnum_key(q.question_number))
        ]
        if len(suffix_matches) == 1:
            return suffix_matches[0]
        if suffix_matches and already_used:
            unused = [m for m in suffix_matches if m not in already_used]
            if len(unused) == 1:
                return unused[0]

    return raw


def _collect_gemini_answers(
    ocr_res: dict[str, Any],
    questions: list[Question],
    want_ai_grade: bool,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
    """Extract and normalize Gemini Vision answers, tolerating alternate field names and Q-prefixed numbers."""
    extracted_map: dict[str, dict[str, str]] = {}
    precomputed_ai_grades: dict[str, dict[str, Any]] = {}
    used_qnums: set[str] = set()

    for item in ocr_res.get("answers") or []:
        if not isinstance(item, dict):
            continue
        raw_qnum = str(
            item.get("question_number")
            or item.get("q")
            or item.get("number")
            or item.get("item")
            or item.get("id")
            or ""
        ).strip()
        sql_txt = str(
            item.get("extracted_sql")
            or item.get("sql")
            or item.get("student_sql")
            or item.get("answer")
            or item.get("query")
            or ""
        ).strip()
        if not raw_qnum:
            continue

        resolved_qnum = _resolve_question_number(raw_qnum, questions, already_used=used_qnums)
        used_qnums.add(resolved_qnum)
        src_pages = str(item.get("source_pages") or item.get("pages") or "").strip()
        leg_note = str(item.get("legibility_note") or "").strip()

        if resolved_qnum in extracted_map and sql_txt:
            # Merge multiple statements returned for the same question (e.g., 2 separate INSERTs for Q1)
            prev_sql = extracted_map[resolved_qnum]["extracted_sql"]
            if prev_sql and sql_txt not in prev_sql:
                sep = "\n" if prev_sql.rstrip().endswith(";") else ";\n"
                extracted_map[resolved_qnum]["extracted_sql"] = f"{prev_sql}{sep}{sql_txt}"
            elif not prev_sql:
                extracted_map[resolved_qnum]["extracted_sql"] = sql_txt
            if src_pages and src_pages not in extracted_map[resolved_qnum]["source_pages"]:
                prev_pg = extracted_map[resolved_qnum]["source_pages"]
                extracted_map[resolved_qnum]["source_pages"] = f"{prev_pg}, {src_pages}".strip(", ")
        else:
            extracted_map[resolved_qnum] = {
                "extracted_sql": sql_txt,
                "source_pages": src_pages,
                "legibility_note": leg_note,
            }

        if want_ai_grade and item.get("score") is not None:
            precomputed_ai_grades[resolved_qnum] = {
                "question_number": resolved_qnum,
                "score": item.get("score"),
                "status": item.get("status", "partial"),
                "syntax_valid": item.get("syntax_valid", True),
                "feedback": item.get("feedback", ""),
            }

    return extracted_map, precomputed_ai_grades


class ExamService:
    """Application service implementing all instructor workflows for Web & Serverless."""

    def __init__(self, db: Database | None = None) -> None:
        ensure_directories()
        self.db = db or Database()

    def _get_gemini(self) -> GeminiEngine:
        settings = self.db.get_settings()
        return GeminiEngine(
            api_key=settings.get("gemini_api_key", ""),
            model=settings.get("gemini_model", "gemini-3.1-flash-lite"),
        )

    @staticmethod
    def _cleanup_files(paths: list[str]) -> None:
        for p in paths:
            try:
                fp = Path(p)
                if fp.exists() and fp.is_file():
                    fp.unlink()
            except Exception:
                pass

    @staticmethod
    def _copy_to_storage(src: str | Path, target_dir: Path, prefix: str) -> str:
        target_dir.mkdir(parents=True, exist_ok=True)
        src_path = Path(src)
        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in src_path.stem)[:40]
        dest = target_dir / f"{prefix}_{uuid.uuid4().hex[:8]}_{safe_stem}{src_path.suffix.lower()}"
        shutil.copy2(src_path, dest)
        return str(dest)

    # ------------------------------------------------------------------
    # Classes
    # ------------------------------------------------------------------
    def create_class(
        self,
        name: str,
        section: str = "",
        term: str = "",
        instructor: str = "",
        description: str = "",
    ) -> ClassRoom:
        return self.db.create_class(name, section, term, instructor, description)

    def list_classes(self) -> list[ClassRoom]:
        return self.db.list_classes()

    def get_class(self, class_id: int) -> ClassRoom | None:
        return self.db.get_class(class_id)

    def remove_class(self, class_id: int) -> None:
        files = self.db.delete_class(class_id)
        self._cleanup_files(files)

    # ------------------------------------------------------------------
    # Exams & Multi-Set Management
    # ------------------------------------------------------------------
    def create_exam_shell(self, class_id: int, title: str, set_count: int = 1) -> Exam:
        return self.db.create_exam(
            class_id=class_id,
            title=title.strip() or "MySQL Laboratory Exam",
            set_count=max(1, min(10, int(set_count or 1))),
        )

    def update_exam_set_count(self, exam_id: int, set_count: int) -> Exam:
        exam = self.db.get_exam(exam_id)
        if not exam:
            raise ValueError("Exam not found.")
        exam.set_count = max(1, min(10, int(set_count or 1)))
        self.db.update_exam(exam)
        return self.db.get_exam(exam_id) or exam

    def upload_and_extract_problem(
        self,
        class_id: int,
        file_paths: list[str],
        exam_title: str = "",
        existing_exam_id: int | None = None,
        set_label: str = "A",
        set_count: int | None = None,
    ) -> tuple[Exam, list[Question], str]:
        if not file_paths:
            raise ValueError("Please select at least one image, PDF, or Word document.")

        stored_files = [
            self._copy_to_storage(fp, PROBLEM_UPLOADS_DIR, f"c{class_id}_prob")
            for fp in file_paths
            if Path(fp).exists()
        ]
        if not stored_files:
            raise ValueError("Selected file(s) could not be found.")

        gemini = self._get_gemini()
        raw_text, media_parts, read_notes = read_problem_files_locally(
            stored_files, run_ocr=not gemini.is_configured
        )

        extracted_title = exam_title.strip()
        schema_desc = ""
        schema_sql = ""
        seed_sql = ""
        q_dicts: list[dict[str, Any]] = []
        engine_note = ""

        if gemini.is_configured:
            try:
                res = gemini.extract_problem(raw_text, media_parts)
                extracted_title = extracted_title or str(res.get("exam_title") or "").strip()
                schema_desc = str(res.get("schema_description") or "").strip()
                schema_sql = str(res.get("schema_sql") or "").strip()
                seed_sql = str(res.get("seed_sql") or "").strip()
                q_dicts = list(res.get("questions") or [])
                engine_note = f"Extracted {len(q_dicts)} question(s) using Gemini Vision ({gemini.last_model_used})."
            except Exception as exc:
                engine_note = f"Gemini Vision fallback ({exc}); used offline parser."
                if not raw_text.strip():
                    raw_text, _, read_notes = read_problem_files_locally(stored_files, run_ocr=True)

        if not q_dicts:
            fallback_name = Path(file_paths[0]).stem.replace("_", " ").strip()
            draft = parse_problem_text_offline(raw_text, fallback_title=fallback_name or "MySQL Lab Exam")
            extracted_title = extracted_title or draft.exam_title
            schema_desc = schema_desc or draft.schema_description
            schema_sql = schema_sql or draft.schema_sql
            seed_sql = seed_sql or draft.seed_sql
            q_dicts = draft.questions
            if not engine_note:
                if q_dicts:
                    engine_note = f"Extracted {len(q_dicts)} question(s) offline ({'; '.join(read_notes)})."
                else:
                    engine_note = (
                        "File uploaded, but no text questions were detected offline. "
                        "Configure your Gemini API key in Settings (or Vercel GEMINI_API_KEY env var) "
                        "for scanned/image problems, or add questions manually below."
                    )

        extracted_title = extracted_title or Path(file_paths[0]).stem.replace("_", " ")
        target_set = (set_label or "A").strip().upper()
        detected_problem_set, _ = detect_exam_set_from_text(
            raw_text, available_sets=set_labels_for_count(set_count or 10)
        )
        if target_set == "AUTO":
            target_set = detected_problem_set or "A"

        if existing_exam_id is not None:
            exam = self.db.get_exam(existing_exam_id)
            if exam is None:
                raise ValueError("Selected exam no longer exists.")
            if set_count is not None:
                exam.set_count = max(exam.set_count, int(set_count))
            needed_count = ord(target_set[0]) - ord("A") + 1 if target_set.isalpha() else 1
            exam.set_count = max(exam.set_count, needed_count)
            sp_files = dict(exam.set_problem_files or {})
            sp_files[target_set] = [Path(f).name for f in stored_files]
            exam.set_problem_files = sp_files
            if raw_text.strip():
                exam.raw_extracted_text = (
                    f"{exam.raw_extracted_text}\n\n=== Set {target_set} ===\n{raw_text}".strip()
                    if exam.raw_extracted_text
                    else raw_text
                )
            if schema_desc and not exam.schema_description:
                exam.schema_description = schema_desc
            if schema_sql and not exam.schema_sql:
                exam.schema_sql = schema_sql
            if seed_sql and not exam.seed_sql:
                exam.seed_sql = seed_sql
            self.db.update_exam(exam)
        else:
            final_set_count = max(
                int(set_count or 1),
                (ord(target_set[0]) - ord("A") + 1) if target_set.isalpha() else 1,
            )
            exam = self.db.create_exam(
                class_id=class_id,
                title=extracted_title,
                set_count=final_set_count,
                problem_files=[Path(f).name for f in stored_files],
                set_problem_files={target_set: [Path(f).name for f in stored_files]},
                raw_extracted_text=raw_text,
                schema_description=schema_desc,
                schema_sql=schema_sql,
                seed_sql=seed_sql,
            )

        assert exam.id is not None
        question_objs = [
            Question(
                id=None,
                exam_id=exam.id,
                set_label=target_set,
                question_number=str(qd.get("question_number") or idx),
                prompt_text=str(qd.get("prompt_text") or "").strip(),
                points=max(0.5, float(qd.get("points") or 5.0)),
                question_type=str(qd.get("question_type") or "SELECT"),
                sort_order=idx - 1,
            )
            for idx, qd in enumerate(q_dicts, start=1)
            if str(qd.get("prompt_text") or "").strip()
        ]
        saved_questions = self.db.replace_questions(exam.id, question_objs, set_label=target_set)
        refreshed_exam = self.db.get_exam(exam.id)
        set_tag = f"[Set {target_set}] " if (refreshed_exam and refreshed_exam.set_count > 1) else ""
        return refreshed_exam or exam, saved_questions, f"{set_tag}{engine_note}"

    def extract_problem_from_text(
        self,
        class_id: int,
        raw_text: str,
        exam_title: str = "",
        existing_exam_id: int | None = None,
        set_label: str = "A",
        set_count: int = 1,
    ) -> tuple[Exam, list[Question], str]:
        draft = parse_problem_text_offline(raw_text, fallback_title=exam_title or "MySQL Lab Exam")
        target_set = (set_label or "A").strip().upper()
        if existing_exam_id is not None:
            exam = self.db.get_exam(existing_exam_id)
            if not exam:
                raise ValueError("Exam not found.")
            if draft.schema_description and not exam.schema_description:
                exam.schema_description = draft.schema_description
            if draft.schema_sql and not exam.schema_sql:
                exam.schema_sql = draft.schema_sql
            self.db.update_exam(exam)
        else:
            exam = self.db.create_exam(
                class_id=class_id,
                title=exam_title.strip() or draft.exam_title,
                set_count=max(1, min(10, int(set_count or 1))),
                raw_extracted_text=raw_text,
                schema_description=draft.schema_description,
                schema_sql=draft.schema_sql,
                seed_sql=draft.seed_sql,
            )
        assert exam.id is not None
        q_objs = [
            Question(
                id=None,
                exam_id=exam.id,
                set_label=target_set,
                question_number=q["question_number"],
                prompt_text=q["prompt_text"],
                points=q["points"],
                question_type=q["question_type"],
                sort_order=i,
            )
            for i, q in enumerate(draft.questions)
        ]
        saved = self.db.replace_questions(exam.id, q_objs, set_label=target_set)
        return self.db.get_exam(exam.id) or exam, saved, f"[Set {target_set}] Extracted {len(saved)} question(s) from text."

    def remove_exam(self, exam_id: int) -> None:
        files = self.db.delete_exam(exam_id)
        self._cleanup_files(files)

    # ------------------------------------------------------------------
    # Answer Key Generation
    # ------------------------------------------------------------------
    def generate_answer_key(
        self,
        exam_id: int,
        set_label: str | None = None,
    ) -> tuple[Exam, list[Question], str]:
        exam = self.db.get_exam(exam_id)
        if not exam:
            raise ValueError("Exam not found.")

        if set_label is not None and set_label.upper() != "ALL":
            sets_to_process = [set_label.strip().upper()]
        else:
            stats = self.db.get_set_stats(exam_id)
            sets_to_process = sorted(stats.keys()) if stats else ["A"]

        gemini = self._get_gemini()
        all_saved: list[Question] = []
        notes: list[str] = []

        for s_lbl in sets_to_process:
            questions = self.db.list_questions(exam_id, set_label=s_lbl)
            if not questions:
                continue

            payload: dict[str, Any] | None = None
            status_msg = ""

            if gemini.is_configured:
                try:
                    payload = gemini.generate_answer_key(
                        exam_title=f"{exam.title} (Set {s_lbl})",
                        schema_description=exam.schema_description,
                        existing_schema_sql=exam.schema_sql,
                        questions=questions,
                        media_parts=None,
                    )
                    status_msg = f"Set {s_lbl}: {len(questions)} keys via Gemini ({gemini.last_model_used})"
                except Exception as exc:
                    status_msg = f"Set {s_lbl}: Gemini fallback ({exc}); generated offline"

            if payload is None:
                payload = generate_answer_key_offline(
                    schema_description=exam.schema_description,
                    schema_sql=exam.schema_sql,
                    questions=questions,
                )
                if not status_msg:
                    status_msg = f"Set {s_lbl}: generated {len(questions)} MySQL answer keys offline"

            if payload.get("schema_description") and not exam.schema_description:
                exam.schema_description = str(payload["schema_description"]).strip()
            if payload.get("schema_sql") and not exam.schema_sql:
                exam.schema_sql = str(payload["schema_sql"]).strip()
            if payload.get("seed_sql") and not exam.seed_sql:
                exam.seed_sql = str(payload["seed_sql"]).strip()

            by_num = {
                str(item.get("question_number", "")).strip().lower(): item
                for item in payload.get("answers", [])
            }
            updated_questions: list[Question] = []
            for idx, q in enumerate(questions):
                match = by_num.get(q.question_number.strip().lower())
                if not match and idx < len(payload.get("answers", [])):
                    match = payload["answers"][idx]
                if match:
                    q.answer_sql = str(match.get("answer_sql") or q.answer_sql).strip()
                    alts = match.get("alt_answers") or []
                    q.alt_answers = [str(a).strip() for a in alts if str(a).strip()]
                    q.rubric = dict(match.get("rubric") or q.rubric)
                    q.explanation = str(match.get("explanation") or q.explanation).strip()
                updated_questions.append(q)

            saved_qs = self.db.replace_questions(exam_id, updated_questions, set_label=s_lbl)
            all_saved.extend(saved_qs)
            notes.append(status_msg)

        if not all_saved:
            raise ValueError("No questions found for the selected set.")

        exam.answer_key_generated = any(bool(q.answer_sql.strip()) for q in all_saved)
        self.db.update_exam(exam)
        return self.db.get_exam(exam_id) or exam, all_saved, " • ".join(notes)

    # ------------------------------------------------------------------
    # Multi-Page Booklet Scanning & Hybrid Grading (Serverless-Safe)
    # ------------------------------------------------------------------
    def _load_questions_by_set(self, exam: Exam) -> dict[str, list[Question]]:
        assert exam.id is not None
        out: dict[str, list[Question]] = {}
        for s_lbl in exam.available_sets:
            qs = self.db.list_questions(exam.id, set_label=s_lbl)
            if qs:
                out[s_lbl] = qs
        for q in self.db.list_questions(exam.id):
            if q.set_label not in out:
                out.setdefault(q.set_label, []).append(q)
        return out

    def scan_and_grade_booklet(
        self,
        exam_id: int,
        page_files: list[dict[str, Any]],
        student_name: str = "",
        student_id: str = "",
        manual_sql_by_qnum: dict[str, str] | None = None,
        selected_set: str = "AUTO",
    ) -> tuple[Submission, str]:
        exam = self.db.get_exam(exam_id)
        if not exam:
            raise ValueError("Exam not found.")

        questions_by_set = self._load_questions_by_set(exam)
        if not questions_by_set:
            raise ValueError("This exam has no questions yet.")
        if not page_files and not manual_sql_by_qnum:
            raise ValueError("Add at least one booklet page image or PDF to scan.")

        available_sets = sorted(questions_by_set.keys())
        sel_upper = (selected_set or "AUTO").strip().upper()
        auto_detect_mode = (sel_upper == "AUTO") and (len(available_sets) > 1 or exam.set_count > 1)
        forced_set: str | None = None
        if not auto_detect_mode:
            forced_set = sel_upper if sel_upper in questions_by_set else available_sets[0]

        stored_pages: list[BookletPage] = []
        media_parts: list[tuple[str, bytes]] = []
        offline_page_texts: list[str] = []
        gemini = self._get_gemini()
        need_offline_ocr = (not manual_sql_by_qnum) and (not gemini.is_configured)

        for idx, pf in enumerate(page_files, start=1):
            rot = int(pf.get("rotation", 0)) % 360
            # Support direct in-memory bytes (for serverless Re-Scan) OR file path
            if pf.get("bytes") is not None:
                raw_bytes: bytes = pf["bytes"]
                mime = pf.get("mime", "image/jpeg")
                media_parts.append((mime, raw_bytes))
                thumb = _bytes_to_data_url(raw_bytes, mime) if mime.startswith("image/") else ""
                saved_ocr = str(pf.get("ocr_text") or "")
                offline_page_texts.append(saved_ocr)
                stored_pages.append(
                    BookletPage(
                        id=None, submission_id=None, page_number=idx,
                        image_path=pf.get("path", ""), ocr_text=saved_ocr, rotation=0, thumb_data=thumb,
                    )
                )
                continue

            src = pf["path"]
            ext = Path(src).suffix.lower()
            stored_path = self._copy_to_storage(src, BOOKLET_UPLOADS_DIR, f"e{exam_id}_p{idx}")

            if ext in SUPPORTED_IMAGE_EXTS:
                if rot != 0:
                    save_rotated_image(stored_path, rot)
                img_bytes, mime = preprocess_image_bytes(
                    stored_path, rotation=0, max_dim=1600, enhance_handwriting=False, jpeg_quality=86
                )
                # Store crisp serverless-safe preview in DB so View Pages & Re-Scan survive cold starts!
                thumb_bytes, _ = preprocess_image_bytes(
                    stored_path, rotation=0, max_dim=1200, enhance_handwriting=False, jpeg_quality=76
                )
                thumb_url = _bytes_to_data_url(thumb_bytes, "image/jpeg")
                media_parts.append((mime, img_bytes))
                ocr_txt = clean_handwritten_ocr_sql(run_handwriting_ocr_offline(stored_path)) if need_offline_ocr else ""
                offline_page_texts.append(ocr_txt)
                stored_pages.append(
                    BookletPage(
                        id=None, submission_id=None, page_number=idx,
                        image_path=stored_path, ocr_text=ocr_txt, rotation=0, thumb_data=thumb_url,
                    )
                )
            elif ext in SUPPORTED_PDF_EXTS:
                pdf_text, per_page = extract_pdf_content(stored_path)
                media_parts.append(("application/pdf", Path(stored_path).read_bytes()))
                offline_page_texts.extend(per_page if per_page else [pdf_text])
                stored_pages.append(
                    BookletPage(
                        id=None, submission_id=None, page_number=idx,
                        image_path=stored_path, ocr_text=pdf_text, rotation=0, thumb_data="",
                    )
                )

        settings = self.db.get_settings()
        detected_name = student_name.strip()
        detected_id = student_id.strip()
        resolved_set = forced_set or available_sets[0]
        set_auto_detected = False
        set_detection_note = f"Manually selected Set {resolved_set}" if forced_set and exam.set_count > 1 else ""
        extracted_map: dict[str, dict[str, str]] = {}
        precomputed_ai_grades: dict[str, dict[str, Any]] = {}
        scan_note = ""

        if manual_sql_by_qnum:
            if auto_detect_mode:
                resolved_set, set_detection_note = detect_exam_set_by_content(
                    list(manual_sql_by_qnum.values()), questions_by_set
                )
                set_auto_detected = True
            active_questions = questions_by_set.get(resolved_set) or questions_by_set[available_sets[0]]
            for q in active_questions:
                extracted_map[q.question_number] = {
                    "extracted_sql": manual_sql_by_qnum.get(q.question_number, "").strip(),
                    "source_pages": f"Pages 1-{len(stored_pages)}" if len(stored_pages) > 1 else ("Page 1" if stored_pages else "Manual"),
                    "legibility_note": "",
                }
            scan_note = "Graded using instructor-provided SQL text."

        elif gemini.is_configured and media_parts:
            try:
                default_qs = questions_by_set.get(resolved_set) or questions_by_set[available_sets[0]]
                want_ai_grade = settings.get("grading_mode", "hybrid") in ("hybrid", "ai_only")
                ignore_tbls = settings.get("ignore_table_names", "true").lower() == "true"
                ocr_res = gemini.scan_multipage_booklet(
                    page_media=media_parts,
                    questions=default_qs,
                    exam_title=exam.title,
                    schema_description=exam.schema_description,
                    available_sets=available_sets,
                    sets_questions=questions_by_set if auto_detect_mode else None,
                    forced_set=forced_set,
                    include_grading=want_ai_grade,
                    ignore_table_names=ignore_tbls,
                    fast=True,
                )

                def _apply_ocr_res(res_obj: dict[str, Any]) -> tuple[str, bool, str, dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
                    nonlocal detected_name, detected_id
                    if not detected_name and res_obj.get("student_name"):
                        detected_name = str(res_obj["student_name"]).strip()
                    if not detected_id and res_obj.get("student_id"):
                        detected_id = str(res_obj["student_id"]).strip()

                    r_set = resolved_set
                    r_auto = set_auto_detected
                    r_note = set_detection_note
                    if auto_detect_mode:
                        g_set = str(res_obj.get("detected_set") or "").strip().upper()
                        if g_set.startswith("SET"):
                            g_set = g_set.replace("SET", "").strip(" :-")
                        if g_set in questions_by_set:
                            r_set = g_set
                            r_auto = True
                            r_note = str(res_obj.get("set_detection_reason") or f"Detected Set {g_set} via Gemini Vision").strip()
                        else:
                            all_sqls = [
                                str(it.get("extracted_sql") or it.get("sql") or "")
                                for it in (res_obj.get("answers") or [])
                                if isinstance(it, dict)
                            ]
                            r_set, r_note = detect_exam_set_by_content(all_sqls, questions_by_set)
                            r_auto = True

                    target_qs = questions_by_set.get(r_set) or questions_by_set[available_sets[0]]
                    ex_map, pre_ai = _collect_gemini_answers(res_obj, target_qs, want_ai_grade)
                    return r_set, r_auto, r_note, ex_map, pre_ai

                resolved_set, set_auto_detected, set_detection_note, extracted_map, precomputed_ai_grades = _apply_ocr_res(ocr_res)

                # Automatic Empty-Scan Recovery: if the fast flash-lite pass returned 0 answers,
                # automatically retry once with a stronger full-thinking Flash Vision pass!
                has_non_empty = any(bool(v.get("extracted_sql", "").strip()) for v in extracted_map.values())
                retried_deep = False
                if not has_non_empty:
                    try:
                        retry_res = gemini.scan_multipage_booklet(
                            page_media=media_parts,
                            questions=questions_by_set.get(resolved_set) or default_qs,
                            exam_title=exam.title,
                            schema_description=exam.schema_description,
                            available_sets=available_sets,
                            sets_questions=questions_by_set if auto_detect_mode else None,
                            forced_set=forced_set,
                            include_grading=want_ai_grade,
                            ignore_table_names=ignore_tbls,
                            fast=False,
                        )
                        r_set2, r_auto2, r_note2, ex_map2, pre_ai2 = _apply_ocr_res(retry_res)
                        if any(bool(v.get("extracted_sql", "").strip()) for v in ex_map2.values()):
                            resolved_set, set_auto_detected, set_detection_note = r_set2, r_auto2, r_note2
                            extracted_map, precomputed_ai_grades = ex_map2, pre_ai2
                            retried_deep = True
                    except Exception:
                        pass

                if not extracted_map:
                    extracted_map["__blank__"] = {"extracted_sql": "", "source_pages": "", "legibility_note": ""}
                deep_tag = " [deep vision retry]" if retried_deep else ""
                scan_note = f"Scanned {len(stored_pages)} page(s) with Gemini Vision ({gemini.last_model_used}){deep_tag}."
            except Exception as exc:
                scan_note = f"Gemini Vision OCR failed ({exc}); fell back to offline parser."
                offline_page_texts = [
                    clean_handwritten_ocr_sql(run_handwriting_ocr_offline(bp.image_path))
                    if bp.image_path and Path(bp.image_path).exists() and Path(bp.image_path).suffix.lower() in SUPPORTED_IMAGE_EXTS
                    else bp.ocr_text
                    for bp in stored_pages
                ]

        if not extracted_map:
            if auto_detect_mode:
                hdr_set, hdr_reason = detect_exam_set_from_text(
                    "\n".join(offline_page_texts), available_sets=available_sets
                )
                if hdr_set and hdr_set in questions_by_set:
                    resolved_set = hdr_set
                    set_detection_note = hdr_reason
                    set_auto_detected = True
                else:
                    resolved_set, set_detection_note = detect_exam_set_by_content(
                        offline_page_texts, questions_by_set
                    )
                    set_auto_detected = True

            active_questions = questions_by_set.get(resolved_set) or questions_by_set[available_sets[0]]
            offline_parsed = parse_multipage_booklet_text_offline(
                offline_page_texts,
                [q.question_number for q in active_questions],
                available_sets=available_sets,
            )
            if not detected_name and offline_parsed.get("student_name"):
                detected_name = offline_parsed["student_name"]
            if not detected_id and offline_parsed.get("student_id"):
                detected_id = offline_parsed["student_id"]
            for item in offline_parsed.get("answers", []):
                extracted_map[item["question_number"]] = {
                    "extracted_sql": item["extracted_sql"],
                    "source_pages": item["source_pages"],
                    "legibility_note": item["legibility_note"],
                }
            if not scan_note:
                has_any = any(bool(v["extracted_sql"]) for v in extracted_map.values())
                scan_note = (
                    f"Scanned {len(stored_pages)} page(s) offline."
                    if has_any
                    else f"Saved {len(stored_pages)} page(s). Add a Gemini API key in Settings for handwritten booklet OCR."
                )

        questions = questions_by_set.get(resolved_set) or questions_by_set[available_sets[0]]
        answers, engine_used = self._grade_extracted_answers(
            exam=exam,
            questions=questions,
            extracted_map=extracted_map,
            settings=settings,
            gemini=gemini,
            precomputed_ai_grades=precomputed_ai_grades,
        )

        total_score = round(sum(a.score for a in answers), 2)
        max_score = round(sum(q.points for q in questions), 2)
        pct = round((total_score / max_score * 100.0) if max_score > 0 else 0.0, 2)
        threshold = float(settings.get("passing_percentage", "60") or 60)
        passed = pct >= threshold

        submission = Submission(
            id=None,
            exam_id=exam_id,
            student_name=detected_name or "Unnamed Student",
            student_id=detected_id,
            exam_set=resolved_set,
            set_auto_detected=set_auto_detected,
            set_detection_note=set_detection_note,
            total_score=total_score,
            max_score=max_score,
            percentage=pct,
            passed=passed,
            page_count=len(stored_pages),
            grading_engine=engine_used,
            notes=scan_note,
        )
        saved = self.db.save_submission(submission, stored_pages, answers)
        set_summary = f" [Set {saved.exam_set}]" if exam.set_count > 1 else ""
        return saved, f"{scan_note}{set_summary} Graded ({engine_used}): {saved.total_score}/{saved.max_score} ({saved.percentage}%)."

    def rescan_submission(self, submission_id: int, selected_set: str = "AUTO") -> tuple[Submission, str]:
        old_sub = self.db.get_submission(submission_id)
        if not old_sub:
            raise ValueError("Submission not found.")
        page_inputs: list[dict[str, Any]] = []
        for bp in old_sub.pages:
            if bp.image_path and Path(bp.image_path).exists():
                page_inputs.append({"path": bp.image_path, "rotation": bp.rotation})
            elif bp.thumb_data:
                decoded = _data_url_to_bytes(bp.thumb_data)
                if decoded:
                    mime, raw = decoded
                    page_inputs.append({"bytes": raw, "mime": mime, "path": bp.image_path, "ocr_text": bp.ocr_text})
        if not page_inputs:
            raise ValueError("No saved booklet page images available to re-scan.")

        new_sub, msg = self.scan_and_grade_booklet(
            exam_id=old_sub.exam_id,
            page_files=page_inputs,
            student_name="" if old_sub.student_name == "Unnamed Student" else old_sub.student_name,
            student_id=old_sub.student_id,
            manual_sql_by_qnum=None,
            selected_set=selected_set,
        )
        self.remove_submission(submission_id)
        return new_sub, msg

    def switch_submission_set_and_regrade(self, submission_id: int, new_set: str) -> tuple[Submission, str]:
        sub = self.db.get_submission(submission_id)
        if not sub:
            raise ValueError("Submission not found.")
        exam = self.db.get_exam(sub.exam_id)
        if not exam:
            raise ValueError("Exam not found.")

        target_set = new_set.strip().upper()
        new_questions = self.db.list_questions(sub.exam_id, set_label=target_set)
        if not new_questions:
            raise ValueError(f"Set {target_set} has no questions configured yet.")

        prev_by_qnum = {a.question_number.strip().lower(): a for a in sub.answers}
        extracted_map: dict[str, dict[str, str]] = {}
        for idx, q in enumerate(new_questions):
            prev = prev_by_qnum.get(q.question_number.strip().lower())
            if prev is None and idx < len(sub.answers):
                prev = sub.answers[idx]
            extracted_map[q.question_number] = {
                "extracted_sql": prev.extracted_sql if prev else "",
                "source_pages": prev.source_pages if prev else "",
                "legibility_note": "",
            }

        settings = self.db.get_settings()
        gemini = self._get_gemini()
        new_answers, engine_used = self._grade_extracted_answers(
            exam=exam,
            questions=new_questions,
            extracted_map=extracted_map,
            settings=settings,
            gemini=gemini,
        )
        sub.exam_set = target_set
        sub.set_auto_detected = False
        sub.set_detection_note = f"Switched manually to Set {target_set}"
        sub.total_score = round(sum(a.score for a in new_answers), 2)
        sub.max_score = round(sum(q.points for q in new_questions), 2)
        sub.percentage = round((sub.total_score / sub.max_score * 100.0) if sub.max_score > 0 else 0.0, 2)
        threshold = float(settings.get("passing_percentage", "60") or 60)
        sub.passed = sub.percentage >= threshold
        sub.grading_engine = engine_used

        saved = self.db.save_submission(sub, sub.pages, new_answers)
        return saved, f"Re-graded against Set {target_set}: {saved.total_score}/{saved.max_score} ({saved.percentage}%)."

    def regrade_submission(
        self,
        submission_id: int,
        edited_sql_by_qid: dict[int, str] | None = None,
        student_name: str | None = None,
        student_id: str | None = None,
    ) -> tuple[Submission, str]:
        sub = self.db.get_submission(submission_id)
        if not sub:
            raise ValueError("Submission not found.")
        exam = self.db.get_exam(sub.exam_id)
        if not exam:
            raise ValueError("Exam not found.")
        questions = self.db.list_questions(sub.exam_id, set_label=sub.exam_set) or self.db.list_questions(sub.exam_id)
        existing_ans_by_qid = {a.question_id: a for a in sub.answers}

        extracted_map: dict[str, dict[str, str]] = {}
        for q in questions:
            prev = existing_ans_by_qid.get(q.id or -1)
            sql = (
                edited_sql_by_qid[q.id]
                if (edited_sql_by_qid and q.id in edited_sql_by_qid)
                else (prev.extracted_sql if prev else "")
            )
            extracted_map[q.question_number] = {
                "extracted_sql": sql.strip(),
                "source_pages": prev.source_pages if prev else "",
                "legibility_note": "",
            }

        settings = self.db.get_settings()
        gemini = self._get_gemini()
        new_answers, engine_used = self._grade_extracted_answers(
            exam=exam,
            questions=questions,
            extracted_map=extracted_map,
            settings=settings,
            gemini=gemini,
        )

        if student_name is not None:
            sub.student_name = student_name.strip() or sub.student_name
        if student_id is not None:
            sub.student_id = student_id.strip()

        sub.total_score = round(sum(a.score for a in new_answers), 2)
        sub.max_score = round(sum(q.points for q in questions), 2)
        sub.percentage = round((sub.total_score / sub.max_score * 100.0) if sub.max_score > 0 else 0.0, 2)
        threshold = float(settings.get("passing_percentage", "60") or 60)
        sub.passed = sub.percentage >= threshold
        sub.grading_engine = engine_used

        saved = self.db.save_submission(sub, sub.pages, new_answers)
        return saved, f"Re-graded ({engine_used}): {saved.total_score}/{saved.max_score} ({saved.percentage}%)."

    def _grade_extracted_answers(
        self,
        exam: Exam,
        questions: list[Question],
        extracted_map: dict[str, dict[str, str]],
        settings: dict[str, str],
        gemini: GeminiEngine,
        precomputed_ai_grades: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[list[StudentAnswer], str]:
        grading_mode = settings.get("grading_mode", "hybrid")
        use_sqlite = settings.get("use_sqlite_sandbox", "true").lower() == "true"
        ignore_table_names = settings.get("ignore_table_names", "true").lower() == "true"

        structural_results: dict[str, dict[str, Any]] = {}
        sandbox_results: dict[str, tuple[bool | None, str]] = {}
        ai_candidates: list[dict[str, Any]] = []
        ai_grades_map: dict[str, dict[str, Any]] = dict(precomputed_ai_grades or {})

        for q in questions:
            item = extracted_map.get(q.question_number, {})
            stu_sql = item.get("extracted_sql", "").strip()
            struct = grade_question_structural(q, stu_sql, ignore_table_names=ignore_table_names)
            structural_results[q.question_number] = struct

            exec_match: bool | None = None
            exec_note = ""
            if stu_sql and q.answer_sql.strip() and grading_mode != "ai_only" and use_sqlite:
                exec_match, exec_note = execute_and_compare_sqlite(
                    exam.schema_sql,
                    exam.seed_sql,
                    q.answer_sql,
                    stu_sql,
                    ignore_table_names=ignore_table_names,
                )
            sandbox_results[q.question_number] = (exec_match, exec_note)

            if (
                stu_sql
                and struct["status"] != "exact"
                and q.question_number not in ai_grades_map
                and grading_mode in ("hybrid", "ai_only")
                and gemini.is_configured
            ):
                ai_candidates.append(
                    {
                        "question_number": q.question_number,
                        "question_prompt": q.prompt_text,
                        "max_points": q.points,
                        "canonical_answer_sql": q.answer_sql,
                        "alternative_answers": q.alt_answers,
                        "rubric": q.rubric,
                        "student_sql": stu_sql,
                        "sandbox_check": exec_note,
                    }
                )

        used_ai = bool(ai_grades_map)
        if ai_candidates:
            try:
                ai_res = gemini.grade_answers_semantic(
                    exam.schema_description,
                    ai_candidates,
                    ignore_table_names=ignore_table_names,
                )
                for g in ai_res.get("grades") or []:
                    if not isinstance(g, dict):
                        continue
                    rk = _resolve_question_number(str(g.get("question_number") or g.get("q") or "").strip(), questions)
                    if rk:
                        ai_grades_map[rk] = g
                used_ai = True
            except Exception:
                pass

        final_answers: list[StudentAnswer] = []
        for q in questions:
            item = extracted_map.get(q.question_number, {})
            stu_sql = item.get("extracted_sql", "").strip()
            source_pages = item.get("source_pages", "")
            leg_note = item.get("legibility_note", "")

            struct = structural_results[q.question_number]
            exec_match, exec_note = sandbox_results[q.question_number]
            ai_g = ai_grades_map.get(q.question_number)

            fused = fuse_hybrid_grade(
                question=q,
                student_sql=stu_sql,
                structural=struct,
                exec_match=exec_match,
                exec_note=exec_note,
                ai_grade=ai_g,
                grading_mode=grading_mode,
            )
            fb = fused["feedback"]
            if leg_note:
                fb = f"{fb} (OCR note: {leg_note})".strip()

            final_answers.append(
                StudentAnswer(
                    id=None, submission_id=None, question_id=q.id or 0,
                    question_number=q.question_number, max_points=q.points,
                    extracted_sql=stu_sql, source_pages=source_pages,
                    score=float(fused["score"]), status=str(fused["status"]),
                    syntax_valid=bool(fused["syntax_valid"]),
                    execution_match=fused["execution_match"],
                    feedback=fb, manual_override=False,
                )
            )

        if used_ai and use_sqlite:
            engine_label = "Hybrid (Gemini + SQL Sandbox)"
        elif used_ai:
            engine_label = "Gemini Semantic + SQL Parser"
        elif use_sqlite:
            engine_label = "Offline SQL Parser + SQLite Sandbox"
        else:
            engine_label = "Offline SQL Parser"
        return final_answers, engine_label

    def override_student_answer(
        self,
        answer_id: int,
        submission_id: int,
        score: float,
        max_points: float,
        extracted_sql: str,
        feedback: str,
    ) -> Submission | None:
        clamped = max(0.0, min(float(max_points), float(score)))
        if not extracted_sql.strip() and clamped == 0:
            status = "blank"
        elif clamped >= max_points:
            status = "verified"
        elif clamped > 0:
            status = "partial"
        else:
            status = "incorrect"
        threshold = float(self.db.get_setting("passing_percentage", "60") or 60)
        return self.db.update_student_answer(
            answer_id=answer_id,
            submission_id=submission_id,
            score=clamped,
            extracted_sql=extracted_sql,
            feedback=feedback,
            status=status,
            passing_threshold=threshold,
            manual_override=True,
        )

    def scan_single_answer_item(
        self,
        submission_id: int,
        answer_id: int,
        file_path: str,
        rotation: int = 0,
    ) -> tuple[Submission, str, str]:
        """Extract & grade a single student question from a close-up camera/gallery photo."""
        sub = self.db.get_submission(submission_id)
        if not sub:
            raise ValueError("Submission not found.")
        exam = self.db.get_exam(sub.exam_id)
        if not exam:
            raise ValueError("Exam not found.")

        ans = next((a for a in sub.answers if a.id == answer_id), None)
        if not ans:
            raise ValueError("Answer item not found in this submission.")

        questions = self.db.list_questions(sub.exam_id, set_label=sub.exam_set) or self.db.list_questions(sub.exam_id)
        question = next((q for q in questions if q.id == ans.question_id), None)
        if not question:
            raise ValueError("Question definition not found.")

        p = Path(file_path)
        if not p.exists():
            raise ValueError("Uploaded image file could not be read.")

        ext = p.suffix.lower()
        if ext in SUPPORTED_IMAGE_EXTS:
            img_bytes, mime = preprocess_image_bytes(
                p, rotation=int(rotation) % 360, max_dim=1600, enhance_handwriting=False, jpeg_quality=88
            )
            media_parts = [(mime, img_bytes)]
        elif ext in SUPPORTED_PDF_EXTS:
            media_parts = [("application/pdf", p.read_bytes())]
        else:
            raise ValueError("Unsupported file format. Please capture or select an image or PDF.")

        settings = self.db.get_settings()
        gemini = self._get_gemini()
        grading_mode = settings.get("grading_mode", "hybrid")
        use_sqlite = settings.get("use_sqlite_sandbox", "true").lower() == "true"
        ignore_table_names = settings.get("ignore_table_names", "true").lower() == "true"
        want_ai_grade = grading_mode in ("hybrid", "ai_only")

        extracted_sql = ""
        leg_note = ""
        ai_grade: dict[str, Any] | None = None
        ocr_note = ""

        if gemini.is_configured:
            try:
                res = gemini.scan_single_item(
                    page_media=media_parts,
                    question=question,
                    exam_title=exam.title,
                    schema_description=exam.schema_description,
                    include_grading=want_ai_grade,
                    ignore_table_names=ignore_table_names,
                    fast=True,
                )
                extracted_sql = str(
                    res.get("extracted_sql") or res.get("sql") or res.get("student_sql") or res.get("answer") or ""
                ).strip()
                leg_note = str(res.get("legibility_note") or "").strip()

                # Automatic deeper vision retry if fast pass returned blank
                if not extracted_sql:
                    res2 = gemini.scan_single_item(
                        page_media=media_parts,
                        question=question,
                        exam_title=exam.title,
                        schema_description=exam.schema_description,
                        include_grading=want_ai_grade,
                        ignore_table_names=ignore_table_names,
                        fast=False,
                    )
                    sql2 = str(
                        res2.get("extracted_sql") or res2.get("sql") or res2.get("student_sql") or res2.get("answer") or ""
                    ).strip()
                    if sql2:
                        res = res2
                        extracted_sql = sql2
                        leg_note = str(res2.get("legibility_note") or "").strip()

                if want_ai_grade and res.get("score") is not None and extracted_sql:
                    ai_grade = {
                        "question_number": question.question_number,
                        "score": res.get("score"),
                        "status": res.get("status", "partial"),
                        "syntax_valid": res.get("syntax_valid", True),
                        "feedback": res.get("feedback", ""),
                    }
                ocr_note = f"Gemini Vision ({gemini.last_model_used})"
            except Exception as exc:
                ocr_note = f"Gemini fallback ({exc})"

        if not extracted_sql and ext in SUPPORTED_IMAGE_EXTS:
            raw_ocr = clean_handwritten_ocr_sql(run_handwriting_ocr_offline(p))
            if raw_ocr.strip():
                # Strip leading question number prefix like '2.' or 'Q2.'
                extracted_sql = re.sub(r"^\s*(?:Q(?:uestion)?\s*)?\d+[.)]\s*", "", raw_ocr.strip(), flags=re.I)
                ocr_note = ocr_note or "Offline OCR"
        elif not extracted_sql and ext in SUPPORTED_PDF_EXTS:
            pdf_txt, _ = extract_pdf_content(p)
            if pdf_txt.strip():
                extracted_sql = pdf_txt.strip()
                ocr_note = ocr_note or "PDF text"

        struct = grade_question_structural(question, extracted_sql, ignore_table_names=ignore_table_names)
        exec_match: bool | None = None
        exec_note = ""
        if extracted_sql and question.answer_sql.strip() and grading_mode != "ai_only" and use_sqlite:
            exec_match, exec_note = execute_and_compare_sqlite(
                exam.schema_sql,
                exam.seed_sql,
                question.answer_sql,
                extracted_sql,
                ignore_table_names=ignore_table_names,
            )

        if extracted_sql and struct["status"] != "exact" and ai_grade is None and want_ai_grade and gemini.is_configured:
            try:
                ai_res = gemini.grade_answers_semantic(
                    exam.schema_description,
                    [
                        {
                            "question_number": question.question_number,
                            "question_prompt": question.prompt_text,
                            "max_points": question.points,
                            "canonical_answer_sql": question.answer_sql,
                            "alternative_answers": question.alt_answers,
                            "rubric": question.rubric,
                            "student_sql": extracted_sql,
                            "sandbox_check": exec_note,
                        }
                    ],
                    ignore_table_names=ignore_table_names,
                )
                grades = ai_res.get("grades") or []
                if grades:
                    ai_grade = grades[0]
            except Exception:
                pass

        fused = fuse_hybrid_grade(
            question=question,
            student_sql=extracted_sql,
            structural=struct,
            exec_match=exec_match,
            exec_note=exec_note,
            ai_grade=ai_grade,
            grading_mode=grading_mode,
        )
        fb = fused["feedback"]
        if leg_note:
            fb = f"{fb} (OCR note: {leg_note})".strip()

        threshold = float(settings.get("passing_percentage", "60") or 60)
        updated = self.db.update_student_answer(
            answer_id=answer_id,
            submission_id=submission_id,
            score=float(fused["score"]),
            extracted_sql=extracted_sql,
            feedback=fb,
            status=str(fused["status"]),
            passing_threshold=threshold,
            manual_override=False,
            syntax_valid=bool(fused["syntax_valid"]),
            execution_match=fused["execution_match"],
            update_exec_match=True,
            source_pages="Item Camera",
        )
        if not updated:
            raise ValueError("Failed to update submission.")

        if extracted_sql:
            msg = f"Extracted & graded Q{question.question_number} ({ocr_note}): {fused['score']}/{question.points} pts."
        else:
            msg = f"No handwritten SQL detected in photo for Q{question.question_number}. Try a closer, well-lit photo or edit manually."
        return updated, extracted_sql, msg

    def remove_submission(self, submission_id: int) -> None:
        files = self.db.delete_submission(submission_id)
        self._cleanup_files(files)

    # ------------------------------------------------------------------
    # Summary Analytics
    # ------------------------------------------------------------------
    def build_exam_summary(self, exam_id: int, set_filter: str = "ALL") -> ExamSummary:
        exam = self.db.get_exam(exam_id)
        if not exam:
            raise ValueError("Exam not found.")
        classroom = self.db.get_class(exam.class_id)
        filt = (set_filter or "ALL").strip().upper()
        questions = (
            self.db.list_questions(exam_id, set_label=filt)
            if filt != "ALL"
            else self.db.list_questions(exam_id)
        )
        all_submissions = self.db.list_submissions(exam_id, include_details=True)
        set_counts: dict[str, int] = {s: 0 for s in exam.available_sets}
        for s in all_submissions:
            set_counts[s.exam_set] = set_counts.get(s.exam_set, 0) + 1

        submissions = [s for s in all_submissions if s.exam_set == filt] if filt != "ALL" else all_submissions
        threshold = float(self.db.get_setting("passing_percentage", "60") or 60)

        if filt != "ALL":
            max_points = round(sum(q.points for q in questions), 2) or exam.total_points
        else:
            max_points = round(max((s.max_score for s in submissions), default=exam.total_points), 2) or exam.total_points

        total_students = len(submissions)
        total_pages = sum(s.page_count for s in submissions)
        brackets = {"90-100%": 0, "80-89%": 0, "70-79%": 0, "60-69%": 0, "<60%": 0}

        if total_students > 0:
            scores = [s.total_score for s in submissions]
            pcts = [s.percentage for s in submissions]
            avg_score = round(statistics.mean(scores), 2)
            avg_pct = round(statistics.mean(pcts), 1)
            highest = round(max(scores), 2)
            lowest = round(min(scores), 2)
            median = round(statistics.median(scores), 2)
            pass_cnt = sum(1 for s in submissions if s.percentage >= threshold)
            fail_cnt = total_students - pass_cnt
            pass_rate = round((pass_cnt / total_students) * 100.0, 1)
            for p in pcts:
                if p >= 90:
                    brackets["90-100%"] += 1
                elif p >= 80:
                    brackets["80-89%"] += 1
                elif p >= 70:
                    brackets["70-79%"] += 1
                elif p >= 60:
                    brackets["60-69%"] += 1
                else:
                    brackets["<60%"] += 1
        else:
            avg_score = avg_pct = highest = lowest = median = pass_rate = 0.0
            pass_cnt = fail_cnt = 0

        q_analytics: list[QuestionAnalytics] = []
        for q in questions:
            set_subs = [s for s in submissions if s.exam_set == q.set_label]
            q_scores: list[float] = []
            full_c = partial_c = zero_c = 0
            issues: list[str] = []

            for sub in set_subs:
                ans = next((a for a in sub.answers if a.question_id == q.id), None)
                sc = ans.score if ans else 0.0
                q_scores.append(sc)
                if sc >= q.points:
                    full_c += 1
                elif sc > 0:
                    partial_c += 1
                    if ans and ans.feedback:
                        issues.append(ans.feedback.split(".")[0].strip())
                else:
                    zero_c += 1
                    if ans and ans.feedback:
                        issues.append(ans.feedback.split(".")[0].strip())

            avg_q = round(statistics.mean(q_scores), 2) if q_scores else 0.0
            avg_q_pct = round((avg_q / q.points * 100.0) if q.points > 0 else 0.0, 1)
            common_issue = Counter(issues).most_common(1)[0][0] if issues else (
                "No submissions for this set yet" if not set_subs else "Strong mastery"
            )
            q_analytics.append(
                QuestionAnalytics(
                    question_id=q.id or 0, question_number=q.question_number,
                    prompt_text=q.prompt_text, max_points=q.points,
                    avg_score=avg_q, avg_percentage=avg_q_pct,
                    full_credit_count=full_c, partial_credit_count=partial_c,
                    zero_credit_count=zero_c, common_issue=common_issue,
                    set_label=q.set_label,
                )
            )

        return ExamSummary(
            class_name=classroom.name if classroom else "Unknown Class",
            class_section=classroom.section if classroom else "",
            exam_id=exam_id, exam_title=exam.title, set_count=exam.set_count,
            active_set_filter=filt, max_points=max_points, passing_threshold=threshold,
            total_students=total_students, average_score=avg_score, average_percentage=avg_pct,
            highest_score=highest, lowest_score=lowest, median_score=median,
            pass_count=pass_cnt, fail_count=fail_cnt, pass_rate=pass_rate,
            total_pages_scanned=total_pages, set_counts=set_counts, score_brackets=brackets,
            submissions=submissions, question_analytics=q_analytics,
        )
