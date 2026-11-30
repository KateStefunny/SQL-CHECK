"""Export exam result summaries to Excel (.xlsx), CSV (.csv), and printable HTML."""
from __future__ import annotations

import csv
import html
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.config import EXPORTS_DIR, ensure_directories
from core.models import ExamSummary


def _safe_filename(text: str) -> str:
    clean = "".join(c if c.isalnum() or c in "-_" else "_" for c in text.strip())
    return clean[:45] or "exam_summary"


def _default_export_path(summary: ExamSummary, ext: str) -> Path:
    ensure_directories()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"{_safe_filename(summary.class_name)}_{_safe_filename(summary.exam_title)}_{stamp}.{ext}"
    return EXPORTS_DIR / fname


def export_summary_to_csv(summary: ExamSummary, output_path: str | Path | None = None) -> Path:
    """Export student scores matrix and summary to CSV."""
    path = Path(output_path) if output_path else _default_export_path(summary, "csv")
    path.parent.mkdir(parents=True, exist_ok=True)

    q_headers = [
        (f"[Set {qa.set_label}] Q{qa.question_number} ({qa.max_points:g} pts)" if summary.set_count > 1 else f"Q{qa.question_number} ({qa.max_points:g} pts)")
        for qa in summary.question_analytics
    ]
    headers = [
        "Rank",
        "Student ID",
        "Student Name",
        "Exam Set",
        "Pages Scanned",
        *q_headers,
        "Total Score",
        "Max Points",
        "Percentage (%)",
        "Status",
        "Scanned At",
    ]

    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Class", summary.class_name, "Section", summary.class_section])
        writer.writerow(["Exam", summary.exam_title, "Sets", summary.set_count, "Max Points", summary.max_points])
        writer.writerow([
            "Students Scanned", summary.total_students,
            "Average", f"{summary.average_score} ({summary.average_percentage}%)",
            "Pass Rate", f"{summary.pass_rate}%",
        ])
        writer.writerow([])
        writer.writerow(headers)

        for rank, sub in enumerate(summary.submissions, start=1):
            ans_by_qid = {a.question_id: a.score for a in sub.answers}
            q_scores = [
                ans_by_qid.get(qa.question_id, "" if qa.set_label != sub.exam_set else 0.0)
                for qa in summary.question_analytics
            ]
            writer.writerow([
                rank,
                sub.student_id,
                sub.student_name,
                f"Set {sub.exam_set}",
                sub.page_count,
                *q_scores,
                sub.total_score,
                sub.max_score,
                sub.percentage,
                "PASSED" if sub.percentage >= summary.passing_threshold else "FAILED",
                sub.scanned_at,
            ])

    return path


