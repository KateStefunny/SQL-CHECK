"""Sample MySQL laboratory exam DOCX & multi-page booklet generator for instant demo/testing."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from docx import Document

from core.config import SAMPLES_DIR, ensure_directories
from core.exam_service import ExamService
from core.models import ClassRoom, Exam


SAMPLE_SCHEMA_SQL = """CREATE TABLE students (
  student_id INT PRIMARY KEY,
  first_name VARCHAR(50),
  last_name VARCHAR(50),
  course VARCHAR(20),
  year_level INT,
  gpa DECIMAL(3,2)
);

CREATE TABLE courses (
  course_code VARCHAR(20) PRIMARY KEY,
  course_title VARCHAR(100),
  units INT
);

CREATE TABLE enrollments (
  enrollment_id INT PRIMARY KEY,
  student_id INT,
  course_code VARCHAR(20),
  grade DECIMAL(5,2),
  FOREIGN KEY (student_id) REFERENCES students(student_id),
  FOREIGN KEY (course_code) REFERENCES courses(course_code)
);"""

SAMPLE_SEED_SQL = """INSERT INTO students VALUES (101, 'Ana', 'Santos', 'BSIT', 2, 1.50);
INSERT INTO students VALUES (102, 'Mark', 'Reyes', 'BSCS', 3, 1.75);
INSERT INTO students VALUES (103, 'Liza', 'Cruz', 'BSIT', 2, 2.25);
INSERT INTO students VALUES (104, 'John', 'Lim', 'BSIT', 1, 1.25);
INSERT INTO students VALUES (105, 'Carla', 'Diaz', 'BSCS', 2, 2.50);

INSERT INTO courses VALUES ('IT14L', 'Database Management Systems', 3);
INSERT INTO courses VALUES ('CS21', 'Data Structures', 3);
INSERT INTO courses VALUES ('IT18', 'Web Development', 3);

