"""End-to-end FastAPI TestClient verification for SQLCheck Web (Vercel serverless API)."""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from api.index import app, set_service_for_tests
from core.database import Database
from core.exam_service import ExamService


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    db = Database(db_path=tmp_path / "web_test.db", database_url="")
    set_service_for_tests(ExamService(db=db))
    return TestClient(app)


def test_health_settings_and_static_frontend(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "SQLCheck" in r_home.text

    r_js = client.get("/app.js")
    assert r_js.status_code == 200
    assert "compressImageIfNeeded" in r_js.text

    r_set = client.put("/api/settings", json={"passing_percentage": 75, "grading_mode": "hybrid"})
    assert r_set.status_code == 200
    assert r_set.json()["passing_percentage"] == 75


def test_full_multiset_exam_upload_reorder_scan_and_exports(client: TestClient, tmp_path: Path) -> None:
    # 1. Create Class
    r_cls = client.post("/api/classes", json={"name": "CCE104/L", "section": "BSIT 2A"})
    assert r_cls.status_code == 200
    class_id = r_cls.json()["class"]["id"]

    # 2. Create 2-set exam (Set A & Set B)
    r_ex = client.post(f"/api/classes/{class_id}/exams", json={"title": "1st Practical Exam", "set_count": 2})
    assert r_ex.status_code == 200
    exam_id = r_ex.json()["exam"]["id"]
    assert r_ex.json()["exam"]["available_sets"] == ["A", "B"]

    # 3. Upload DOCX problem for Set A & Set B
    def _make_docx(lines: list[str]) -> bytes:
        d = Document()
        for ln in lines:
            d.add_paragraph(ln)
        buf = io.BytesIO()
        d.save(buf)
        return buf.getvalue()

    doc_a = _make_docx([
        "CCE104/L 1st Practical Exam Set A",
        "DQL (30 points)",
        "1. Australian customers (3 points). From tblcustomers, list customerNumber, CompanyName, city in uppercase as cityUpper, and creditLimit for customers in Australia. Sort by CompanyName ascending. Use UPPER().",
        "2. Customers by country (3 points). From tblcustomers, show country and customer count as customerCount per country. Sort by count descending, then country ascending. Use COUNT() and GROUP BY.",
    ])
    doc_b = _make_docx([
        "CCE104/L 1st Practical Exam Set B",
        "DQL (30 points)",
        "1. German customers (3 points). From tblcustomers, list customerNumber, LOWER(CompanyName) as companyLower, city, and creditLimit for customers in Germany. Sort by company name ascending.",
        "2. Quarterly order count (3 points). From tblorders, show QUARTER(orderDate) as orderQuarter and count as orderCount for 2003. Group by quarter and sort ascending.",
    ])

    r_up_a = client.post(
        "/api/exams/upload-problem",
        data={"class_id": str(class_id), "exam_id": str(exam_id), "set_label": "A"},
        files=[("files", ("set_a.docx", doc_a, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))],
    )
    assert r_up_a.status_code == 200
    assert len(r_up_a.json()["questions"]) == 2

    r_up_b = client.post(
        "/api/exams/upload-problem",
        data={"class_id": str(class_id), "exam_id": str(exam_id), "set_label": "B"},
        files=[("files", ("set_b.docx", doc_b, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))],
    )
    assert r_up_b.status_code == 200
    q_b_ids = [q["id"] for q in r_up_b.json()["questions"]]

    # 4. Drag-and-drop reorder Set B questions
    r_reord = client.post(
        f"/api/exams/{exam_id}/questions/reorder",
        json={"set_label": "B", "ordered_question_ids": list(reversed(q_b_ids))},
    )
    assert r_reord.status_code == 200
    assert [q["id"] for q in r_reord.json()["questions"]] == list(reversed(q_b_ids))

    # Restore order and generate answer keys for ALL sets
    client.post(f"/api/exams/{exam_id}/questions/reorder", json={"set_label": "B", "ordered_question_ids": q_b_ids})
    r_key = client.post(f"/api/exams/{exam_id}/generate-key", json={"set_label": "ALL"})
    assert r_key.status_code == 200

    # 5. Auto-detect Set B during grading without manual set selection
    r_grade = client.post(
        f"/api/exams/{exam_id}/manual-grade",
        json={
            "student_name": "Juan Dela Cruz",
            "student_id": "2024-101",
            "selected_set": "AUTO",
            "sql_by_qnum": {
                "1": "SELECT customerNumber, LOWER(CompanyName) AS companyLower, city, creditLimit FROM tblcustomers WHERE country = 'Germany' ORDER BY CompanyName ASC;",
                "2": "SELECT QUARTER(orderDate) AS orderQuarter, COUNT(*) AS orderCount FROM tblorders WHERE YEAR(orderDate) = 2003 GROUP BY QUARTER(orderDate) ORDER BY orderQuarter ASC;",
            },
        },
    )
    assert r_grade.status_code == 200
    sub = r_grade.json()["submission"]
    assert sub["exam_set"] == "B"
    assert sub["set_auto_detected"] is True
    assert sub["percentage"] == 100.0

    # 6. Summary & Exports (Excel, CSV, HTML)
    r_sum = client.get(f"/api/exams/{exam_id}/summary?set_filter=ALL")
    assert r_sum.status_code == 200
    assert r_sum.json()["summary"]["total_students"] == 1
    assert r_sum.json()["summary"]["set_counts"] == {"A": 0, "B": 1}

    assert client.get(f"/api/exams/{exam_id}/export/xlsx").status_code == 200
    assert client.get(f"/api/exams/{exam_id}/export/csv").status_code == 200
    assert client.get(f"/api/exams/{exam_id}/export/html").status_code == 200

    # 7. Delete class cascades cleanly
    r_del = client.delete(f"/api/classes/{class_id}")
    assert r_del.status_code == 200
    assert client.get("/api/classes").json()["classes"] == []


def test_demo_endpoint(client: TestClient) -> None:
    r = client.post("/api/demo")
    assert r.status_code == 200
    ex_id = r.json()["exam"]["id"]
    s = client.get(f"/api/exams/{ex_id}/summary").json()["summary"]
    assert s["total_students"] == 3
    assert s["total_pages_scanned"] == 7


def test_multipage_image_scan_serverless_rescan_and_override(client: TestClient) -> None:
    from PIL import Image, ImageDraw

    def _make_page_png(text: str) -> bytes:
        img = Image.new("RGB", (800, 400), color="white")
        draw = ImageDraw.Draw(img)
        draw.text((30, 40), text, fill="black")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    cls_id = client.post("/api/classes", json={"name": "IT201"}).json()["class"]["id"]
    ex_id = client.post(f"/api/classes/{cls_id}/exams", json={"title": "Midterm", "set_count": 2}).json()["exam"]["id"]
    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "A",
            "question_number": "1",
            "prompt_text": "List all students",
            "points": 5,
            "answer_sql": "SELECT * FROM students;",
        },
    )
    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "B",
            "question_number": "1",
            "prompt_text": "List all courses",
            "points": 5,
            "answer_sql": "SELECT * FROM courses;",
        },
    )

    p1 = _make_page_png("1. SELECT * FROM students;")
    p2 = _make_page_png("-- end of booklet")
    r_scan = client.post(
        f"/api/exams/{ex_id}/scan",
        data={"student_name": "Maria Santos", "student_id": "2024-99", "selected_set": "A", "rotations_json": "[0, 90]"},
        files=[
            ("files", ("page1.png", p1, "image/png")),
            ("files", ("page2.png", p2, "image/png")),
        ],
    )
    assert r_scan.status_code == 200
    sub = r_scan.json()["submission"]
    assert sub["page_count"] == 2
    assert len(sub["pages"]) == 2
    assert sub["pages"][0]["thumb_data"].startswith("data:image/jpeg;base64,")

    # Simulate Vercel serverless /tmp wipe by deleting stored page files on disk
    for pg in sub["pages"]:
        fp = Path(pg["image_path"])
        if fp.exists():
            fp.unlink()

    # Re-scan must still succeed using persisted DB thumb_data
    r_rescan = client.post(f"/api/submissions/{sub['id']}/rescan", json={"selected_set": "A"})
    assert r_rescan.status_code == 200
    new_sub = r_rescan.json()["submission"]
    assert new_sub["page_count"] == 2
    assert new_sub["pages"][0]["thumb_data"].startswith("data:image/jpeg;base64,")

    # Test manual score override
    ans_id = new_sub["answers"][0]["id"]
    r_ov = client.put(
        f"/api/submissions/{new_sub['id']}/answers/{ans_id}",
        json={"score": 5.0, "max_points": 5.0, "extracted_sql": "SELECT * FROM students;", "feedback": "Verified"},
    )
    assert r_ov.status_code == 200
    assert r_ov.json()["submission"]["total_score"] == 5.0

    # Test switch set (A -> B)
    r_sw = client.post(f"/api/submissions/{new_sub['id']}/switch-set", json={"new_set": "B"})
    assert r_sw.status_code == 200
    assert r_sw.json()["submission"]["exam_set"] == "B"


