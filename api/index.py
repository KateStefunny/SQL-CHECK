"""FastAPI ASGI application for SQLCheck Web (Vercel Serverless + Local Dev)."""
from __future__ import annotations

import json
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Ensure project root is on sys.path both locally and inside Vercel's /var/task runtime
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import APP_TITLE, APP_VERSION, AVAILABLE_GEMINI_MODELS, UPLOADS_DIR, ensure_directories
from core.database import Database
from core.exam_service import ExamService
from core.exporter import (
    export_summary_to_csv,
    export_summary_to_excel,
    export_summary_to_html,
)
from core.gemini_engine import GeminiEngine
from core.models import Question
from core.sample_data import load_demo_workspace

ensure_directories()

app = FastAPI(title=APP_TITLE, version=APP_VERSION)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_service_singleton: ExamService | None = None


def get_service() -> ExamService:
    global _service_singleton
    if _service_singleton is None:
        _service_singleton = ExamService(Database())
    return _service_singleton


def set_service_for_tests(svc: ExamService) -> None:
    global _service_singleton
    _service_singleton = svc


# ------------------------------------------------------------------
# Request Schemas
# ------------------------------------------------------------------
class ClassCreateReq(BaseModel):
    name: str
    section: str = ""
    term: str = ""
    instructor: str = ""
    description: str = ""


class ExamCreateReq(BaseModel):
    title: str
    set_count: int = 1


class ExamUpdateReq(BaseModel):
    title: str | None = None
    set_count: int | None = None
    schema_description: str | None = None
    schema_sql: str | None = None
    seed_sql: str | None = None


class ExtractTextReq(BaseModel):
    class_id: int
    exam_id: int | None = None
    exam_title: str = ""
    set_label: str = "A"
    set_count: int = 1
    raw_text: str


class GenerateKeyReq(BaseModel):
    set_label: str | None = "A"


class QuestionCreateReq(BaseModel):
    set_label: str = "A"
    question_number: str = ""
    prompt_text: str
    points: float = 5.0
    question_type: str = "SELECT"
    answer_sql: str = ""
    alt_answers: list[str] = []
    explanation: str = ""
    insert_at: int | None = None


class QuestionUpdateReq(BaseModel):
    exam_id: int
    set_label: str = "A"
    question_number: str
    prompt_text: str
    points: float = 5.0
    question_type: str = "SELECT"
    answer_sql: str = ""
    alt_answers: list[str] = []
    explanation: str = ""


class ReorderQuestionsReq(BaseModel):
    set_label: str = "A"
    ordered_question_ids: list[int]


class ManualGradeReq(BaseModel):
    student_name: str = ""
    student_id: str = ""
    selected_set: str = "AUTO"
    sql_by_qnum: dict[str, str]


class AnswerOverrideReq(BaseModel):
    score: float
    max_points: float
    extracted_sql: str
    feedback: str = ""


class RegradeReq(BaseModel):
    edited_sql_by_qid: dict[int, str] | None = None
    student_name: str | None = None
    student_id: str | None = None


class SubmissionUpdateReq(BaseModel):
    student_name: str
    student_id: str | None = None


class SwitchSetReq(BaseModel):
    new_set: str


class RescanReq(BaseModel):
    selected_set: str = "AUTO"


class SettingsUpdateReq(BaseModel):
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    grading_mode: str | None = None
    use_sqlite_sandbox: bool | None = None
    ignore_table_names: bool | None = None
    passing_percentage: int | None = None


class TestGeminiReq(BaseModel):
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
async def _stage_uploads(files: list[UploadFile], prefix: str) -> list[str]:
    staging_dir = UPLOADS_DIR / "incoming"
    staging_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for uf in files:
        orig = Path(uf.filename or "upload.jpg")
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in orig.stem)[:40] or "file"
        ext = orig.suffix.lower() or ".jpg"
        dest = staging_dir / f"{prefix}_{uuid.uuid4().hex[:8]}_{safe}{ext}"
        data = await uf.read()
        if not data:
            continue
        dest.write_bytes(data)
        paths.append(str(dest))
    return paths