def export_summary_to_excel(summary: ExamSummary, output_path: str | Path | None = None) -> Path:
    """Export formatted 3-sheet Excel workbook: Summary, Student Results, Item Analysis."""
    path = Path(output_path) if output_path else _default_export_path(summary, "xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    sub_fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    pass_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    fail_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    title_font = Font(name="Calibri", size=15, bold=True, color="1E3A8A")
    bold_font = Font(name="Calibri", size=11, bold=True)
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    # Sheet 1: Summary Overview
    ws1 = wb.active
    ws1.title = "Summary"
    ws1["A1"] = f"MySQL Lab Exam Summary — {summary.exam_title}"
    ws1["A1"].font = title_font
    ws1["A2"] = f"Class: {summary.class_name} ({summary.class_section or 'All Sections'})"
    ws1["A3"] = f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}"

    kpis = [
        ("Total Students Scanned", summary.total_students),
        ("Total Booklet Pages Scanned", summary.total_pages_scanned),
        ("Maximum Possible Points", summary.max_points),
        ("Class Average Score", f"{summary.average_score} / {summary.max_points} ({summary.average_percentage}%)"),
        ("Median Score", summary.median_score),
        ("Highest Score", summary.highest_score),
        ("Lowest Score", summary.lowest_score),
        ("Passing Threshold", f"{summary.passing_threshold:g}%"),
        ("Passed / Failed", f"{summary.pass_count} Passed / {summary.fail_count} Failed ({summary.pass_rate}%)"),
    ]
    ws1["A5"] = "Metric"
    ws1["B5"] = "Value"
    for col in ("A5", "B5"):
        ws1[col].fill = header_fill
        ws1[col].font = header_font
    for idx, (k, v) in enumerate(kpis, start=6):
        ws1[f"A{idx}"] = k
        ws1[f"A{idx}"].font = bold_font
        ws1[f"B{idx}"] = v
        ws1[f"A{idx}"].border = border
        ws1[f"B{idx}"].border = border

    ws1["A17"] = "Score Bracket"
    ws1["B17"] = "Student Count"
    ws1["A17"].fill = header_fill
    ws1["A17"].font = header_font
    ws1["B17"].fill = header_fill
    ws1["B17"].font = header_font
    for idx, (bracket, cnt) in enumerate(summary.score_brackets.items(), start=18):
        ws1[f"A{idx}"] = bracket
        ws1[f"B{idx}"] = cnt
        ws1[f"A{idx}"].border = border
        ws1[f"B{idx}"].border = border

    ws1.column_dimensions["A"].width = 30
    ws1.column_dimensions["B"].width = 36

    # Sheet 2: Student Results Matrix
    ws2 = wb.create_sheet("Student Results")
    headers = [
        "Rank",
        "Student ID",
        "Student Name",
        "Set",
        "Pages",
        *[
            (f"[{qa.set_label}] Q{qa.question_number} ({qa.max_points:g})" if summary.set_count > 1 else f"Q{qa.question_number} ({qa.max_points:g})")
            for qa in summary.question_analytics
        ],
        "Total",
        "Max",
        "Percent %",
        "Status",
        "Scanned At",
    ]
    ws2.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws2.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    for rank, sub in enumerate(summary.submissions, start=1):
        ans_by_qid = {a.question_id: a.score for a in sub.answers}
        q_vals = [
            ans_by_qid.get(qa.question_id, "-" if qa.set_label != sub.exam_set else 0.0)
            for qa in summary.question_analytics
        ]
        passed = sub.percentage >= summary.passing_threshold
        row_data = [
            rank,
            sub.student_id,
            sub.student_name,
            f"Set {sub.exam_set}",
            sub.page_count,
            *q_vals,
            sub.total_score,
            sub.max_score,
            sub.percentage,
            "PASSED" if passed else "FAILED",
            sub.scanned_at,
        ]
        ws2.append(row_data)
        r_idx = ws2.max_row
        status_col = len(headers) - 1
        for c_idx in range(1, len(headers) + 1):
            cell = ws2.cell(row=r_idx, column=c_idx)
            cell.border = border
            if c_idx == status_col:
                cell.fill = pass_fill if passed else fail_fill
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="center")

    for col_idx in range(1, len(headers) + 1):
        ws2.column_dimensions[get_column_letter(col_idx)].width = 14
    ws2.column_dimensions["C"].width = 26
    ws2.column_dimensions[get_column_letter(len(headers))].width = 20

    # Sheet 3: Per-Question Item Analysis
    ws3 = wb.create_sheet("Item Analysis")
    ia_headers = [
        "Set",
        "Q#",
        "Question Prompt",
        "Max Pts",
        "Avg Score",
        "Mastery %",
        "Full Credit",
        "Partial",
        "Zero",
        "Most Common Issue",
    ]
    ws3.append(ia_headers)
    for col_idx in range(1, len(ia_headers) + 1):
        cell = ws3.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for qa in summary.question_analytics:
        ws3.append([
            f"Set {qa.set_label}",
            qa.question_number,
            qa.prompt_text,
            qa.max_points,
            qa.avg_score,
            qa.avg_percentage,
            qa.full_credit_count,
            qa.partial_credit_count,
            qa.zero_credit_count,
            qa.common_issue,
        ])
        r_idx = ws3.max_row
        for c_idx in range(1, len(ia_headers) + 1):
            c = ws3.cell(row=r_idx, column=c_idx)
            c.border = border
            if r_idx % 2 == 0:
                c.fill = sub_fill

    ws3.column_dimensions["A"].width = 8
    ws3.column_dimensions["B"].width = 48
    ws3.column_dimensions["C"].width = 10
    ws3.column_dimensions["D"].width = 12
    ws3.column_dimensions["E"].width = 12
    ws3.column_dimensions["F"].width = 12
    ws3.column_dimensions["G"].width = 10
    ws3.column_dimensions["H"].width = 10
    ws3.column_dimensions["I"].width = 36

    wb.save(path)
    return path