def test_ignore_table_names_awards_full_credit_when_logic_and_syntax_match(client: TestClient) -> None:
    cls_id = client.post("/api/classes", json={"name": "CCE104/L"}).json()["class"]["id"]
    ex_id = client.post(f"/api/classes/{cls_id}/exams", json={"title": "DML Lab", "set_count": 1}).json()["exam"]["id"]

    # Provide SQLite-compatible schema & seed using table name 'employees'
    client.patch(
        f"/api/exams/{ex_id}",
        json={
            "schema_sql": (
                "CREATE TABLE employees (employeeNumber INT PRIMARY KEY, lastName VARCHAR(50), firstName VARCHAR(50));"
            ),
            "seed_sql": (
                "INSERT INTO employees (employeeNumber, lastName, firstName) VALUES (1, 'Reyes', 'Anthony');\n"
                "INSERT INTO employees (employeeNumber, lastName, firstName) VALUES (2, 'Cruz', 'Maria');"
            ),
        },
    )

    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "A",
            "question_number": "1",
            "prompt_text": "Insert employee Reyes",
            "points": 5,
            "answer_sql": "INSERT INTO employees (employeeNumber, lastName, firstName) VALUES (3, 'Santos', 'Ana');",
        },
    )
    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "A",
            "question_number": "2",
            "prompt_text": "Delete employee Reyes",
            "points": 5,
            "answer_sql": "DELETE FROM employees WHERE lastName = 'Reyes';",
        },
    )
    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "A",
            "question_number": "3",
            "prompt_text": "List all employees ordered by lastName ascending",
            "points": 5,
            "answer_sql": "SELECT * FROM employees ORDER BY lastName ASC;",
        },
    )
    client.post(
        f"/api/exams/{ex_id}/questions",
        json={
            "set_label": "A",
            "question_number": "4",
            "prompt_text": "Wrong filter check",
            "points": 5,
            "answer_sql": "DELETE FROM employees WHERE lastName = 'Reyes';",
        },
    )

    # Default setting ignore_table_names=True:
    # Q1 uses 'tblemployees', Q2 uses 'tblemployees', Q3 uses completely different name 'staff_list' (and omits optional ASC),
    # Q4 uses 'tblemployees' but wrong filter value ('Cruz' instead of 'Reyes') -> must STILL lose points!
    r_grade = client.post(
        f"/api/exams/{ex_id}/manual-grade",
        json={
            "student_name": "Anthony Reyes",
            "selected_set": "A",
            "sql_by_qnum": {
                "1": "INSERT INTO tblemployees (employeeNumber, lastName, firstName) VALUES (3, 'Santos', 'Ana');",
                "2": "DELETE FROM tblemployees WHERE lastName = 'Reyes';",
                "3": "SELECT * FROM staff_list ORDER BY lastName;",
                "4": "DELETE FROM tblemployees WHERE lastName = 'Cruz';",
            },
        },
    )
    assert r_grade.status_code == 200
    sub = r_grade.json()["submission"]
    by_q = {a["question_number"]: a for a in sub["answers"]}

    assert by_q["1"]["score"] == 5.0
    assert "no such table" not in by_q["1"]["feedback"].lower()
    assert by_q["2"]["score"] == 5.0
    assert "no such table" not in by_q["2"]["feedback"].lower()
    assert by_q["3"]["score"] == 5.0
    assert by_q["3"]["execution_match"] is True
    assert by_q["4"]["score"] < 5.0  # Real logic error (wrong literal) is still penalized!

    # Turning ignore_table_names OFF restores strict table name checking
    r_set = client.put("/api/settings", json={"ignore_table_names": False})
    assert r_set.status_code == 200
    assert r_set.json()["ignore_table_names"] is False

    r_re = client.post(f"/api/submissions/{sub['id']}/regrade", json={})
    assert r_re.status_code == 200
    re_by_q = {a["question_number"]: a for a in r_re.json()["submission"]["answers"]}
    assert re_by_q["2"]["score"] < 5.0
    assert "no such table" in re_by_q["2"]["feedback"].lower()

    # Test updating student name & ID directly via PATCH /api/submissions/{id}
    r_upd = client.patch(
        f"/api/submissions/{sub['id']}",
        json={"student_name": "Anthony M. Reyes", "student_id": "2024-0077"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["submission"]["student_name"] == "Anthony M. Reyes"
    assert r_upd.json()["submission"]["student_id"] == "2024-0077"

    # Verify updated name appears in summary and CSV export
    r_sum = client.get(f"/api/exams/{ex_id}/summary")
    assert r_sum.json()["summary"]["submissions"][0]["student_name"] == "Anthony M. Reyes"
    r_csv = client.get(f"/api/exams/{ex_id}/export/csv")
    assert "Anthony M. Reyes" in r_csv.text

    # Empty name rejected with 400
    r_bad = client.patch(f"/api/submissions/{sub['id']}", json={"student_name": "   "})
    assert r_bad.status_code == 400