# ------------------------------------------------------------------
# Health, Settings & Demo
# ------------------------------------------------------------------
@app.get("/api/health")
def api_health() -> dict[str, Any]:
    svc = get_service()
    cfg = svc.db.get_settings()
    return {
        "status": "ok",
        "app": APP_TITLE,
        "version": APP_VERSION,
        "has_gemini": bool((cfg.get("gemini_api_key") or "").strip()),
        "gemini_model": cfg.get("gemini_model", "gemini-3.1-flash-lite"),
        "storage": svc.db.storage_info,
    }


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    svc = get_service()
    cfg = svc.db.get_settings()
    raw_key = (cfg.get("gemini_api_key") or "").strip()
    masked = f"{raw_key[:6]}...{raw_key[-4:]}" if len(raw_key) >= 12 else ("Configured" if raw_key else "")
    return {
        "has_gemini_key": bool(raw_key),
        "gemini_key_masked": masked,
        "gemini_model": cfg.get("gemini_model", "gemini-3.1-flash-lite"),
        "grading_mode": cfg.get("grading_mode", "hybrid"),
        "use_sqlite_sandbox": cfg.get("use_sqlite_sandbox", "true").lower() == "true",
        "ignore_table_names": cfg.get("ignore_table_names", "true").lower() == "true",
        "passing_percentage": int(float(cfg.get("passing_percentage", "60") or 60)),
        "available_models": AVAILABLE_GEMINI_MODELS,
        "storage": svc.db.storage_info,
    }


@app.put("/api/settings")
def api_update_settings(req: SettingsUpdateReq) -> dict[str, Any]:
    svc = get_service()
    updates: dict[str, str] = {}
    if req.gemini_api_key is not None:
        updates["gemini_api_key"] = req.gemini_api_key.strip()
    if req.gemini_model is not None and req.gemini_model.strip():
        updates["gemini_model"] = req.gemini_model.strip()
    if req.grading_mode is not None:
        updates["grading_mode"] = req.grading_mode
    if req.use_sqlite_sandbox is not None:
        updates["use_sqlite_sandbox"] = "true" if req.use_sqlite_sandbox else "false"
    if req.ignore_table_names is not None:
        updates["ignore_table_names"] = "true" if req.ignore_table_names else "false"
    if req.passing_percentage is not None:
        updates["passing_percentage"] = str(max(1, min(100, int(req.passing_percentage))))
    if updates:
        svc.db.update_settings(updates)
    return api_get_settings()


@app.post("/api/settings/test-gemini")
def api_test_gemini(req: TestGeminiReq) -> dict[str, Any]:
    svc = get_service()
    key = req.gemini_api_key.strip() or svc.db.get_setting("gemini_api_key", "")
    model = req.gemini_model.strip() or svc.db.get_setting("gemini_model", "gemini-3.1-flash-lite")
    ok, msg = GeminiEngine(api_key=key, model=model).test_connection()
    return {"ok": ok, "message": msg}


@app.post("/api/demo")
def api_load_demo() -> dict[str, Any]:
    svc = get_service()
    cls, exam = load_demo_workspace(svc)
    return {
        "class": cls.to_dict(),
        "exam": exam.to_dict(),
        "message": f"Loaded demo class '{cls.name}' with 6 questions and 3 multi-page graded booklets.",
    }


# ------------------------------------------------------------------
# Classes (Req 1 & 4)
# ------------------------------------------------------------------
@app.get("/api/classes")
def api_list_classes() -> dict[str, Any]:
    svc = get_service()
    return {"classes": [c.to_dict() for c in svc.list_classes()]}


