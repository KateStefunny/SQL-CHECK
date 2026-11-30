"""Gemini Vision multimodal engine for problem extraction, answer key generation,
multi-page handwritten booklet OCR, and semantic MySQL grading."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from core.config import AVAILABLE_GEMINI_MODELS
from core.models import Question


def _extract_json_payload(text: str) -> dict[str, Any]:
    """Robustly parse JSON from an LLM response (handling markdown fences)."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Empty response from Gemini API.")

    # Strip ```json ... ``` fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, flags=re.DOTALL)
    if fence:
        raw = fence.group(1).strip()
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            raw = raw[start : end + 1]

    return json.loads(raw)


class GeminiEngine:
    """Wrapper around the official google-genai SDK with fast ThinkingLevel and cross-model failover."""

    def __init__(self, api_key: str, model: str = "gemini-3.1-flash-lite") -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-3.1-flash-lite").strip()
        self.last_model_used: str = self.model

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _make_client(self, timeout_ms: int = 30000):
        from google import genai
        from google.genai import types

        http_kwargs: dict[str, Any] = {"timeout": timeout_ms}
        if hasattr(types, "HttpRetryOptions"):
            http_kwargs["retry_options"] = types.HttpRetryOptions(attempts=1)
        return genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(**http_kwargs),
        )

    def _candidate_models(self) -> list[str]:
        ordered = [self.model]
        for m in AVAILABLE_GEMINI_MODELS:
            if m not in ordered:
                ordered.append(m)
        return ordered

    @staticmethod
    def _is_failover_error(exc: Exception) -> bool:
        msg = str(exc).upper()
        return any(
            k in msg
            for k in (
                "503", "UNAVAILABLE", "OVERLOADED", "HIGH DEMAND",
                "500", "INTERNAL", "DEADLINE", "TIMEOUT", "TIMED OUT",
                "429", "RESOURCE_EXHAUSTED", "QUOTA",
                "404", "NOT_FOUND", "DEPRECATED", "NOT SUPPORTED",
            )
        )

    def test_connection(self) -> tuple[bool, str]:
        """Verify that the Gemini API key works, automatically falling over if primary is busy."""
        if not self.is_configured:
            return False, "Please paste your Gemini API key first."
        client = self._make_client(timeout_ms=15000)
        last_err: Exception | None = None
        for idx, mdl in enumerate(self._candidate_models()):
            try:
                resp = client.models.generate_content(model=mdl, contents="Reply with OK")
                txt = (resp.text or "").strip()
                self.last_model_used = mdl
                if idx == 0:
                    return True, f"Connected! {mdl} replied: {txt[:30]}"
                return True, f"Primary {self.model} was busy; connected via {mdl}: {txt[:30]}"
            except Exception as exc:
                last_err = exc
                if not self._is_failover_error(exc):
                    break
        return False, f"Gemini error ({self.model}): {last_err}"

    @staticmethod
    def _thinking_config_for(model_name: str, fast: bool = True):
        from google.genai import types

        if not hasattr(types, "ThinkingConfig") or not hasattr(types, "ThinkingLevel"):
            return None
        low = model_name.lower()
        if fast and "lite" in low:
            return types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
        if fast and "flash" in low:
            return types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
        return None

    def _generate_json(
        self,
        prompt: str,
        media_parts: list[tuple[str, bytes]] | None = None,
        fast: bool = True,
        prefer_non_lite: bool = False,
    ) -> dict[str, Any]:
        if not self.is_configured:
            raise RuntimeError("Gemini API key is not configured.")

        from google.genai import types

        client = self._make_client(timeout_ms=32000)
        contents: list[Any] = [prompt]
        for mime_type, data in media_parts or []:
            contents.append(types.Part.from_bytes(data=data, mime_type=mime_type))

        models = self._candidate_models()
        if prefer_non_lite:
            non_lite = [m for m in models if "lite" not in m.lower()]
            lite = [m for m in models if "lite" in m.lower()]
            models = non_lite + lite

        last_err: Exception | None = None
        for mdl in models:
            tc = self._thinking_config_for(mdl, fast=fast)
            cfg_kwargs: dict[str, Any] = {
                "response_mime_type": "application/json",
                "temperature": 0.1,
            }
            if tc is not None:
                cfg_kwargs["thinking_config"] = tc
            try:
                response = client.models.generate_content(
                    model=mdl,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                self.last_model_used = mdl
                return _extract_json_payload(response.text or "")
            except Exception as exc:
                # If a model rejects thinking_config, retry once immediately without it
                if "INVALID_ARGUMENT" in str(exc).upper() and "thinking_config" in cfg_kwargs:
                    try:
                        cfg_kwargs.pop("thinking_config", None)
                        response = client.models.generate_content(
                            model=mdl,
                            contents=contents,
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        )
                        self.last_model_used = mdl
                        return _extract_json_payload(response.text or "")
                    except Exception as exc2:
                        exc = exc2
                last_err = exc
                if self._is_failover_error(exc):
                    continue
                raise
        raise RuntimeError(f"All Gemini models unavailable. Last error: {last_err}")

    # ------------------------------------------------------------------
    # 1. Extract exam title, schema, questions & point values from uploaded problem
    # ------------------------------------------------------------------
    def extract_problem(
        self,
        extracted_text: str,
        media_parts: list[tuple[str, bytes]],
    ) -> dict[str, Any]:
        prompt = f"""You are an expert Database Systems / MySQL professor assistant.
Analyze the attached exam problem document/image(s) and extracted text below.

TASK:
1. Identify the exam title.
2. Extract the complete database schema description (all tables, columns, data types, primary/foreign keys, and any sample data shown in tables or ERD diagrams).
3. If the problem describes tables/columns, also synthesize valid executable MySQL `CREATE TABLE` DDL (`schema_sql`) and realistic sample `INSERT INTO` rows (`seed_sql`, 4-6 rows per table) that satisfy all questions so queries can be tested in a sandbox.
4. Extract EVERY single question across ALL sections/parts (e.g. DQL, DML, DDL, Part A, Part B) in exact order, along with its question number and point value (number of points).
   - If the exam has multiple sections whose numbering restarts at 1 (such as DQL 1-10 and DML 1-10), prefix the question_number with the section name (e.g., "DQL-1", ..., "DQL-10", "DML-1", ..., "DML-10") so every question has a unique number.
   - Use explicit per-question points like "(3 points)" or section-level rules like "Each question is worth 2 points". If a question does not specify points, infer from section total or default to 5.

Return strictly valid JSON with this schema:
{{
  "exam_title": "string",
  "schema_description": "clear text summary of tables and columns",
  "schema_sql": "MySQL CREATE TABLE statements separated by semicolons",
  "seed_sql": "MySQL INSERT INTO statements separated by semicolons",
  "questions": [
    {{
      "question_number": "1",
      "prompt_text": "exact full question text without the points tag",
      "points": 5,
      "question_type": "SELECT | JOIN | AGGREGATE | SUBQUERY | DDL/CREATE | DDL/ALTER | DDL/DROP | DML/INSERT | DML/UPDATE | DML/DELETE | VIEW"
    }}
  ]
}}

Extracted raw text from file (may be partial or empty for scanned images):
\"\"\"
{extracted_text[:12000]}
\"\"\"
"""
        return self._generate_json(prompt, media_parts=media_parts)

    # ------------------------------------------------------------------
    # 2. Generate MySQL Answer Key + Rubrics + Test Schema
    # ------------------------------------------------------------------
    def generate_answer_key(
        self,
        exam_title: str,
        schema_description: str,
        existing_schema_sql: str,
        questions: list[Question],
        media_parts: list[tuple[str, bytes]] | None = None,
    ) -> dict[str, Any]:
        q_list = [
            {
                "question_number": q.question_number,
                "prompt_text": q.prompt_text,
                "points": q.points,
                "question_type": q.question_type,
            }
            for q in questions
        ]
        prompt = f"""You are a senior MySQL Database instructor generating the official answer key for a laboratory examination.

Exam Title: {exam_title}
Database Schema Description:
{schema_description or "(Infer reasonable MySQL table/column names consistently across all questions.)"}

Existing Schema DDL (if any):
{existing_schema_sql or "(None yet — please generate clean MySQL CREATE TABLE DDL and realistic INSERT seed data.)"}

Questions:
{json.dumps(q_list, indent=2)}

TASK:
For EVERY question:
1. Write the cleanest canonical MySQL statement (`answer_sql`) ending with a semicolon.
2. Provide 1-2 equivalent alternative valid MySQL statements (`alt_answers`) if applicable (e.g., different join/alias/comparison styles).
3. Provide a grading `rubric` object with:
   - `command`: main SQL command ("SELECT", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP")
   - `required_tables`: list of table names
   - `required_columns`: list of key column names or expressions
   - `required_clauses`: list of required SQL clauses (e.g., ["FROM", "WHERE", "GROUP BY", "ORDER BY", "JOIN"])
   - `key_concepts`: brief checklist of what earns partial credit
4. Provide a concise 1-sentence `explanation`.
5. Ensure `schema_sql` and `seed_sql` are valid standard MySQL (and compatible with SQLite testing where possible: avoid vendor-only triggers/stored procs unless required) so all SELECT/DML queries execute cleanly.

Return strictly valid JSON:
{{
  "schema_description": "refined schema description",
  "schema_sql": "CREATE TABLE ...;",
  "seed_sql": "INSERT INTO ...;",
  "answers": [
    {{
      "question_number": "1",
      "answer_sql": "SELECT ...;",
      "alt_answers": ["SELECT ...;"],
      "rubric": {{
        "command": "SELECT",
        "required_tables": ["students"],
        "required_columns": ["first_name", "last_name"],
        "required_clauses": ["FROM", "WHERE"],
        "key_concepts": ["Correct table", "Correct filter condition"]
      }},
      "explanation": "Brief explanation"
    }}
  ]
}}
"""
        return self._generate_json(prompt, media_parts=media_parts)

    # ------------------------------------------------------------------
    # 3. Fast Single-Pass Multi-Page Handwritten Booklet Scanner + Set Detection + Grading
    # ------------------------------------------------------------------
    def scan_multipage_booklet(
        self,
        page_media: list[tuple[str, bytes]],
        questions: list[Question],
        exam_title: str,
        schema_description: str,
        available_sets: list[str] | None = None,
        sets_questions: dict[str, list[Question]] | None = None,
        forced_set: str | None = None,
        include_grading: bool = True,
        ignore_table_names: bool = True,
        fast: bool = True,
    ) -> dict[str, Any]:
        def _compact_q(q: Question) -> dict[str, Any]:
            d: dict[str, Any] = {
                "question_number": q.question_number,
                "points": q.points,
            }
            if q.prompt_text.strip():
                d["prompt"] = q.prompt_text.strip()[:180]
            if q.answer_sql.strip():
                d["key"] = q.answer_sql.strip()
            return d

        first_q = questions[0].question_number if questions else "1"
        if sets_questions and len(sets_questions) > 1 and not forced_set:
            sets_info = {
                s_lbl: [_compact_q(q) for q in q_list]
                for s_lbl, q_list in sorted(sets_questions.items())
            }
            first_set = sorted(sets_questions.keys())[0]
            if sets_questions[first_set]:
                first_q = sets_questions[first_set][0].question_number
            set_block = (
                f"MULTI-SET EXAM ({', '.join(f'Set {s}' for s in sorted(sets_questions.keys()))}):\n"
                "Identify which set the student answered (check booklet header AND compare SQL literals/tables/functions against each set's keys).\n"
                f"Sets & Answer Keys:\n{json.dumps(sets_info, separators=(',', ':'))}"
            )
        else:
            q_list = [_compact_q(q) for q in questions]
            set_block = (
                f"Exam Set: Set {forced_set or (available_sets[0] if available_sets else 'A')}\n"
                f"Questions & Answer Keys:\n{json.dumps(q_list, separators=(',', ':'))}"
            )

        grade_rules = ""
        answer_schema = (
            f'{{"question_number":"{first_q}","extracted_sql":"exact handwritten SQL","source_pages":"Page 1"}}'
        )
        if include_grading:
            tbl_rule = (
                "- IGNORE TABLE NAME DIFFERENCES (e.g., `tblemployees` vs `employees`, `tbl_customers` vs `customers`, or ANY different table name): award FULL points regardless of the table name as long as the SQL logic, clauses, columns/expressions, filter values, and syntax are valid and match the answer key. Never deduct points or mention an incorrect table name.\n"
                if ignore_table_names
                else "- Check table names against the answer key and deduct partial credit if the wrong table is queried.\n"
            )
            grade_rules = (
                "\nGRADING RULES (score each answered item fairly against its `prompt`, `key`, and `points`):\n"
                "- Full points if semantically equivalent MySQL (ignore whitespace, case, valid alias/semicolon differences).\n"
                f"{tbl_rule}"
                "- 2 VALUES / MULTI-ROW INSERT RULE: For INSERT questions, ALWAYS accept 2 VALUES (either multi-row `INSERT INTO tbl (...) VALUES (...), (...);` OR two separate `INSERT INTO tbl (...) VALUES (...);` statements) and award FULL points as long as the MySQL INSERT syntax is valid (proper INTO/VALUES keywords, balanced quotes/parens, commas between tuples, matching column/value count), even if the student used different sample data values than the key.\n"
                "- Partial credit if command/columns/clauses are partly right; deduct for missing FROM/WHERE, wrong formula/function, wrong filter/values (when explicitly specified), invalid ORDER BY ... AND ..., or quoted column names.\n"
                "- Give concise 1-sentence `feedback` explaining any real logic or syntax deductions."
            )
            answer_schema = (
                f'{{"question_number":"{first_q}","extracted_sql":"exact handwritten SQL","source_pages":"Page 1",'
                '"score":5.0,"status":"exact|verified|partial|incorrect","syntax_valid":true,"feedback":"1-sentence feedback"}'
            )

        prompt = f"""Thorough OCR & MySQL exam booklet checker. Attached: {len(page_media)} page(s) in order (Page 1..{len(page_media)}) of ONE student's handwritten exam booklet ({exam_title}).

{set_block}

RULES:
1. Carefully inspect EVERY attached page top-to-bottom (even if handwriting is faint, slanted, sideways, or spans multiple lines). NEVER return an empty `answers` list if ANY handwritten SQL is visible on any page!
2. Read handwritten MySQL verbatim — preserve ALL real student SQL mistakes (wrong formula, missing FROM, `DESC AND`, quoted column names, typos). Never fix student SQL errors. If a student wrote 2 VALUES tuples or 2 INSERT statements for one item, include ALL of them in `extracted_sql`.
3. IMPORTANT: Set `question_number` to the EXACT `question_number` string from the list above (e.g., "{first_q}") — do NOT add extra "Q" or "." prefixes unless they appear in the list! Map section headings (DQL 1,2 / DML 1,2) to the matching `question_number`.
4. Stitch any query continuing across page breaks (`source_pages`: "Pages 1-2"). Ignore crossed-out drafts.
5. Include EVERY question that has ANY handwritten SQL on the pages; omit only genuinely blank items.{grade_rules}

Return strictly valid JSON only:
{{"student_name":"","student_id":"","detected_set":"{forced_set or (available_sets[0] if available_sets else 'A')}","set_detection_reason":"brief reason","answers":[{answer_schema}]}}"""
        return self._generate_json(prompt, media_parts=page_media, fast=fast, prefer_non_lite=not fast)

    # ------------------------------------------------------------------
    # 3b. Single-Item Close-Up Camera OCR & Grading
    # ------------------------------------------------------------------
    def scan_single_item(
        self,
        page_media: list[tuple[str, bytes]],
        question: Question,
        exam_title: str,
        schema_description: str,
        include_grading: bool = True,
        ignore_table_names: bool = True,
        fast: bool = True,
    ) -> dict[str, Any]:
        tbl_rule = (
            "- IGNORE TABLE NAME DIFFERENCES (e.g. `tblemployees` vs `employees` or any table name): award FULL points as long as logic and syntax match.\n"
            if ignore_table_names
            else "- Check that the table name matches the answer key.\n"
        )
        grade_block = ""
        out_schema = '{"extracted_sql":"exact handwritten MySQL","legibility_note":""}'
        if include_grading:
            grade_block = (
                "\nGRADING RULES:\n"
                f"- Max points: {question.points}\n"
                "- Award FULL points for semantically equivalent valid MySQL.\n"
                f"{tbl_rule}"
                "- 2 VALUES / MULTI-ROW INSERT RULE: For INSERT questions, ALWAYS accept 2 VALUES (multi-row `VALUES (...), (...)` OR two separate `INSERT INTO ... VALUES (...);` statements) with FULL points as long as the MySQL syntax is valid, even if sample data values differ from the key.\n"
                "- Give concise 1-sentence feedback."
            )
            out_schema = (
                '{"extracted_sql":"exact handwritten MySQL","legibility_note":"",'
                f'"score":{question.points},"status":"exact|verified|partial|incorrect","syntax_valid":true,"feedback":"1-sentence feedback"}}'
            )

        prompt = f"""Focused single-question handwritten MySQL OCR & grader for exam: {exam_title}.
Database Schema: {schema_description or "(See answer key)"}

TARGET QUESTION ONLY:
- Question Number: {question.question_number}
- Prompt: {question.prompt_text}
- Expected Answer Key: {question.answer_sql or "(None — check MySQL syntax and logic against prompt)"}
- Max Points: {question.points}

INSTRUCTIONS:
1. Extract ONLY the student's handwritten MySQL answer for Question {question.question_number} (or the main handwritten MySQL statement shown in this close-up photo if no number is visible).
2. Transcribe verbatim — do NOT fix real SQL mistakes. If the student wrote multi-row `VALUES (...), (...)` or 2 separate `INSERT` statements for this item, transcribe ALL of it into `extracted_sql`.
3. Read faint, tilted, or multi-line handwriting carefully. Ignore crossed-out drafts.{grade_block}

Return strictly valid JSON only:
{out_schema}"""
        return self._generate_json(prompt, media_parts=page_media, fast=fast, prefer_non_lite=not fast)

    # ------------------------------------------------------------------
    # 4. Semantic MySQL Partial-Credit Grading
    # ------------------------------------------------------------------
    def grade_answers_semantic(
        self,
        schema_description: str,
        items: list[dict[str, Any]],
        ignore_table_names: bool = True,
    ) -> dict[str, Any]:
        tbl_guideline = (
            "- IGNORE TABLE NAME DIFFERENCES: Do NOT deduct any points for different table names (e.g., `tblemployees` vs `employees`, `tbl_customers` vs `customers`, or any table name). Award FULL points as long as the SQL logic, clauses, columns/expressions, filter values, and syntax are valid and match the answer key. Never penalize or complain about table names.\n"
            if ignore_table_names
            else "- Verify that the student references the right table name(s) from the schema/answer key.\n"
        )
        prompt = f"""You are a fair, accurate MySQL professor grading a student's handwritten laboratory exam booklet.

Database Schema:
{schema_description or "(Infer from answer key)"}

Grading Guidelines:
- Award FULL points if the student's MySQL query is semantically equivalent to the answer key (even with different valid aliases, `INNER JOIN` vs `JOIN`, `!=` vs `<>`, whitespace/casing differences, or minor harmless semicolon omission unless DDL/syntax is broken).
{tbl_guideline}- 2 VALUES / MULTI-ROW INSERT RULE: For INSERT questions, ALWAYS accept 2 VALUES (either multi-row `INSERT INTO tbl (...) VALUES (...), (...);` OR two separate `INSERT INTO tbl (...) VALUES (...);` statements) and award FULL points as long as the MySQL INSERT syntax is valid (proper INTO/VALUES keywords, balanced quotes/parens, commas between tuples, matching column/value count), even if the student used different sample data values than the answer key.
- Award FAIR PARTIAL CREDIT proportional to the max points when the student gets the SQL command, columns, or partial clauses right but misses a condition, join, sorting, or has a minor syntax error.
- Award 0 points if blank or completely wrong SQL command/logic.
- Be slightly tolerant of obvious handwriting OCR artifacts (e.g. `O` vs `0` inside numbers, slight spacing in identifiers) while still grading actual MySQL errors accurately.
- Provide concise, constructive 1-2 sentence feedback explaining what was right and what was deducted.

Items to grade:
{json.dumps(items, indent=2)}

Return strictly valid JSON:
{{
  "grades": [
    {{
      "question_number": "1",
      "score": 4.5,
      "status": "exact | verified | partial | incorrect | blank",
      "syntax_valid": true,
      "feedback": "Concise explanation of score and any MySQL errors"
    }}
  ]
}}
"""
        return self._generate_json(prompt)