INSERT INTO enrollments VALUES (1, 101, 'IT14L', 94.0);
INSERT INTO enrollments VALUES (2, 102, 'IT14L', 88.5);
INSERT INTO enrollments VALUES (3, 103, 'IT14L', 81.0);
INSERT INTO enrollments VALUES (4, 104, 'IT14L', 96.0);
INSERT INTO enrollments VALUES (5, 101, 'IT18', 91.0);
INSERT INTO enrollments VALUES (6, 105, 'CS21', 79.0);"""


SAMPLE_ANSWER_KEYS = {
    "1": {
        "sql": "SELECT first_name, last_name, gpa FROM students WHERE course = 'BSIT' ORDER BY gpa ASC;",
        "alts": [
            "SELECT first_name, last_name, gpa FROM students WHERE course = 'BSIT' ORDER BY gpa;",
        ],
        "explanation": "Selects BSIT students' names and GPA sorted ascending.",
    },
    "2": {
        "sql": "SELECT course, COUNT(*) AS total_students FROM students GROUP BY course;",
        "alts": [
            "SELECT course, COUNT(student_id) FROM students GROUP BY course;",
        ],
        "explanation": "Groups students by course and counts total students per program.",
    },
    "3": {
        "sql": "SELECT s.first_name, s.last_name, c.course_title, e.grade FROM students s INNER JOIN enrollments e ON s.student_id = e.student_id INNER JOIN courses c ON e.course_code = c.course_code WHERE e.grade >= 90;",
        "alts": [
            "SELECT students.first_name, students.last_name, courses.course_title, enrollments.grade FROM students JOIN enrollments ON students.student_id = enrollments.student_id JOIN courses ON enrollments.course_code = courses.course_code WHERE enrollments.grade >= 90;",
        ],
        "explanation": "Joins students, enrollments, and courses to show high-scoring records (>= 90).",
    },
    "4": {
        "sql": "INSERT INTO courses (course_code, course_title, units) VALUES ('IT22', 'Mobile Programming', 3);",
        "alts": [
            "INSERT INTO courses VALUES ('IT22', 'Mobile Programming', 3);",
        ],
        "explanation": "Inserts a new course record into the courses table.",
    },
    "5": {
        "sql": "UPDATE students SET gpa = 1.75 WHERE student_id = 103;",
        "alts": [],
        "explanation": "Updates GPA specifically for student_id 103.",
    },
    "6": {
        "sql": "DELETE FROM enrollments WHERE grade < 80;",
        "alts": [],
        "explanation": "Deletes enrollment records whose grade is strictly below 80.",
    },
}


def generate_sample_problem_docx() -> Path:
    """Create a realistic sample MySQL Lab Exam .docx problem sheet."""
    ensure_directories()
    out_path = SAMPLES_DIR / "IT14L_Midterm_MySQL_Exam.docx"
    doc = Document()
    doc.add_heading("IT14L Midterm MySQL Laboratory Examination", level=1)
    doc.add_paragraph("Database Schema:")
    doc.add_paragraph("Table: students(student_id, first_name, last_name, course, year_level, gpa)")
    doc.add_paragraph("Table: courses(course_code, course_title, units)")
    doc.add_paragraph("Table: enrollments(enrollment_id, student_id, course_code, grade)")
    doc.add_paragraph("")
    doc.add_paragraph("Directions: Write the exact MySQL statement for each problem in your examination booklet.")
    doc.add_paragraph(
        "1. Display the first_name, last_name, and gpa of all students enrolled in the 'BSIT' course, ordered by gpa in ascending order. (5 pts)"
    )
    doc.add_paragraph(
        "2. Count the total number of students per course. Display the course and the count. (10 pts)"
    )
    doc.add_paragraph(
        "3. Display the student's first_name, last_name, course_title, and grade for all enrollments with a grade of 90 or higher using JOIN. (15 pts)"
    )
    doc.add_paragraph(
        "4. Insert a new course into the courses table with course_code 'IT22', course_title 'Mobile Programming', and 3 units. (5 pts)"
    )
    doc.add_paragraph(
        "5. Update the gpa to 1.75 for the student whose student_id is 103. (5 pts)"
    )
    doc.add_paragraph(
        "6. Delete all records from the enrollments table where the grade is below 80. (10 pts)"
    )
    doc.save(str(out_path))
    return out_path


def _render_booklet_page_image(
    output_path: Path,
    header_lines: list[str],
    body_lines: list[str],
    page_label: str,
) -> Path:
    """Render a realistic lined notebook/exam booklet page image with blue-ink SQL writing."""
    width, height = 900, 1200
    img = Image.new("RGB", (width, height), (252, 250, 242))
    draw = ImageDraw.Draw(img)

    # Notebook margin line & ruled lines
    draw.line([(95, 0), (95, height)], fill=(235, 160, 160), width=2)
    for y in range(110, height - 40, 42):
        draw.line([(30, y), (width - 30, y)], fill=(205, 222, 242), width=1)

    try:
        font_hdr = ImageFont.truetype("consola.ttf", 24)
        font_body = ImageFont.truetype("consola.ttf", 21)
        font_small = ImageFont.truetype("consola.ttf", 17)
    except Exception:
        font_hdr = ImageFont.load_default()
        font_body = ImageFont.load_default()
        font_small = ImageFont.load_default()

    ink = (25, 45, 130)
    y = 32
    for hl in header_lines:
        draw.text((112, y), hl, fill=(30, 41, 59), font=font_hdr)
        y += 34

    draw.text((width - 170, 32), page_label, fill=(100, 116, 139), font=font_small)

    y = 122
    for bl in body_lines:
        draw.text((112, y), bl, fill=ink, font=font_body)
        y += 42

    img.save(str(output_path), format="PNG")
    return output_path


def generate_sample_multipage_booklets() -> list[dict]:
    """Generate 3 sample students with multi-page (2-page and 3-page) exam booklets."""
    ensure_directories()

    # Student 1: Maria Clara — 3 pages (high scorer, query #3 spans across page 1 & page 2)
    s1_p1 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_maria_p1.png",
        ["Name: Maria Clara", "Student ID: 2024-00101  |  Section: BSIT 2A"],
        [
            "1. SELECT first_name, last_name, gpa",
            "   FROM students",
            "   WHERE course = 'BSIT'",
            "   ORDER BY gpa ASC;",
            "",
            "2. SELECT course, COUNT(*) AS total_students",
            "   FROM students",
            "   GROUP BY course;",
            "",
            "3. SELECT s.first_name, s.last_name,",
            "          c.course_title, e.grade",
            "   FROM students s",
            "   INNER JOIN enrollments e",
            "     ON s.student_id = e.student_id",
            "   (continued on Page 2...)",
        ],
        "Page 1 of 3",
    )
    s1_p2 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_maria_p2.png",
        ["Maria Clara — Continuation"],
        [
            "   INNER JOIN courses c",
            "     ON e.course_code = c.course_code",
            "   WHERE e.grade >= 90;",
            "",
            "4. INSERT INTO courses (course_code, course_title, units)",
            "   VALUES ('IT22', 'Mobile Programming', 3);",
            "",
            "5. UPDATE students",
            "   SET gpa = 1.75",
            "   WHERE student_id = 103;",
        ],
        "Page 2 of 3",
    )
    s1_p3 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_maria_p3.png",
        ["Maria Clara — Final Page"],
        [
            "6. DELETE FROM enrollments",
            "   WHERE grade < 80;",
        ],
        "Page 3 of 3",
    )

    # Student 2: Juan Dela Cruz — 2 pages (partial credit errors: missing ORDER BY, missing WHERE on UPDATE)
    s2_p1 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_juan_p1.png",
        ["Name: Juan Dela Cruz", "Student ID: 2024-00102  |  Section: BSIT 2A"],
        [
            "1. SELECT first_name, last_name, gpa",
            "   FROM students WHERE course = 'BSIT';",
            "",
            "2. SELECT course, COUNT(*) FROM students GROUP BY course;",
            "",
            "3. SELECT s.first_name, s.last_name, e.grade",
            "   FROM students s JOIN enrollments e",
            "   ON s.student_id = e.student_id",
            "   WHERE e.grade > 90;",
        ],
        "Page 1 of 2",
    )
    s2_p2 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_juan_p2.png",
        ["Juan Dela Cruz — Page 2"],
        [
            "4. INSERT INTO courses VALUES ('IT22', 'Mobile Programming', 3);",
            "",
            "5. UPDATE students SET gpa = 1.75;",
            "",
            "6. DELETE FROM enrollments WHERE grade < 80;",
        ],
        "Page 2 of 2",
    )

    # Student 3: Pedro Penduko — 2 pages (struggling student with syntax errors & blank #6)
    s3_p1 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_pedro_p1.png",
        ["Name: Pedro Penduko", "Student ID: 2024-00103  |  Section: BSIT 2A"],
        [
            "1. SELCT * FORM students WHERE course = 'BSIT';",
            "",
            "2. SELECT COUNT(*) FROM students;",
            "",
            "3. SELECT * FROM students, enrollments WHERE grade >= 90;",
        ],
        "Page 1 of 2",
    )
    s3_p2 = _render_booklet_page_image(
        SAMPLES_DIR / "booklet_pedro_p2.png",
        ["Pedro Penduko — Page 2"],
        [
            "4. INSERT courses VALUES ('IT22', 'Mobile Programming', 3);",
            "",
            "5. UPDATE students SET gpa = 1.75 WHERE student_id = 103;",
            "",
            "6. (no answer)",
        ],
        "Page 2 of 2",
    )

    return [
        {
            "student_name": "Maria Clara",
            "student_id": "2024-00101",
            "pages": [{"path": str(s1_p1), "rotation": 0}, {"path": str(s1_p2), "rotation": 0}, {"path": str(s1_p3), "rotation": 0}],
            "sql": {
                "1": "SELECT first_name, last_name, gpa FROM students WHERE course = 'BSIT' ORDER BY gpa ASC;",
                "2": "SELECT course, COUNT(*) AS total_students FROM students GROUP BY course;",
                "3": "SELECT s.first_name, s.last_name, c.course_title, e.grade FROM students s INNER JOIN enrollments e ON s.student_id = e.student_id INNER JOIN courses c ON e.course_code = c.course_code WHERE e.grade >= 90;",
                "4": "INSERT INTO courses (course_code, course_title, units) VALUES ('IT22', 'Mobile Programming', 3);",
                "5": "UPDATE students SET gpa = 1.75 WHERE student_id = 103;",
                "6": "DELETE FROM enrollments WHERE grade < 80;",
            },
        },
        {
            "student_name": "Juan Dela Cruz",
            "student_id": "2024-00102",
            "pages": [{"path": str(s2_p1), "rotation": 0}, {"path": str(s2_p2), "rotation": 0}],
            "sql": {
                "1": "SELECT first_name, last_name, gpa FROM students WHERE course = 'BSIT';",
                "2": "SELECT course, COUNT(*) FROM students GROUP BY course;",
                "3": "SELECT s.first_name, s.last_name, e.grade FROM students s JOIN enrollments e ON s.student_id = e.student_id WHERE e.grade > 90;",
                "4": "INSERT INTO courses VALUES ('IT22', 'Mobile Programming', 3);",
                "5": "UPDATE students SET gpa = 1.75;",
                "6": "DELETE FROM enrollments WHERE grade < 80;",
            },
        },
        {
            "student_name": "Pedro Penduko",
            "student_id": "2024-00103",
            "pages": [{"path": str(s3_p1), "rotation": 0}, {"path": str(s3_p2), "rotation": 0}],
            "sql": {
                "1": "SELCT * FORM students WHERE course = 'BSIT';",
                "2": "SELECT COUNT(*) FROM students;",
                "3": "SELECT * FROM students, enrollments WHERE grade >= 90;",
                "4": "INSERT courses VALUES ('IT22', 'Mobile Programming', 3);",
                "5": "UPDATE students SET gpa = 1.75 WHERE student_id = 103;",
                "6": "",
            },
        },
    ]


def load_demo_workspace(service: ExamService) -> tuple[ClassRoom, Exam]:
    """Create a complete sample class, upload sample DOCX exam, populate verified answer key,
    and grade 3 multi-page student booklets using the real hybrid/SQLite sandbox engine."""
    docx_path = generate_sample_problem_docx()
    booklets = generate_sample_multipage_booklets()

    classroom = service.create_class(
        name="IT14L - Database Management Systems",
        section="BSIT 2A - MWF 10:00 AM",
        term="1st Semester 2026-2027",
        instructor="Prof. Kate Stefunny",
        description="MySQL practical lab examination demo class with multi-page booklets.",
    )
    assert classroom.id is not None

    exam, questions, _ = service.upload_and_extract_problem(
        class_id=classroom.id,
        file_paths=[str(docx_path)],
        exam_title="Midterm MySQL Lab Exam",
    )
    assert exam.id is not None

    # Populate verified schema + answer keys
    exam.schema_sql = SAMPLE_SCHEMA_SQL
    exam.seed_sql = SAMPLE_SEED_SQL
    exam.answer_key_generated = True
    service.db.update_exam(exam)

    for q in questions:
        info = SAMPLE_ANSWER_KEYS.get(q.question_number)
        if info:
            q.answer_sql = info["sql"]
            q.alt_answers = info["alts"]
            q.explanation = info["explanation"]
    service.db.replace_questions(exam.id, questions)

    # Scan & grade all 3 sample multi-page booklets
    for stu in booklets:
        service.scan_and_grade_booklet(
            exam_id=exam.id,
            page_files=stu["pages"],
            student_name=stu["student_name"],
            student_id=stu["student_id"],
            manual_sql_by_qnum=stu["sql"],
        )

    return classroom, service.db.get_exam(exam.id) or exam
