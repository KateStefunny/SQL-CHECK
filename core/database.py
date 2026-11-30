"""Dual SQLite + PostgreSQL persistence layer for local dev and Vercel Serverless deployment.

- Automatically uses PostgreSQL (Neon / Supabase / Vercel Postgres) when POSTGRES_URL or DATABASE_URL is set.
- Automatically falls back to SQLite (local data/ or /tmp on Vercel) for zero-config previews and tests.
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from core.config import DATABASE_URL, DB_PATH, DEFAULT_SETTINGS, IS_VERCEL, ensure_directories
from core.models import (
    BookletPage,
    ClassRoom,
    Exam,
    Question,
    StudentAnswer,
    Submission,
)


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


class _UnifiedSession:
    """Thin DB wrapper unifying sqlite3 and psycopg (PostgreSQL) queries."""

    def __init__(self, conn: Any, is_postgres: bool) -> None:
        self.conn = conn
        self.is_postgres = is_postgres

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self.is_postgres else query

    def execute(self, query: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        q = self._sql(query)
        cur = self.conn.cursor()
        cur.execute(q, params)
        return cur

    def insert_returning_id(self, query: str, params: tuple[Any, ...] | list[Any] = ()) -> int:
        if self.is_postgres:
            q = self._sql(query).rstrip().rstrip(";") + " RETURNING id"
            cur = self.conn.cursor()
            cur.execute(q, params)
            row = cur.fetchone()
            return int(row["id"])
        cur = self.conn.cursor()
        cur.execute(query, params)
        return int(cur.lastrowid)

    def fetchall(self, query: str, params: tuple[Any, ...] | list[Any] = ()) -> list[dict[str, Any]]:
        cur = self.execute(query, params)
        rows = cur.fetchall()
        return [dict(r) for r in rows]

    def fetchone(self, query: str, params: tuple[Any, ...] | list[Any] = ()) -> dict[str, Any] | None:
        cur = self.execute(query, params)
        row = cur.fetchone()
        return dict(row) if row is not None else None


class Database:
    """Repository supporting both SQLite and PostgreSQL seamlessly."""

    def __init__(self, db_path: Path | str | None = None, database_url: str | None = None) -> None:
        ensure_directories()
        self.database_url = (database_url if database_url is not None else DATABASE_URL).strip()
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))
        self.db_path = Path(db_path) if db_path else DB_PATH
        if not self.is_postgres:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def storage_info(self) -> dict[str, Any]:
        if self.is_postgres:
            return {
                "backend": "PostgreSQL",
                "persistent": True,
                "label": "PostgreSQL (Persistent Cloud DB)",
            }
        if IS_VERCEL:
            return {
                "backend": "SQLite (/tmp)",
                "persistent": False,
                "label": "Temporary /tmp SQLite — Add Neon/Postgres DATABASE_URL in Vercel for permanent storage",
            }
        return {
            "backend": "SQLite (Local)",
            "persistent": True,
            "label": f"Local SQLite ({self.db_path.name})",
        }

    @contextmanager
    def _session(self) -> Iterator[_UnifiedSession]:
        if self.is_postgres:
            import psycopg
            from psycopg.rows import dict_row

            conn = psycopg.connect(self.database_url, row_factory=dict_row, prepare_threshold=None)
            try:
                with conn:
                    yield _UnifiedSession(conn, is_postgres=True)
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            try:
                with conn:
                    yield _UnifiedSession(conn, is_postgres=False)
            finally:
                conn.close()

    def _init_schema(self) -> None:
        pk = "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        real_t = "DOUBLE PRECISION" if self.is_postgres else "REAL"
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS classes (
                id {pk},
                name TEXT NOT NULL,
                section TEXT DEFAULT '',
                term TEXT DEFAULT '',
                instructor TEXT DEFAULT '',
                description TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS exams (
                id {pk},
                class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                set_count INTEGER DEFAULT 1,
                problem_files_json TEXT DEFAULT '[]',
                set_problem_files_json TEXT DEFAULT '{{}}',
                raw_extracted_text TEXT DEFAULT '',
                schema_description TEXT DEFAULT '',
                schema_sql TEXT DEFAULT '',
                seed_sql TEXT DEFAULT '',
                total_points {real_t} DEFAULT 0.0,
                answer_key_generated INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS questions (
                id {pk},
                exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
                set_label TEXT NOT NULL DEFAULT 'A',
                question_number TEXT NOT NULL,
                prompt_text TEXT NOT NULL,
                points {real_t} NOT NULL DEFAULT 5.0,
                question_type TEXT DEFAULT 'SELECT',
                answer_sql TEXT DEFAULT '',
                alt_answers_json TEXT DEFAULT '[]',
                rubric_json TEXT DEFAULT '{{}}',
                explanation TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS submissions (
                id {pk},
                exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
                student_name TEXT NOT NULL,
                student_id TEXT DEFAULT '',
                exam_set TEXT NOT NULL DEFAULT 'A',
                set_auto_detected INTEGER DEFAULT 0,
                set_detection_note TEXT DEFAULT '',
                total_score {real_t} DEFAULT 0.0,
                max_score {real_t} DEFAULT 0.0,
                percentage {real_t} DEFAULT 0.0,
                passed INTEGER DEFAULT 0,
                page_count INTEGER DEFAULT 0,
                grading_engine TEXT DEFAULT 'hybrid',
                notes TEXT DEFAULT '',
                scanned_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS booklet_pages (
                id {pk},
                submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                image_path TEXT NOT NULL,
                ocr_text TEXT DEFAULT '',
                rotation INTEGER DEFAULT 0,
                thumb_data TEXT DEFAULT ''
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS student_answers (
                id {pk},
                submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
                extracted_sql TEXT DEFAULT '',
                source_pages TEXT DEFAULT '',
                score {real_t} DEFAULT 0.0,
                status TEXT DEFAULT 'pending',
                syntax_valid INTEGER DEFAULT 1,
                execution_match INTEGER,
                feedback TEXT DEFAULT '',
                manual_override INTEGER DEFAULT 0
            )
            """,
        ]

        with self._session() as s:
            for st in stmts:
                s.execute(st)
            for k, v in DEFAULT_SETTINGS.items():
                if self.is_postgres:
                    s.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                        (k, str(v)),
                    )
                else:
                    s.execute(
                        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                        (k, str(v)),
                    )

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, str]:
        with self._session() as s:
            rows = s.fetchall("SELECT key, value FROM settings")
        data = dict(DEFAULT_SETTINGS)
        for r in rows:
            data[r["key"]] = r["value"]
        # Environment GEMINI_API_KEY overrides blank DB key (great for Vercel Env Vars!)
        if not (data.get("gemini_api_key") or "").strip() and os.environ.get("GEMINI_API_KEY"):
            data["gemini_api_key"] = os.environ["GEMINI_API_KEY"].strip()
        return data

    def get_setting(self, key: str, default: str = "") -> str:
        return self.get_settings().get(key, default)

    def set_setting(self, key: str, value: str) -> None:
        self.update_settings({key: value})

    def update_settings(self, updates: dict[str, Any]) -> None:
        with self._session() as s:
            for k, v in updates.items():
                s.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (k, str(v)),
                )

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
        name = name.strip()
        if not name:
            raise ValueError("Class name cannot be empty.")
        created_at = _now_iso()
        with self._session() as s:
            class_id = s.insert_returning_id(
                """
                INSERT INTO classes (name, section, term, instructor, description, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, section.strip(), term.strip(), instructor.strip(), description.strip(), created_at),
            )
        return ClassRoom(
            id=class_id,
            name=name,
            section=section.strip(),
            term=term.strip(),
            instructor=instructor.strip(),
            description=description.strip(),
            created_at=created_at,
        )

    def list_classes(self) -> list[ClassRoom]:
        with self._session() as s:
            rows = s.fetchall(
                """
                SELECT
                    c.*,
                    (SELECT COUNT(*) FROM exams e WHERE e.class_id = c.id) AS exam_count,
                    (SELECT COUNT(*) FROM submissions s
                     JOIN exams e ON s.exam_id = e.id
                     WHERE e.class_id = c.id) AS submission_count,
                    (SELECT AVG(s.percentage) FROM submissions s
                     JOIN exams e ON s.exam_id = e.id
                     WHERE e.class_id = c.id) AS avg_percentage
                FROM classes c
                ORDER BY c.id DESC
                """
            )
        return [self._row_to_class(r) for r in rows]

    def get_class(self, class_id: int) -> ClassRoom | None:
        with self._session() as s:
            r = s.fetchone(
                """
                SELECT
                    c.*,
                    (SELECT COUNT(*) FROM exams e WHERE e.class_id = c.id) AS exam_count,
                    (SELECT COUNT(*) FROM submissions s
                     JOIN exams e ON s.exam_id = e.id
                     WHERE e.class_id = c.id) AS submission_count,
                    (SELECT AVG(s.percentage) FROM submissions s
                     JOIN exams e ON s.exam_id = e.id
                     WHERE e.class_id = c.id) AS avg_percentage
                FROM classes c
                WHERE c.id = ?
                """,
                (class_id,),
            )
        return self._row_to_class(r) if r else None

    @staticmethod
    def _row_to_class(r: dict[str, Any]) -> ClassRoom:
        return ClassRoom(
            id=int(r["id"]),
            name=r["name"],
            section=r["section"] or "",
            term=r["term"] or "",
            instructor=r["instructor"] or "",
            description=r["description"] or "",
            created_at=r["created_at"],
            exam_count=int(r["exam_count"] or 0),
            submission_count=int(r["submission_count"] or 0),
            avg_percentage=(
                round(float(r["avg_percentage"]), 1)
                if r["avg_percentage"] is not None
                else None
            ),
        )

    def delete_class(self, class_id: int) -> list[str]:
        file_paths: list[str] = []
        with self._session() as s:
            exam_rows = s.fetchall(
                "SELECT id, problem_files_json, set_problem_files_json FROM exams WHERE class_id = ?",
                (class_id,),
            )
            for er in exam_rows:
                file_paths.extend(_safe_json_loads(er["problem_files_json"], []))
                sp = _safe_json_loads(er["set_problem_files_json"], {})
                if isinstance(sp, dict):
                    for flist in sp.values():
                        file_paths.extend(flist or [])
            page_rows = s.fetchall(
                """
                SELECT bp.image_path
                FROM booklet_pages bp
                JOIN submissions s ON bp.submission_id = s.id
                JOIN exams e ON s.exam_id = e.id
                WHERE e.class_id = ?
                """,
                (class_id,),
            )
            for pr in page_rows:
                if pr["image_path"]:
                    file_paths.append(pr["image_path"])
            s.execute("DELETE FROM classes WHERE id = ?", (class_id,))
        return list(dict.fromkeys(file_paths))

    # ------------------------------------------------------------------
    # Exams
    # ------------------------------------------------------------------
    def create_exam(
        self,
        class_id: int,
        title: str,
        set_count: int = 1,
        problem_files: list[str] | None = None,
        set_problem_files: dict[str, list[str]] | None = None,
        raw_extracted_text: str = "",
        schema_description: str = "",
        schema_sql: str = "",
        seed_sql: str = "",
    ) -> Exam:
        title = title.strip() or "MySQL Laboratory Exam"
        set_count = max(1, min(26, int(set_count or 1)))
        files = list(problem_files or [])
        sp_files = dict(set_problem_files or {})
        if files and not sp_files:
            sp_files = {"A": list(files)}
        created_at = _now_iso()
        with self._session() as s:
            exam_id = s.insert_returning_id(
                """
                INSERT INTO exams (
                    class_id, title, set_count, problem_files_json, set_problem_files_json,
                    raw_extracted_text, schema_description, schema_sql, seed_sql,
                    total_points, answer_key_generated, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0, ?)
                """,
                (
                    class_id, title, set_count, json.dumps(files), json.dumps(sp_files),
                    raw_extracted_text, schema_description, schema_sql, seed_sql, created_at,
                ),
            )
        return Exam(
            id=exam_id,
            class_id=class_id,
            title=title,
            set_count=set_count,
            problem_files=files,
            set_problem_files=sp_files,
            raw_extracted_text=raw_extracted_text,
            schema_description=schema_description,
            schema_sql=schema_sql,
            seed_sql=seed_sql,
            created_at=created_at,
        )

    def update_exam(self, exam: Exam) -> None:
        if exam.id is None:
            raise ValueError("Exam ID is required.")
        set_count = max(1, min(26, int(exam.set_count or 1)))
        flat_files: list[str] = []
        for flist in (exam.set_problem_files or {}).values():
            for fp in flist:
                if fp not in flat_files:
                    flat_files.append(fp)
        for fp in exam.problem_files or []:
            if fp not in flat_files:
                flat_files.append(fp)
        exam.problem_files = flat_files
        exam.set_count = set_count

        with self._session() as s:
            s.execute(
                """
                UPDATE exams
                SET title = ?,
                    set_count = ?,
                    problem_files_json = ?,
                    set_problem_files_json = ?,
                    raw_extracted_text = ?,
                    schema_description = ?,
                    schema_sql = ?,
                    seed_sql = ?,
                    total_points = ?,
                    answer_key_generated = ?
                WHERE id = ?
                """,
                (
                    exam.title, set_count, json.dumps(exam.problem_files),
                    json.dumps(exam.set_problem_files or {}), exam.raw_extracted_text,
                    exam.schema_description, exam.schema_sql, exam.seed_sql,
                    exam.total_points, 1 if exam.answer_key_generated else 0, exam.id,
                ),
            )

    def list_exams(self, class_id: int) -> list[Exam]:
        with self._session() as s:
            rows = s.fetchall(
                """
                SELECT
                    e.*,
                    (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) AS question_count,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id = e.id) AS submission_count
                FROM exams e
                WHERE e.class_id = ?
                ORDER BY e.id DESC
                """,
                (class_id,),
            )
        return [self._row_to_exam(r) for r in rows]

    def get_exam(self, exam_id: int) -> Exam | None:
        with self._session() as s:
            r = s.fetchone(
                """
                SELECT
                    e.*,
                    (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) AS question_count,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id = e.id) AS submission_count
                FROM exams e
                WHERE e.id = ?
                """,
                (exam_id,),
            )
        return self._row_to_exam(r) if r else None

    def delete_exam(self, exam_id: int) -> list[str]:
        file_paths: list[str] = []
        with self._session() as s:
            er = s.fetchone(
                "SELECT problem_files_json, set_problem_files_json FROM exams WHERE id = ?",
                (exam_id,),
            )
            if er:
                file_paths.extend(_safe_json_loads(er["problem_files_json"], []))
                sp = _safe_json_loads(er["set_problem_files_json"], {})
                if isinstance(sp, dict):
                    for flist in sp.values():
                        file_paths.extend(flist or [])
            page_rows = s.fetchall(
                """
                SELECT bp.image_path FROM booklet_pages bp
                JOIN submissions s ON bp.submission_id = s.id
                WHERE s.exam_id = ?
                """,
                (exam_id,),
            )
            for pr in page_rows:
                if pr["image_path"]:
                    file_paths.append(pr["image_path"])
            s.execute("DELETE FROM exams WHERE id = ?", (exam_id,))
        return list(dict.fromkeys(file_paths))

    @staticmethod
    def _row_to_exam(r: dict[str, Any]) -> Exam:
        prob_files = _safe_json_loads(r["problem_files_json"], [])
        set_files = _safe_json_loads(r["set_problem_files_json"], {})
        if not isinstance(set_files, dict):
            set_files = {}
        if prob_files and not set_files:
            set_files = {"A": list(prob_files)}
        return Exam(
            id=int(r["id"]),
            class_id=int(r["class_id"]),
            title=r["title"],
            set_count=max(1, int(r["set_count"] or 1)),
            problem_files=prob_files,
            set_problem_files=set_files,
            raw_extracted_text=r["raw_extracted_text"] or "",
            schema_description=r["schema_description"] or "",
            schema_sql=r["schema_sql"] or "",
            seed_sql=r["seed_sql"] or "",
            total_points=float(r["total_points"] or 0.0),
            answer_key_generated=bool(r["answer_key_generated"]),
            created_at=r["created_at"],
            question_count=int(r["question_count"] or 0),
            submission_count=int(r["submission_count"] or 0),
        )

    # ------------------------------------------------------------------
    # Questions & Reordering
    # ------------------------------------------------------------------
    def replace_questions(
        self,
        exam_id: int,
        questions: list[Question],
        set_label: str | None = None,
    ) -> list[Question]:
        with self._session() as s:
            if set_label is not None:
                lbl = set_label.strip().upper() or "A"
                s.execute("DELETE FROM questions WHERE exam_id = ? AND set_label = ?", (exam_id, lbl))
            else:
                s.execute("DELETE FROM questions WHERE exam_id = ?", (exam_id,))

            saved: list[Question] = []
            for idx, q in enumerate(questions):
                q_set = (set_label or q.set_label or "A").strip().upper()
                pts = max(0.5, float(q.points))
                qid = s.insert_returning_id(
                    """
                    INSERT INTO questions (
                        exam_id, set_label, question_number, prompt_text, points,
                        question_type, answer_sql, alt_answers_json,
                        rubric_json, explanation, sort_order
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exam_id, q_set, str(q.question_number or idx + 1),
                        q.prompt_text.strip(), pts, q.question_type or "SELECT",
                        q.answer_sql.strip(), json.dumps(q.alt_answers),
                        json.dumps(q.rubric), q.explanation.strip(), idx,
                    ),
                )
                saved.append(
                    Question(
                        id=qid, exam_id=exam_id, set_label=q_set,
                        question_number=str(q.question_number or idx + 1),
                        prompt_text=q.prompt_text.strip(), points=pts,
                        question_type=q.question_type or "SELECT",
                        answer_sql=q.answer_sql.strip(), alt_answers=list(q.alt_answers),
                        rubric=dict(q.rubric), explanation=q.explanation.strip(), sort_order=idx,
                    )
                )
            self._recompute_exam_totals(s, exam_id)
        return saved

    def add_question(self, question: Question, insert_at: int | None = None) -> Question:
        q_set = (question.set_label or "A").strip().upper()
        with self._session() as s:
            existing_rows = s.fetchall(
                "SELECT id FROM questions WHERE exam_id = ? AND set_label = ? ORDER BY sort_order ASC, id ASC",
                (question.exam_id, q_set),
            )
            existing_ids = [int(r["id"]) for r in existing_rows]
            pos = len(existing_ids) if (insert_at is None or insert_at >= len(existing_ids)) else max(0, int(insert_at))

            new_id = s.insert_returning_id(
                """
                INSERT INTO questions (
                    exam_id, set_label, question_number, prompt_text, points,
                    question_type, answer_sql, alt_answers_json,
                    rubric_json, explanation, sort_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    question.exam_id, q_set, str(question.question_number or pos + 1),
                    question.prompt_text.strip(), max(0.5, float(question.points)),
                    question.question_type or "SELECT", question.answer_sql.strip(),
                    json.dumps(question.alt_answers), json.dumps(question.rubric),
                    question.explanation.strip(), pos,
                ),
            )
            ordered = list(existing_ids)
            ordered.insert(pos, new_id)
            for idx, qid in enumerate(ordered):
                s.execute("UPDATE questions SET sort_order = ? WHERE id = ?", (idx, qid))
            question.id = new_id
            question.set_label = q_set
            question.sort_order = pos
            self._recompute_exam_totals(s, question.exam_id)
        return question

    def reorder_questions(self, exam_id: int, set_label: str, ordered_question_ids: list[int]) -> None:
        q_set = (set_label or "A").strip().upper()
        with self._session() as s:
            for idx, qid in enumerate(ordered_question_ids):
                s.execute(
                    "UPDATE questions SET sort_order = ? WHERE id = ? AND exam_id = ? AND set_label = ?",
                    (idx, int(qid), exam_id, q_set),
                )

    def update_question(self, question: Question) -> None:
        if question.id is None:
            raise ValueError("Question ID is required.")
        with self._session() as s:
            s.execute(
                """
                UPDATE questions
                SET set_label = ?, question_number = ?, prompt_text = ?, points = ?,
                    question_type = ?, answer_sql = ?, alt_answers_json = ?,
                    rubric_json = ?, explanation = ?
                WHERE id = ?
                """,
                (
                    (question.set_label or "A").strip().upper(), str(question.question_number),
                    question.prompt_text.strip(), max(0.5, float(question.points)),
                    question.question_type or "SELECT", question.answer_sql.strip(),
                    json.dumps(question.alt_answers), json.dumps(question.rubric),
                    question.explanation.strip(), question.id,
                ),
            )
            self._recompute_exam_totals(s, question.exam_id)

    def delete_question(self, question_id: int, exam_id: int) -> None:
        with self._session() as s:
            s.execute("DELETE FROM questions WHERE id = ?", (question_id,))
            self._recompute_exam_totals(s, exam_id)

    def list_questions(self, exam_id: int, set_label: str | None = None) -> list[Question]:
        with self._session() as s:
            if set_label is not None:
                rows = s.fetchall(
                    "SELECT * FROM questions WHERE exam_id = ? AND set_label = ? ORDER BY sort_order ASC, id ASC",
                    (exam_id, set_label.strip().upper()),
                )
            else:
                rows = s.fetchall(
                    "SELECT * FROM questions WHERE exam_id = ? ORDER BY set_label ASC, sort_order ASC, id ASC",
                    (exam_id,),
                )
        return [
            Question(
                id=int(r["id"]),
                exam_id=int(r["exam_id"]),
                set_label=(r["set_label"] or "A").strip().upper(),
                question_number=r["question_number"],
                prompt_text=r["prompt_text"],
                points=float(r["points"]),
                question_type=r["question_type"] or "SELECT",
                answer_sql=r["answer_sql"] or "",
                alt_answers=_safe_json_loads(r["alt_answers_json"], []),
                rubric=_safe_json_loads(r["rubric_json"], {}),
                explanation=r["explanation"] or "",
                sort_order=int(r["sort_order"] or 0),
            )
            for r in rows
        ]

    def get_set_stats(self, exam_id: int) -> dict[str, dict[str, Any]]:
        with self._session() as s:
            rows = s.fetchall(
                """
                SELECT
                    set_label,
                    COUNT(*) AS q_count,
                    COALESCE(SUM(points), 0.0) AS total_pts,
                    SUM(CASE WHEN TRIM(answer_sql) != '' THEN 1 ELSE 0 END) AS keyed_count
                FROM questions
                WHERE exam_id = ?
                GROUP BY set_label
                ORDER BY set_label ASC
                """,
                (exam_id,),
            )
        return {
            (r["set_label"] or "A").upper(): {
                "count": int(r["q_count"] or 0),
                "points": float(r["total_pts"] or 0.0),
                "keyed": int(r["keyed_count"] or 0),
            }
            for r in rows
        }

    @staticmethod
    def _recompute_exam_totals(s: _UnifiedSession, exam_id: int) -> None:
        rows = s.fetchall(
            """
            SELECT
                set_label,
                COALESCE(SUM(points), 0.0) AS set_pts,
                SUM(CASE WHEN TRIM(answer_sql) != '' THEN 1 ELSE 0 END) AS keyed_cnt
            FROM questions
            WHERE exam_id = ?
            GROUP BY set_label
            ORDER BY set_label ASC
            """,
            (exam_id,),
        )
        if rows:
            total_pts = float(rows[0]["set_pts"] or 0.0)
            has_key = 1 if any((r["keyed_cnt"] or 0) > 0 for r in rows) else 0
        else:
            total_pts = 0.0
            has_key = 0
        s.execute(
            "UPDATE exams SET total_points = ?, answer_key_generated = ? WHERE id = ?",
            (total_pts, has_key, exam_id),
        )

    # ------------------------------------------------------------------
    # Submissions, Pages & Answers
    # ------------------------------------------------------------------
    def save_submission(
        self,
        submission: Submission,
        pages: list[BookletPage],
        answers: list[StudentAnswer],
    ) -> Submission:
        scanned_at = submission.scanned_at or _now_iso()
        exam_set = (submission.exam_set or "A").strip().upper()
        with self._session() as s:
            if submission.id is None:
                submission.id = s.insert_returning_id(
                    """
                    INSERT INTO submissions (
                        exam_id, student_name, student_id, exam_set,
                        set_auto_detected, set_detection_note,
                        total_score, max_score, percentage, passed,
                        page_count, grading_engine, notes, scanned_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        submission.exam_id, submission.student_name.strip() or "Unnamed Student",
                        submission.student_id.strip(), exam_set,
                        1 if submission.set_auto_detected else 0, submission.set_detection_note,
                        round(float(submission.total_score), 2), round(float(submission.max_score), 2),
                        round(float(submission.percentage), 2), 1 if submission.passed else 0,
                        len(pages), submission.grading_engine, submission.notes, scanned_at,
                    ),
                )
            else:
                s.execute(
                    """
                    UPDATE submissions
                    SET student_name = ?, student_id = ?, exam_set = ?,
                        set_auto_detected = ?, set_detection_note = ?,
                        total_score = ?, max_score = ?, percentage = ?, passed = ?,
                        page_count = ?, grading_engine = ?, notes = ?, scanned_at = ?
                    WHERE id = ?
                    """,
                    (
                        submission.student_name.strip() or "Unnamed Student",
                        submission.student_id.strip(), exam_set,
                        1 if submission.set_auto_detected else 0, submission.set_detection_note,
                        round(float(submission.total_score), 2), round(float(submission.max_score), 2),
                        round(float(submission.percentage), 2), 1 if submission.passed else 0,
                        len(pages), submission.grading_engine, submission.notes, scanned_at, submission.id,
                    ),
                )
                s.execute("DELETE FROM booklet_pages WHERE submission_id = ?", (submission.id,))
                s.execute("DELETE FROM student_answers WHERE submission_id = ?", (submission.id,))

            saved_pages: list[BookletPage] = []
            for idx, p in enumerate(pages, start=1):
                pid = s.insert_returning_id(
                    """
                    INSERT INTO booklet_pages (submission_id, page_number, image_path, ocr_text, rotation, thumb_data)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (submission.id, idx, p.image_path, p.ocr_text, p.rotation, p.thumb_data),
                )
                saved_pages.append(
                    BookletPage(
                        id=pid, submission_id=submission.id, page_number=idx,
                        image_path=p.image_path, ocr_text=p.ocr_text,
                        rotation=p.rotation, thumb_data=p.thumb_data,
                    )
                )

            saved_answers: list[StudentAnswer] = []
            for ans in answers:
                exec_val = None if ans.execution_match is None else (1 if ans.execution_match else 0)
                aid = s.insert_returning_id(
                    """
                    INSERT INTO student_answers (
                        submission_id, question_id, extracted_sql, source_pages,
                        score, status, syntax_valid, execution_match, feedback, manual_override
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        submission.id, ans.question_id, ans.extracted_sql, ans.source_pages,
                        round(float(ans.score), 2), ans.status, 1 if ans.syntax_valid else 0,
                        exec_val, ans.feedback, 1 if ans.manual_override else 0,
                    ),
                )
                ans.id = aid
                ans.submission_id = submission.id
                saved_answers.append(ans)

            submission.exam_set = exam_set
            submission.page_count = len(saved_pages)
            submission.scanned_at = scanned_at
            submission.pages = saved_pages
            submission.answers = saved_answers
        return submission

    def update_student_answer(
        self,
        answer_id: int,
        submission_id: int,
        score: float,
        extracted_sql: str,
        feedback: str,
        status: str,
        passing_threshold: float,
        manual_override: bool = True,
        syntax_valid: bool | None = None,
        execution_match: bool | None = None,
        update_exec_match: bool = False,
        source_pages: str | None = None,
    ) -> Submission | None:
        with self._session() as s:
            sets = [
                "score = ?",
                "extracted_sql = ?",
                "feedback = ?",
                "status = ?",
                "manual_override = ?",
            ]
            params: list[Any] = [
                round(float(score), 2),
                extracted_sql,
                feedback,
                status,
                1 if manual_override else 0,
            ]
            if syntax_valid is not None:
                sets.append("syntax_valid = ?")
                params.append(1 if syntax_valid else 0)
            if update_exec_match:
                sets.append("execution_match = ?")
                params.append(None if execution_match is None else (1 if execution_match else 0))
            if source_pages is not None:
                sets.append("source_pages = ?")
                params.append(source_pages)
            params.append(answer_id)
            s.execute(f"UPDATE student_answers SET {', '.join(sets)} WHERE id = ?", params)
            totals = s.fetchone(
                """
                SELECT
                    COALESCE(SUM(sa.score), 0.0) AS total_score,
                    COALESCE(SUM(q.points), 0.0) AS max_score
                FROM student_answers sa
                JOIN questions q ON sa.question_id = q.id
                WHERE sa.submission_id = ?
                """,
                (submission_id,),
            )
            total_score = round(float((totals or {}).get("total_score") or 0.0), 2)
            max_score = round(float((totals or {}).get("max_score") or 0.0), 2)
            pct = round((total_score / max_score * 100.0) if max_score > 0 else 0.0, 2)
            passed = 1 if pct >= passing_threshold else 0
            s.execute(
                "UPDATE submissions SET total_score = ?, max_score = ?, percentage = ?, passed = ? WHERE id = ?",
                (total_score, max_score, pct, passed, submission_id),
            )
        return self.get_submission(submission_id)

    def list_submissions(
        self,
        exam_id: int,
        include_details: bool = True,
        exam_set: str | None = None,
    ) -> list[Submission]:
        with self._session() as s:
            if exam_set and exam_set.upper() != "ALL":
                rows = s.fetchall(
                    "SELECT * FROM submissions WHERE exam_id = ? AND exam_set = ? ORDER BY total_score DESC, id DESC",
                    (exam_id, exam_set.upper()),
                )
            else:
                rows = s.fetchall(
                    "SELECT * FROM submissions WHERE exam_id = ? ORDER BY total_score DESC, id DESC",
                    (exam_id,),
                )
        results: list[Submission] = []
        for r in rows:
            sub = self._row_to_submission(r)
            if include_details and sub.id is not None:
                sub.pages = self._get_pages(sub.id)
                sub.answers = self._get_answers(sub.id)
            results.append(sub)
        return results

    def get_submission(self, submission_id: int) -> Submission | None:
        with self._session() as s:
            r = s.fetchone("SELECT * FROM submissions WHERE id = ?", (submission_id,))
        if not r:
            return None
        sub = self._row_to_submission(r)
        sub.pages = self._get_pages(submission_id)
        sub.answers = self._get_answers(submission_id)
        return sub

    def update_submission_student(
        self,
        submission_id: int,
        student_name: str,
        student_id: str | None = None,
    ) -> Submission | None:
        clean_name = (student_name or "").strip()
        if not clean_name:
            raise ValueError("Student name cannot be empty.")
        with self._session() as s:
            existing = s.fetchone("SELECT id, student_id FROM submissions WHERE id = ?", (submission_id,))
            if not existing:
                return None
            final_id = existing["student_id"] if student_id is None else student_id.strip()
            s.execute(
                "UPDATE submissions SET student_name = ?, student_id = ? WHERE id = ?",
                (clean_name, final_id, submission_id),
            )
        return self.get_submission(submission_id)

    def delete_submission(self, submission_id: int) -> list[str]:
        paths: list[str] = []
        with self._session() as s:
            rows = s.fetchall("SELECT image_path FROM booklet_pages WHERE submission_id = ?", (submission_id,))
            for r in rows:
                if r["image_path"]:
                    paths.append(r["image_path"])
            s.execute("DELETE FROM submissions WHERE id = ?", (submission_id,))
        return paths

    def _get_pages(self, submission_id: int) -> list[BookletPage]:
        with self._session() as s:
            rows = s.fetchall(
                "SELECT * FROM booklet_pages WHERE submission_id = ? ORDER BY page_number ASC",
                (submission_id,),
            )
        return [
            BookletPage(
                id=int(r["id"]),
                submission_id=int(r["submission_id"]),
                page_number=int(r["page_number"]),
                image_path=r["image_path"] or "",
                ocr_text=r["ocr_text"] or "",
                rotation=int(r["rotation"] or 0),
                thumb_data=r.get("thumb_data") or "",
            )
            for r in rows
        ]

    def _get_answers(self, submission_id: int) -> list[StudentAnswer]:
        with self._session() as s:
            rows = s.fetchall(
                """
                SELECT sa.*, q.question_number, q.points AS max_points, q.sort_order
                FROM student_answers sa
                JOIN questions q ON sa.question_id = q.id
                WHERE sa.submission_id = ?
                ORDER BY q.sort_order ASC, q.id ASC
                """,
                (submission_id,),
            )
        return [
            StudentAnswer(
                id=int(r["id"]),
                submission_id=int(r["submission_id"]),
                question_id=int(r["question_id"]),
                question_number=r["question_number"],
                max_points=float(r["max_points"]),
                extracted_sql=r["extracted_sql"] or "",
                source_pages=r["source_pages"] or "",
                score=float(r["score"]),
                status=r["status"] or "pending",
                syntax_valid=bool(r["syntax_valid"]),
                execution_match=(
                    None if r["execution_match"] is None else bool(r["execution_match"])
                ),
                feedback=r["feedback"] or "",
                manual_override=bool(r["manual_override"]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_submission(r: dict[str, Any]) -> Submission:
        return Submission(
            id=int(r["id"]),
            exam_id=int(r["exam_id"]),
            student_name=r["student_name"],
            student_id=r["student_id"] or "",
            exam_set=(r["exam_set"] or "A").strip().upper(),
            set_auto_detected=bool(r["set_auto_detected"]),
            set_detection_note=r["set_detection_note"] or "",
            total_score=float(r["total_score"] or 0.0),
            max_score=float(r["max_score"] or 0.0),
            percentage=float(r["percentage"] or 0.0),
            passed=bool(r["passed"]),
            page_count=int(r["page_count"] or 0),
            grading_engine=r["grading_engine"] or "hybrid",
            notes=r["notes"] or "",
            scanned_at=r["scanned_at"],
        )