def export_summary_to_html(summary: ExamSummary, output_path: str | Path | None = None) -> Path:
    """Generate a clean printable HTML summary report."""
    path = Path(output_path) if output_path else _default_export_path(summary, "html")
    path.parent.mkdir(parents=True, exist_ok=True)

    student_rows = []
    for rank, sub in enumerate(summary.submissions, start=1):
        passed = sub.percentage >= summary.passing_threshold
        badge = (
            '<span class="badge pass">PASSED</span>'
            if passed
            else '<span class="badge fail">FAILED</span>'
        )
        ans_by_qid = {a.question_id: a.score for a in sub.answers}
        q_cells = "".join(
            f"<td>{('-' if qa.set_label != sub.exam_set else f'{ans_by_qid.get(qa.question_id, 0.0):g}')}</td>"
            for qa in summary.question_analytics
        )
        student_rows.append(
            f"<tr><td>{rank}</td><td>{html.escape(sub.student_id or '-')}</td>"
            f"<td><strong>{html.escape(sub.student_name)}</strong></td>"
            f"<td>Set {html.escape(sub.exam_set)}</td>"
            f"<td>{sub.page_count}</td>{q_cells}"
            f"<td><strong>{sub.total_score:g} / {sub.max_score:g}</strong></td>"
            f"<td>{sub.percentage:.1f}%</td><td>{badge}</td></tr>"
        )

    q_headers = "".join(
        f"<th>{html.escape(f'[{qa.set_label}] ' if summary.set_count > 1 else '')}Q{html.escape(qa.question_number)}<br><small>({qa.max_points:g}pt)</small></th>"
        for qa in summary.question_analytics
    )

    ia_rows = []
    for qa in summary.question_analytics:
        ia_rows.append(
            f"<tr><td><strong>{html.escape(f'Set {qa.set_label} ' if summary.set_count > 1 else '')}Q{html.escape(qa.question_number)}</strong></td>"
            f"<td>{html.escape(qa.prompt_text)}</td>"
            f"<td>{qa.avg_score:g} / {qa.max_points:g} ({qa.avg_percentage:.1f}%)</td>"
            f"<td>{qa.full_credit_count} / {qa.partial_credit_count} / {qa.zero_credit_count}</td>"
            f"<td>{html.escape(qa.common_issue)}</td></tr>"
        )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Exam Summary — {html.escape(summary.exam_title)}</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; color: #0f172a; margin: 28px; background: #f8fafc; }}
  .card {{ background: #fff; border-radius: 12px; padding: 20px; margin-bottom: 20px; box-shadow: 0 1px 4px rgba(15,23,42,.08); }}
  h1 {{ margin: 0 0 4px 0; color: #1e3a8a; font-size: 22px; }}
  .sub {{ color: #475569; margin-bottom: 16px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }}
  .kpi {{ background: #eff6ff; border-radius: 10px; padding: 14px; text-align: center; }}
  .kpi .val {{ font-size: 22px; font-weight: 700; color: #1e40af; }}
  .kpi .lbl {{ font-size: 12px; color: #475569; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; }}
  th {{ background: #1e3a8a; color: #fff; }}
  tr:nth-child(even) {{ background: #f8fafc; }}
  .badge {{ padding: 3px 8px; border-radius: 999px; font-weight: 600; font-size: 11px; }}
  .pass {{ background: #dcfce7; color: #166534; }}
  .fail {{ background: #fee2e2; color: #991b1b; }}
  @media print {{ body {{ background: #fff; margin: 12px; }} .card {{ box-shadow: none; border: 1px solid #cbd5e1; }} }}
</style>
</head>
<body>
  <div class="card">
    <h1>{html.escape(summary.exam_title)} — Results Summary</h1>
    <div class="sub">Class: {html.escape(summary.class_name)} {html.escape(f'({summary.class_section})' if summary.class_section else '')} &bull; Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}</div>
    <div class="kpis">
      <div class="kpi"><div class="val">{summary.total_students}</div><div class="lbl">Students ({summary.total_pages_scanned} pages)</div></div>
      <div class="kpi"><div class="val">{summary.average_percentage:.1f}%</div><div class="lbl">Class Avg ({summary.average_score:g}/{summary.max_points:g})</div></div>
      <div class="kpi"><div class="val">{summary.pass_rate:.1f}%</div><div class="lbl">Pass Rate ({summary.pass_count}P / {summary.fail_count}F)</div></div>
      <div class="kpi"><div class="val">{summary.highest_score:g} / {summary.lowest_score:g}</div><div class="lbl">Highest / Lowest</div></div>
    </div>
  </div>

  <div class="card">
    <h2>Student Scores Matrix</h2>
    <table>
      <thead>
        <tr><th>#</th><th>ID</th><th>Student Name</th><th>Set</th><th>Pages</th>{q_headers}<th>Total</th><th>%</th><th>Status</th></tr>
      </thead>
      <tbody>{''.join(student_rows) or '<tr><td colspan="9">No scanned submissions yet.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Question Item Analysis</h2>
    <table>
      <thead>
        <tr><th>Q#</th><th>Question</th><th>Average</th><th>Full / Partial / Zero</th><th>Common Mistake</th></tr>
      </thead>
      <tbody>{''.join(ia_rows)}</tbody>
    </table>
  </div>
</body>
</html>
"""
    path.write_text(doc, encoding="utf-8")
    return path