@app.post("/api/classes")
def api_create_class(req: ClassCreateReq) -> dict[str, Any]:
    svc = get_service()
    try:
        cls = svc.create_class(
            name=req.name,
            section=req.section,
            term=req.term,
            instructor=req.instructor,
            description=req.description,
        )
        return {"class": cls.to_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/classes/{class_id}")
def api_delete_class(class_id: int) -> dict[str, Any]:
    svc = get_service()
    svc.remove_class(class_id)
    return {"deleted": True, "class_id": class_id}


# ------------------------------------------------------------------
# Exams, Problem Extraction, Multi-Set & Answer Key (Req 2, 3, 5a)
# ------------------------------------------------------------------
@app.get("/api/classes/{class_id}/exams")
def api_list_exams(class_id: int) -> dict[str, Any]:
    svc = get_service()
    exams = svc.db.list_exams(class_id)
    out = []
    for ex in exams:
        d = ex.to_dict()
        d["set_stats"] = svc.db.get_set_stats(ex.id) if ex.id else {}
        out.append(d)
    return {"exams": out}


@app.post("/api/classes/{class_id}/exams")
def api_create_exam(class_id: int, req: ExamCreateReq) -> dict[str, Any]:
    svc = get_service()
    ex = svc.create_exam_shell(class_id=class_id, title=req.title, set_count=req.set_count)
    d = ex.to_dict()
    d["set_stats"] = {}
    return {"exam": d}


@app.get("/api/exams/{exam_id}")
def api_get_exam(exam_id: int, set_label: str | None = Query(default=None)) -> dict[str, Any]:
    svc = get_service()
    ex = svc.db.get_exam(exam_id)
    if not ex:
        raise HTTPException(status_code=404, detail="Exam not found.")
    qs = svc.db.list_questions(exam_id, set_label=set_label)
    d = ex.to_dict()
    d["set_stats"] = svc.db.get_set_stats(exam_id)
    return {"exam": d, "questions": [q.to_dict() for q in qs]}


@app.patch("/api/exams/{exam_id}")
def api_update_exam(exam_id: int, req: ExamUpdateReq) -> dict[str, Any]:
    svc = get_service()
    ex = svc.db.get_exam(exam_id)
    if not ex:
        raise HTTPException(status_code=404, detail="Exam not found.")
    if req.title is not None and req.title.strip():
        ex.title = req.title.strip()
    if req.set_count is not None:
        ex.set_count = max(1, min(10, int(req.set_count)))
    if req.schema_description is not None:
        ex.schema_description = req.schema_description.strip()
    if req.schema_sql is not None:
        ex.schema_sql = req.schema_sql.strip()
    if req.seed_sql is not None:
        ex.seed_sql = req.seed_sql.strip()
    svc.db.update_exam(ex)
    updated = svc.db.get_exam(exam_id) or ex
    d = updated.to_dict()
    d["set_stats"] = svc.db.get_set_stats(exam_id)
    return {"exam": d}


@app.delete("/api/exams/{exam_id}")
def api_delete_exam(exam_id: int) -> dict[str, Any]:
    svc = get_service()
    svc.remove_exam(exam_id)
    return {"deleted": True, "exam_id": exam_id}


@app.post("/api/exams/upload-problem")
async def api_upload_problem(
    class_id: int = Form(...),
    exam_id: int | None = Form(default=None),
    exam_title: str = Form(default=""),
    set_label: str = Form(default="A"),
    set_count: int | None = Form(default=None),
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    svc = get_service()
    staged = await _stage_uploads(files, f"prob_c{class_id}")
    if not staged:
        raise HTTPException(status_code=400, detail="No valid problem files uploaded.")
    try:
        exam, qs, note = svc.upload_and_extract_problem(
            class_id=class_id,
            file_paths=staged,
            exam_title=exam_title,
            existing_exam_id=exam_id,
            set_label=set_label,
            set_count=set_count,
        )
        d = exam.to_dict()
        d["set_stats"] = svc.db.get_set_stats(exam.id) if exam.id else {}
        return {"exam": d, "questions": [q.to_dict() for q in qs], "message": note}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        svc._cleanup_files(staged)


@app.post("/api/exams/extract-text")
def api_extract_text(req: ExtractTextReq) -> dict[str, Any]:
    svc = get_service()
    try:
        exam, qs, note = svc.extract_problem_from_text(
            class_id=req.class_id,
            raw_text=req.raw_text,
            exam_title=req.exam_title,
            existing_exam_id=req.exam_id,
            set_label=req.set_label,
            set_count=req.set_count,
        )
        d = exam.to_dict()
        d["set_stats"] = svc.db.get_set_stats(exam.id) if exam.id else {}
        return {"exam": d, "questions": [q.to_dict() for q in qs], "message": note}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/exams/{exam_id}/generate-key")
def api_generate_key(exam_id: int, req: GenerateKeyReq) -> dict[str, Any]:
    svc = get_service()
    try:
        lbl = None if (req.set_label is None or req.set_label.upper() == "ALL") else req.set_label.upper()
        exam, qs, msg = svc.generate_answer_key(exam_id=exam_id, set_label=lbl)
        d = exam.to_dict()
        d["set_stats"] = svc.db.get_set_stats(exam_id)
        return {"exam": d, "questions": [q.to_dict() for q in qs], "message": msg}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Questions CRUD & Drag-and-Drop Reorder
# ------------------------------------------------------------------
@app.post("/api/exams/{exam_id}/questions")
def api_add_question(exam_id: int, req: QuestionCreateReq) -> dict[str, Any]:
    svc = get_service()
    q = Question(
        id=None,
        exam_id=exam_id,
        set_label=req.set_label.strip().upper() or "A",
        question_number=req.question_number.strip(),
        prompt_text=req.prompt_text.strip(),
        points=max(0.5, float(req.points)),
        question_type=req.question_type or "SELECT",
        answer_sql=req.answer_sql.strip(),
        alt_answers=[a.strip() for a in req.alt_answers if a.strip()],
        explanation=req.explanation.strip(),
    )
    saved = svc.db.add_question(q, insert_at=req.insert_at)
    return {"question": saved.to_dict()}


@app.put("/api/questions/{question_id}")
def api_update_question(question_id: int, req: QuestionUpdateReq) -> dict[str, Any]:
    svc = get_service()
    q = Question(
        id=question_id,
        exam_id=req.exam_id,
        set_label=req.set_label.strip().upper() or "A",
        question_number=req.question_number.strip(),
        prompt_text=req.prompt_text.strip(),
        points=max(0.5, float(req.points)),
        question_type=req.question_type or "SELECT",
        answer_sql=req.answer_sql.strip(),
        alt_answers=[a.strip() for a in req.alt_answers if a.strip()],
        explanation=req.explanation.strip(),
    )
    svc.db.update_question(q)
    return {"question": q.to_dict()}


@app.delete("/api/questions/{question_id}")
def api_delete_question(question_id: int, exam_id: int = Query(...)) -> dict[str, Any]:
    svc = get_service()
    svc.db.delete_question(question_id, exam_id)
    return {"deleted": True, "question_id": question_id}


@app.post("/api/exams/{exam_id}/questions/reorder")
def api_reorder_questions(exam_id: int, req: ReorderQuestionsReq) -> dict[str, Any]:
    svc = get_service()
    svc.db.reorder_questions(exam_id, req.set_label, req.ordered_question_ids)
    qs = svc.db.list_questions(exam_id, set_label=req.set_label)
    return {"questions": [q.to_dict() for q in qs]}


# ------------------------------------------------------------------
# Multi-Page Booklet Scanning & Grading (Req 5b)
# ------------------------------------------------------------------
@app.get("/api/exams/{exam_id}/submissions")
def api_list_submissions(exam_id: int) -> dict[str, Any]:
    svc = get_service()
    subs = svc.db.list_submissions(exam_id, include_details=False)
    return {"submissions": [s.to_dict(include_page_thumbs=False) for s in subs]}


@app.get("/api/submissions/{submission_id}")
def api_get_submission(submission_id: int) -> dict[str, Any]:
    svc = get_service()
    sub = svc.db.get_submission(submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found.")
    qs = {q.id: q for q in svc.db.list_questions(sub.exam_id)}
    data = sub.to_dict(include_page_thumbs=True)
    for ans in data["answers"]:
        q = qs.get(ans["question_id"])
        ans["expected_sql"] = q.answer_sql if q else ""
        ans["prompt_text"] = q.prompt_text if q else ""
    return {"submission": data}


@app.post("/api/exams/{exam_id}/scan")
async def api_scan_booklet(
    exam_id: int,
    student_name: str = Form(default=""),
    student_id: str = Form(default=""),
    selected_set: str = Form(default="AUTO"),
    rotations_json: str = Form(default="[]"),
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    svc = get_service()
    staged = await _stage_uploads(files, f"bk_e{exam_id}")
    if not staged:
        raise HTTPException(status_code=400, detail="Please add at least one booklet page.")
    try:
        rots = json.loads(rotations_json) if rotations_json else []
    except Exception:
        rots = []
    page_inputs = [
        {"path": fp, "rotation": int(rots[i]) if i < len(rots) else 0}
        for i, fp in enumerate(staged)
    ]
    try:
        sub, msg = svc.scan_and_grade_booklet(
            exam_id=exam_id,
            page_files=page_inputs,
            student_name=student_name,
            student_id=student_id,
            manual_sql_by_qnum=None,
            selected_set=selected_set,
        )
        return {"submission": api_get_submission(sub.id)["submission"], "message": msg}  # type: ignore[arg-type]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        svc._cleanup_files(staged)


@app.post("/api/exams/{exam_id}/manual-grade")
def api_manual_grade(exam_id: int, req: ManualGradeReq) -> dict[str, Any]:
    svc = get_service()
    try:
        sub, msg = svc.scan_and_grade_booklet(
            exam_id=exam_id,
            page_files=[],
            student_name=req.student_name,
            student_id=req.student_id,
            manual_sql_by_qnum=req.sql_by_qnum,
            selected_set=req.selected_set,
        )
        return {"submission": api_get_submission(sub.id)["submission"], "message": msg}  # type: ignore[arg-type]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/submissions/{submission_id}/rescan")
def api_rescan_submission(submission_id: int, req: RescanReq) -> dict[str, Any]:
    svc = get_service()
    try:
        new_sub, msg = svc.rescan_submission(submission_id, selected_set=req.selected_set)
        return {"submission": api_get_submission(new_sub.id)["submission"], "message": msg}  # type: ignore[arg-type]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/submissions/{submission_id}/switch-set")
def api_switch_set(submission_id: int, req: SwitchSetReq) -> dict[str, Any]:
    svc = get_service()
    try:
        sub, msg = svc.switch_submission_set_and_regrade(submission_id, req.new_set)
        return {"submission": api_get_submission(sub.id)["submission"], "message": msg}  # type: ignore[arg-type]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/submissions/{submission_id}/regrade")
def api_regrade(submission_id: int, req: RegradeReq) -> dict[str, Any]:
    svc = get_service()
    try:
        sub, msg = svc.regrade_submission(
            submission_id,
            edited_sql_by_qid=req.edited_sql_by_qid,
            student_name=req.student_name,
            student_id=req.student_id,
        )
        return {"submission": api_get_submission(sub.id)["submission"], "message": msg}  # type: ignore[arg-type]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/submissions/{submission_id}/answers/{answer_id}")
def api_override_answer(submission_id: int, answer_id: int, req: AnswerOverrideReq) -> dict[str, Any]:
    svc = get_service()
    sub = svc.override_student_answer(
        answer_id=answer_id,
        submission_id=submission_id,
        score=req.score,
        max_points=req.max_points,
        extracted_sql=req.extracted_sql,
        feedback=req.feedback,
    )
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found.")
    return {"submission": api_get_submission(submission_id)["submission"]}


@app.post("/api/submissions/{submission_id}/answers/{answer_id}/scan-item")
async def api_scan_single_answer_item(
    submission_id: int,
    answer_id: int,
    rotation: int = Form(default=0),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    svc = get_service()
    staged = await _stage_uploads([file], f"item_s{submission_id}_a{answer_id}")
    if not staged:
        raise HTTPException(status_code=400, detail="Please capture or select a valid photo.")
    try:
        _, extracted_sql, msg = svc.scan_single_answer_item(
            submission_id=submission_id,
            answer_id=answer_id,
            file_path=staged[0],
            rotation=rotation,
        )
        return {
            "submission": api_get_submission(submission_id)["submission"],
            "extracted_sql": extracted_sql,
            "message": msg,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        svc._cleanup_files(staged)


@app.patch("/api/submissions/{submission_id}")
def api_update_submission_student(submission_id: int, req: SubmissionUpdateReq) -> dict[str, Any]:
    svc = get_service()
    try:
        updated = svc.db.update_submission_student(
            submission_id=submission_id,
            student_name=req.student_name,
            student_id=req.student_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Submission not found.")
    return {"submission": api_get_submission(submission_id)["submission"]}


@app.delete("/api/submissions/{submission_id}")
def api_delete_submission(submission_id: int) -> dict[str, Any]:
    svc = get_service()
    svc.remove_submission(submission_id)
    return {"deleted": True, "submission_id": submission_id}


# ------------------------------------------------------------------
# Summary & Exports (Req 6)
# ------------------------------------------------------------------
@app.get("/api/exams/{exam_id}/summary")
def api_exam_summary(exam_id: int, set_filter: str = Query(default="ALL")) -> dict[str, Any]:
    svc = get_service()
    try:
        summary = svc.build_exam_summary(exam_id, set_filter=set_filter)
        return {"summary": summary.to_dict()}
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/exams/{exam_id}/export/{fmt}")
def api_export_summary(exam_id: int, fmt: str, set_filter: str = Query(default="ALL")) -> Response:
    svc = get_service()
    summary = svc.build_exam_summary(exam_id, set_filter=set_filter)
    fmt_low = fmt.lower().strip()

    with tempfile.TemporaryDirectory() as td:
        if fmt_low == "xlsx":
            out = export_summary_to_excel(summary, Path(td) / "summary.xlsx")
            data = out.read_bytes()
            return Response(
                content=data,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="exam_{exam_id}_summary.xlsx"'},
            )
        if fmt_low == "csv":
            out = export_summary_to_csv(summary, Path(td) / "summary.csv")
            data = out.read_bytes()
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="exam_{exam_id}_summary.csv"'},
            )
        if fmt_low == "html":
            out = export_summary_to_html(summary, Path(td) / "summary.html")
            return HTMLResponse(content=out.read_text(encoding="utf-8"))

    raise HTTPException(status_code=400, detail="Unsupported format. Use xlsx, csv, or html.")


# ------------------------------------------------------------------
# Static Frontend Serving (Local Dev + Fallback on Vercel)
# ------------------------------------------------------------------
PUBLIC_DIR = ROOT_DIR / "public"
if PUBLIC_DIR.exists():
    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(PUBLIC_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(PUBLIC_DIR)), name="public")
