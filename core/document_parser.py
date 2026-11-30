"""Document parsing (Image, PDF, DOCX, DOC) and offline question/booklet extraction."""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageEnhance, ImageOps
from docx import Document as DocxDocument
from docx.document import Document as _DocxDocType
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from core.config import (
    SUPPORTED_DOC_EXTS,
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_PDF_EXTS,
)
from core.sql_key_generator import clean_ocr_sql_text


@dataclass
class ExtractedProblemDraft:
    exam_title: str = ""
    raw_text: str = ""
    schema_description: str = ""
    schema_sql: str = ""
    seed_sql: str = ""
    questions: list[dict] = field(default_factory=list)
    embedded_images: list[tuple[str, bytes]] = field(default_factory=list)
    source_summary: str = ""


# ------------------------------------------------------------------
# Image helpers
# ------------------------------------------------------------------
def preprocess_image_bytes(
    image_path: str | Path,
    rotation: int = 0,
    max_dim: int = 1600,
    enhance_handwriting: bool = False,
    jpeg_quality: int = 84,
) -> tuple[bytes, str]:
    """Load, orient, optionally rotate/enhance, and encode an image to JPEG bytes."""
    path = Path(image_path)
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        if rotation % 360 != 0:
            # PIL rotate is counter-clockwise; negate for intuitive clockwise degrees
            img = img.rotate(-(rotation % 360), expand=True)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")

        w, h = img.size
        if max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)

        if enhance_handwriting:
            img = ImageEnhance.Contrast(img).enhance(1.2)
            img = ImageEnhance.Sharpness(img).enhance(1.25)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        return buf.getvalue(), "image/jpeg"


def save_rotated_image(image_path: str | Path, clockwise_degrees: int = 90) -> None:
    """Rotate an image file in place by clockwise degrees."""
    path = Path(image_path)
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        rotated = img.rotate(-(clockwise_degrees % 360), expand=True)
        rotated.save(path)


_RAPIDOCR_INSTANCE = None

_WINRT_OCR_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $ocr) { exit 2 }
$path = $env:SQLCHECK_OCR_PATH
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$result = Await ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($ln in $result.Lines) { [Console]::WriteLine($ln.Text) }
"""


def run_windows_winrt_ocr(image_path: str | Path) -> str:
    """Fast (~0.3s) built-in Windows 10/11 WinRT OCR engine — works offline with zero extra binaries."""
    if not sys.platform.startswith("win"):
        return ""
    p = Path(image_path).resolve()
    if not p.exists():
        return ""
    try:
        env = dict(os.environ)
        env["SQLCHECK_OCR_PATH"] = str(p)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINRT_OCR_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=25,
            creationflags=flags,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        return ""
    return ""


def run_local_rapidocr(image_path: str | Path) -> str:
    """Cross-platform offline OCR using RapidOCR (ONNX) with reading-order line reconstruction."""
    global _RAPIDOCR_INSTANCE
    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
    except ImportError:
        return ""

    try:
        if _RAPIDOCR_INSTANCE is None:
            _RAPIDOCR_INSTANCE = RapidOCR(use_cls=False, intra_op_num_threads=4)

        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img).convert("RGB")
            arr = np.array(img)

        res, _ = _RAPIDOCR_INSTANCE(arr)
        if not res:
            return ""

        items: list[tuple[float, float, float, str]] = []
        for entry in res:
            box, text = entry[0], str(entry[1]).strip()
            if not text:
                continue
            ys = [pt[1] for pt in box]
            xs = [pt[0] for pt in box]
            y_mid = (min(ys) + max(ys)) / 2.0
            h = max(8.0, max(ys) - min(ys))
            x_left = min(xs)
            items.append((y_mid, x_left, h, text))

        items.sort(key=lambda t: (t[0], t[1]))
        lines: list[list[tuple[float, float, float, str]]] = []
        for item in items:
            y_mid, x_left, h, text = item
            if lines:
                last_line = lines[-1]
                avg_y = sum(t[0] for t in last_line) / len(last_line)
                avg_h = sum(t[2] for t in last_line) / len(last_line)
                if abs(y_mid - avg_y) <= max(10.0, avg_h * 0.6):
                    last_line.append(item)
                    continue
            lines.append([item])

        reconstructed: list[str] = []
        for ln in lines:
            ln.sort(key=lambda t: t[1])
            reconstructed.append(" ".join(t[3] for t in ln))
        return "\n".join(reconstructed).strip()
    except Exception:
        return ""


def run_handwriting_ocr_offline(image_path: str | Path) -> str:
    """Offline OCR for handwritten student booklets: prefers RapidOCR (handles cursive/handwriting
    far better than Windows WinRT OCR, which is printed-text only)."""
    text = run_local_rapidocr(image_path)
    if text:
        return text
    return run_local_tesseract(image_path)


def clean_handwritten_ocr_sql(text: str) -> str:
    """Gentle cleanup for common offline OCR noise on handwritten MySQL lines."""
    if not text:
        return ""
    out = text
    fixes = [
        (r"\b(?:SELEUT|SEUET|SELEGT|SELEC[T7]|5ELECT)\b", "SELECT"),
        (r"\b(?:FRom|FR0M|FRoM)\s*(?=[a-zA-Z_])", "FROM "),
        (r"\b(?:WtERE|hHERE|WH3RE|WHER[E3])\s*(?=[a-zA-Z_])", "WHERE "),
        (r"\bORDER\s+RY\b", "ORDER BY"),
        (r"\bGROUP\s+RY\b", "GROUP BY"),
        (r"\b(?:ASL|ASU)\s*[;']?", "ASC;"),
        (r"\bUpPER\b", "UPPER"),
        (r"\bYEPR\b", "YEAR"),
        (r"\bRoUND\b", "ROUND"),
    ]
    for pat, rep in fixes:
        out = re.sub(pat, rep, out, flags=re.IGNORECASE)
    return out


def run_local_tesseract(image_path: str | Path) -> str:
    """Offline OCR chain: Windows WinRT OCR (~0.3s) -> RapidOCR (ONNX) -> system Tesseract."""
    text = run_windows_winrt_ocr(image_path)
    if text:
        return text

    text = run_local_rapidocr(image_path)
    if text:
        return text

    exe = shutil.which("tesseract")
    if not exe:
        return ""
    try:
        res = subprocess.run(
            [exe, str(image_path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        return ""
    return ""


# ------------------------------------------------------------------
# DOCX / DOC / PDF readers
# ------------------------------------------------------------------
def _iter_docx_blocks(parent: _DocxDocType) -> Iterable[Paragraph | Table]:
    body = parent.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, parent)
        elif isinstance(child, CT_Tbl):
            yield Table(child, parent)


def extract_docx_content(file_path: str | Path) -> tuple[str, list[tuple[str, bytes]]]:
    """Extract ordered paragraphs, tables, and embedded images from a .docx file."""
    path = Path(file_path)
    doc = DocxDocument(str(path))
    lines: list[str] = []

    for block in _iter_docx_blocks(doc):
        if isinstance(block, Paragraph):
            txt = block.text.strip()
            if txt:
                lines.append(txt)
        elif isinstance(block, Table):
            table_rows: list[str] = []
            for row in block.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    table_rows.append(" | ".join(cells))
            if table_rows:
                lines.append("\n".join(table_rows))

    embedded_images: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in zf.namelist():
                if name.startswith("word/media/"):
                    ext = Path(name).suffix.lower()
                    if ext in SUPPORTED_IMAGE_EXTS:
                        mime = "image/png" if ext == ".png" else "image/jpeg"
                        embedded_images.append((mime, zf.read(name)))
    except Exception:
        pass

    return "\n".join(lines), embedded_images


def extract_legacy_doc_content(file_path: str | Path) -> tuple[str, list[tuple[str, bytes]]]:
    """Extract text from a legacy .doc file (Word COM on Windows, with binary fallback)."""
    path = Path(file_path).resolve()
    # 1. Try converting via MS Word COM if available on Windows
    try:
        import win32com.client  # type: ignore

        word = win32com.client.Dispatch("Word.Application")
        word.Visible = False
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_docx = Path(tmpdir) / "converted.docx"
                doc = word.Documents.Open(str(path), ReadOnly=True)
                try:
                    # 16 = wdFormatDocumentDefault (.docx)
                    doc.SaveAs2(str(tmp_docx), FileFormat=16)
                finally:
                    doc.Close(False)
                if tmp_docx.exists():
                    return extract_docx_content(tmp_docx)
        finally:
            word.Quit()
    except Exception:
        pass

    # 2. Fallback: extract printable ASCII/UTF-16 text runs from OLE binary
    raw = path.read_bytes()
    ascii_chunks = re.findall(rb"[ -~\r\n\t]{12,}", raw)
    decoded = "\n".join(c.decode("latin-1", errors="ignore").strip() for c in ascii_chunks)
    # Filter obvious OLE header noise
    cleaned_lines = [
        ln.strip()
        for ln in decoded.splitlines()
        if ln.strip()
        and not ln.strip().startswith(("Root Entry", "WordDocument", "Microsoft Word", "SummaryInformation"))
    ]
    return "\n".join(cleaned_lines), []


def extract_pdf_content(file_path: str | Path) -> tuple[str, list[str]]:
    """Extract per-page text from a PDF file."""
    reader = PdfReader(str(file_path))
    page_texts: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        page_texts.append(txt)
    combined = "\n\n".join(
        f"--- Page {i} ---\n{t}" for i, t in enumerate(page_texts, start=1) if t
    )
    return combined, page_texts


def read_problem_files_locally(
    file_paths: list[str | Path],
    run_ocr: bool = True,
) -> tuple[str, list[tuple[str, bytes]], list[str]]:
    """Read uploaded problem files (image, PDF, DOCX, DOC) and gather text + media."""
    all_texts: list[str] = []
    media_parts: list[tuple[str, bytes]] = []
    notes: list[str] = []

    for fp in file_paths:
        p = Path(fp)
        ext = p.suffix.lower()
        if not p.exists():
            continue

        if ext in SUPPORTED_IMAGE_EXTS:
            img_bytes, mime = preprocess_image_bytes(p, max_dim=2048)
            media_parts.append((mime, img_bytes))
            ocr = run_local_tesseract(p) if run_ocr else ""
            if ocr:
                all_texts.append(ocr)
                notes.append(f"{p.name}: offline OCR extracted")
            else:
                notes.append(f"{p.name}: image ready for Vision AI")

        elif ext in SUPPORTED_PDF_EXTS:
            pdf_text, _ = extract_pdf_content(p)
            if pdf_text:
                all_texts.append(pdf_text)
            media_parts.append(("application/pdf", p.read_bytes()))
            notes.append(f"{p.name}: PDF loaded")

        elif ext == ".docx":
            doc_text, imgs = extract_docx_content(p)
            if doc_text:
                all_texts.append(doc_text)
            media_parts.extend(imgs)
            notes.append(f"{p.name}: DOCX parsed ({len(imgs)} embedded images)")

        elif ext == ".doc":
            doc_text, imgs = extract_legacy_doc_content(p)
            if doc_text:
                all_texts.append(doc_text)
            media_parts.extend(imgs)
            notes.append(f"{p.name}: legacy DOC parsed")

    return "\n\n".join(t for t in all_texts if t.strip()), media_parts, notes


# ------------------------------------------------------------------
# Offline Question, Points, and Schema Extractor
# ------------------------------------------------------------------
_POINTS_PATTERNS = [
    re.compile(
        r"[\(\[\{]\s*(\d+(?:\.\d+)?)\s*(?:pts?\.?|points?|marks?|score)\s*[\)\]\}]",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[-–—:]\s*|\b)(\d+(?:\.\d+)?)\s*(?:pts?\.?|points?|marks?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:points?|pts?\.?|worth|score)\s*[:=]\s*(\d+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
]

_QUESTION_START_RE = re.compile(
    r"^\s*(?:(?:Question|Problem|Item|Query|Task|Q)\s*#?\s*)?(\d{1,2}[a-zA-Z]?)\s*(?:[\.\)\:]|-\s)\s*(.+)$",
    re.IGNORECASE,
)

_SECTION_HEADER_RE = re.compile(
    r"^\s*(DQL|DML|DDL|TCL|DCL|Part\s+[A-Z0-9IVX]+|Section\s+[A-Z0-9IVX]+)\b(?:\s*[\(\-:].*)?$",
    re.IGNORECASE,
)

_EACH_POINTS_RE = re.compile(
    r"each\s+(?:question|item|problem|query)\s+(?:is\s+worth|carries|has|=|:)?\s*(\d+(?:\.\d+)?)\s*(?:pts?\.?|points?|marks?)",
    re.IGNORECASE,
)


def classify_sql_question_type(prompt: str, section_hint: str = "") -> str:
    low = prompt.lower()
    sec = section_hint.upper()
    if any(k in low for k in ("create table", "create a table", "define a table", "create database")):
        return "DDL/CREATE"
    if any(k in low for k in ("alter table", "add column", "add a column", "modify column", "rename column", "drop column")):
        return "DDL/ALTER"
    if any(k in low for k in ("drop table", "truncate", "delete the table")):
        return "DDL/DROP"
    if any(k in low for k in ("create view", "create a view")):
        return "VIEW"
    if any(k in low for k in ("delete ", "remove all ", "remove the record", "remove students", "remove rows")):
        return "DML/DELETE"
    if any(k in low for k in ("insert ", "add a new record", "add a record", "insert a new", "insert into", "add payment", "add lab payment")):
        return "DML/INSERT"
    if any(k in low for k in (
        "update ", "change the ", "change only ", "modify the ", "increase ",
        "set the ", "raise ", "reduce ", "subtract ", "edit contact",
        "edit payment", "edit existing", "edit customer",
    )) or (sec == "DML" and any(k in low for k in ("add ", "then add", "edit "))):
        return "DML/UPDATE"
    if any(k in low for k in ("subquery", "nested", "above average", "higher than the average", "greater than the average")):
        return "SUBQUERY"
    if any(k in low for k in ("join", "together with", "along with their", "matching", "from both", "and their corresponding")):
        return "JOIN"
    if any(k in low for k in ("count", "total number", "average", "avg", "sum", "highest", "lowest", "maximum", "minimum", "group by", "having", "per ", "for each ")):
        return "AGGREGATE"
    return "SELECT"


def _normalize_ocr_question_prefix(line: str, expected_next_num: int | None = None) -> str:
    """Fix common OCR confusions on numbered list prefixes (e.g., 'IO.' -> '10.', 'S.' -> '5.', 'B.' -> '8.')."""
    line = re.sub(r"^\s*[Il1][O0o]\s*([\.\)\:])", r"10\1", line)
    line = re.sub(r"^\s*[Il]\s*([\.\)])\s+(?=[A-Z])", r"1\1 ", line)
    # Single-letter OCR lookalikes for digits when followed by ". <Capitalized>" (e.g., "S. Countries... (3 points)")
    lookalike_map = {"S": "5", "B": "8", "G": "6", "Z": "2", "O": "0"}
    m = re.match(r"^\s*([SBGZO])\s*([\.\)])\s+([A-Z].+)$", line)
    if m:
        mapped = lookalike_map[m.group(1)]
        rest = m.group(3)
        # Apply if it matches the expected sequential number OR clearly carries a points tag / SQL keywords
        if (
            (expected_next_num is not None and int(mapped) == expected_next_num)
            or re.search(r"\(\s*\d+\s*(?:pts?|points?)\s*\)", rest, re.I)
            or re.search(r"\b(?:From|Insert|Update|Delete|Select|Display|Show)\b", rest)
        ):
            line = f"{mapped}{m.group(2)} {rest}"
    return line


def extract_points_from_text(text: str, default_points: float = 5.0) -> tuple[float, str]:
    """Extract point value and return (points, cleaned_text_without_points_tag)."""
    for pat in _POINTS_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                pts = float(m.group(1))
                if 0 < pts <= 200:
                    cleaned = (text[: m.start()] + " " + text[m.end() :]).strip()
                    cleaned = re.sub(r"\s+([\.,;:])", r"\1", cleaned)
                    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—:")
                    return pts, cleaned
            except ValueError:
                pass
    # Strip garbled OCR points tag like "(S points)" so fallback section points apply cleanly
    garbled = re.search(r"[\(\[]\s*[A-Za-z]\s*(?:pts?\.?|points?|marks?)\s*[\)\]]", text, re.I)
    if garbled:
        cleaned = (text[: garbled.start()] + " " + text[garbled.end() :]).strip()
        cleaned = re.sub(r"\s+([\.,;:])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—:")
        return default_points, cleaned
    return default_points, text.strip()


def _extract_ddl_blocks(text: str) -> str:
    blocks = re.findall(
        r"CREATE\s+TABLE\s+[^;]+?;",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return "\n\n".join(b.strip() for b in blocks)


def _extract_insert_blocks(text: str) -> str:
    blocks = re.findall(
        r"INSERT\s+INTO\s+[^;]+?;",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return "\n".join(b.strip() for b in blocks)


def parse_problem_text_offline(raw_text: str, fallback_title: str = "MySQL Laboratory Exam") -> ExtractedProblemDraft:
    """Parse exam title, database schema, sections, and numbered questions + points without an LLM."""
    draft = ExtractedProblemDraft(raw_text=raw_text)
    if not raw_text.strip():
        draft.exam_title = fallback_title
        return draft

    lines = [ln.rstrip() for ln in raw_text.splitlines()]
    non_empty = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("--- Page")]

    # Detect exam title from top 1-2 non-schema, non-question header lines
    title_parts: list[str] = []
    for ln in non_empty[:4]:
        low_ln = ln.lower()
        if (
            _QUESTION_START_RE.match(ln)
            or _SECTION_HEADER_RE.match(ln)
            or low_ln.startswith(("table", "schema", "create table", "direction", "instruction", "note", "import ", "complete "))
        ):
            break
        if 3 <= len(ln) <= 95:
            title_parts.append(ln.strip("#* "))
            if len(title_parts) == 2:
                break
    draft.exam_title = " - ".join(title_parts) if title_parts else fallback_title

    draft.schema_sql = _extract_ddl_blocks(raw_text)
    draft.seed_sql = _extract_insert_blocks(raw_text)

    questions: list[dict] = []
    schema_lines: list[str] = []
    current_q: dict | None = None
    in_questions = False
    current_section = ""
    sections_seen: list[str] = []
    section_default_pts: float | None = None

    table_def_re = re.compile(
        r"^(?:table\s*:?\s*)?[a-zA-Z_]\w*\s*\([^)]{4,}\)\s*$", re.IGNORECASE
    )

    for raw_ln in lines:
        expected_next: int | None = None
        if current_q is not None and str(current_q.get("raw_num", "")).isdigit():
            expected_next = int(current_q["raw_num"]) + 1
        elif questions and questions[-1].get("section") == current_section and str(questions[-1].get("raw_num", "")).isdigit():
            expected_next = int(questions[-1]["raw_num"]) + 1
        elif current_section:
            expected_next = 1
        ln = _normalize_ocr_question_prefix(raw_ln.strip(), expected_next_num=expected_next)
        if not ln or ln.startswith("--- Page"):
            continue

        # Detect section headers like "DQL (30 minutes, 30 points)" or "DML (25 minutes, 20 points)"
        sec_m = _SECTION_HEADER_RE.match(ln)
        if sec_m and len(ln) <= 65:
            if current_q is not None:
                questions.append(current_q)
                current_q = None
            current_section = re.sub(r"\s+", " ", sec_m.group(1)).strip().upper()
            if current_section not in sections_seen:
                sections_seen.append(current_section)
            section_default_pts = None
            schema_lines.append(ln)
            continue

        # Detect section-level rule like "Each question is worth 2 points."
        each_m = _EACH_POINTS_RE.search(ln)
        if each_m:
            try:
                section_default_pts = float(each_m.group(1))
            except ValueError:
                pass
            if current_q is None:
                schema_lines.append(ln)
                continue

        m = _QUESTION_START_RE.match(ln)
        if m:
            q_num = m.group(1)
            body = m.group(2).strip()
            # Guard against false positives like "10 Main Road" or "2024 orders" inside a sentence
            if not body or not re.match(r"^[A-Za-z`\"'(]", body):
                if in_questions and current_q is not None:
                    current_q["prompt_text"] += " " + ln
                else:
                    schema_lines.append(ln)
                continue

            if not in_questions and table_def_re.match(body) and "write" not in body.lower() and "display" not in body.lower() and "create" not in body.lower():
                schema_lines.append(ln)
                continue

            if current_q is not None:
                questions.append(current_q)

            # Auto-repair consecutive OCR duplicate digits within the same section (e.g., 5 -> 5 becomes 5 -> 6)
            if (
                q_num.isdigit()
                and questions
                and questions[-1].get("section") == current_section
                and str(questions[-1].get("raw_num", "")).isdigit()
                and int(q_num) == int(questions[-1]["raw_num"])
            ):
                q_num = str(int(q_num) + 1)

            in_questions = True
            fallback_pts = section_default_pts if section_default_pts is not None else 5.0
            pts, cleaned_body = extract_points_from_text(body, default_points=-1.0)
            has_explicit = pts > 0
            if not has_explicit:
                pts = fallback_pts
                cleaned_body = body
            elif section_default_pts is None:
                # Remember section's point value in case OCR blurs "(3 points)" on a later item
                section_default_pts = pts

            current_q = {
                "raw_num": q_num,
                "section": current_section,
                "prompt_text": cleaned_body,
                "points": pts,
                "has_explicit_points": has_explicit,
            }
        else:
            if in_questions and current_q is not None:
                if not current_q.get("has_explicit_points"):
                    pts_found, cleaned_ln = extract_points_from_text(ln, default_points=-1.0)
                    if pts_found > 0:
                        current_q["points"] = pts_found
                        current_q["has_explicit_points"] = True
                        if cleaned_ln:
                            current_q["prompt_text"] += " " + cleaned_ln
                        continue
                if re.match(r"^(?:total\s*(?:points|score)?|end\s+of\s+exam|---)", ln, re.I):
                    continue
                current_q["prompt_text"] += " " + ln
            else:
                schema_lines.append(ln)

    if current_q is not None:
        questions.append(current_q)

    # Determine whether question numbers repeat across sections (e.g. DQL 1-10 + DML 1-10)
    raw_nums = [q["raw_num"] for q in questions]
    has_duplicate_nums = len(raw_nums) != len(set(raw_nums))
    use_section_prefix = has_duplicate_nums or len(sections_seen) > 1

    cleaned_questions: list[dict] = []
    for idx, q in enumerate(questions, start=1):
        prompt = clean_ocr_sql_text(re.sub(r"\s{2,}", " ", q["prompt_text"]).strip())
        if not q.get("has_explicit_points"):
            pts_found, prompt_no_pts = extract_points_from_text(prompt, default_points=-1.0)
            if pts_found > 0:
                q["points"] = pts_found
                prompt = prompt_no_pts

        sec = q.get("section", "")
        qnum = f"{sec}-{q['raw_num']}" if (use_section_prefix and sec) else str(q["raw_num"] or idx)
        cleaned_questions.append(
            {
                "question_number": qnum,
                "prompt_text": prompt,
                "points": float(q["points"]),
                "question_type": classify_sql_question_type(prompt, section_hint=sec),
            }
        )

    draft.questions = cleaned_questions
    draft.schema_description = "\n".join(schema_lines).strip()
    return draft


# ------------------------------------------------------------------
# Multi-Set Exam Auto-Detection (Header + Content Fingerprinting)
# ------------------------------------------------------------------
_SQL_STOPWORDS = {
    "select", "from", "where", "order", "group", "by", "having", "asc", "desc",
    "insert", "into", "values", "update", "set", "delete", "create", "table",
    "alter", "drop", "join", "inner", "left", "right", "on", "as", "and", "or",
    "not", "null", "is", "in", "like", "between", "distinct", "limit", "count",
    "sum", "avg", "min", "max", "round", "the", "for", "with", "show", "list",
    "display", "sort", "use", "only", "verify", "then", "its", "that", "each",
    "question", "points", "point", "pts", "record", "absence", "original",
    "using", "all", "every", "per", "two", "decimals", "number", "ascending",
    "descending", "by", "of", "to", "a", "an", "it", "is", "are", "was",
}


def detect_exam_set_from_text(
    text: str,
    available_sets: list[str] | None = None,
) -> tuple[str | None, str]:
    """Detect explicit 'Set A', 'Set B', 'Version C', etc. without confusing SQL 'SET col = val'."""
    if not text or not text.strip():
        return None, ""

    allowed = {s.strip().upper() for s in (available_sets or ["A", "B", "C", "D", "E", "F"])}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # Priority 1: Top header lines (first 14 lines of document / page 1)
    # Pattern matches: "Set A", "SET-B", "Set: B", "SetA", "Exam Set B", "Form B", "Version A"
    # Negative lookahead (?!\s*=) prevents matching SQL "UPDATE t SET a = 1"
    header_pat = re.compile(
        r"(?<!UPDATE\s)(?:\b(?:exam\s+)?(?:set|form|version|type)\s*[:\-]?\s*([A-Z])\b(?!\s*=)|\bset([A-Z])\b(?!\s*=))",
        re.IGNORECASE,
    )

    def _scan_lines(subset: list[str], location_label: str) -> tuple[str | None, str]:
        for ln in subset:
            # Skip lines that clearly look like SQL UPDATE ... SET statements
            if re.search(r"\bUPDATE\b.+\bSET\b", ln, re.I) or re.match(r"^\s*SET\s+\w+\s*=", ln, re.I):
                continue
            for m in header_pat.finditer(ln):
                letter = (m.group(1) or m.group(2) or "").upper()
                if letter in allowed:
                    return letter, f"Detected 'Set {letter}' in {location_label}"
        return None, ""

    found, reason = _scan_lines(lines[:14], "booklet/document header")
    if found:
        return found, reason
    return _scan_lines(lines[14:], "document text")


def _extract_discriminative_tokens(text: str) -> set[str]:
    toks: set[str] = set()
    for t in re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower()):
        if t in _SQL_STOPWORDS:
            continue
        toks.add(t)
    return toks


def detect_exam_set_by_content(
    student_texts: list[str],
    questions_by_set: dict[str, list],
) -> tuple[str, str]:
    """Identify which Exam Set (A, B, C...) a student answered by comparing booklet SQL/text
    against each set's unique literals, functions, columns, and questions."""
    non_empty_sets = {s: qs for s, qs in questions_by_set.items() if qs}
    if not non_empty_sets:
        return "A", "Defaulted to Set A (no sets configured)"
    if len(non_empty_sets) == 1:
        only_set = next(iter(non_empty_sets.keys()))
        return only_set, f"Only Set {only_set} has questions configured"

    student_blob = "\n".join(t for t in student_texts if t)
    student_tokens = _extract_discriminative_tokens(student_blob)
    if not student_tokens:
        first_set = sorted(non_empty_sets.keys())[0]
        return first_set, f"No text extracted; defaulted to Set {first_set}"

    # Build token sets per exam set
    tokens_per_set: dict[str, set[str]] = {}
    for s_lbl, qs in non_empty_sets.items():
        bag: set[str] = set()
        for q in qs:
            bag |= _extract_discriminative_tokens(getattr(q, "prompt_text", ""))
            bag |= _extract_discriminative_tokens(getattr(q, "answer_sql", ""))
            for alt in getattr(q, "alt_answers", []) or []:
                bag |= _extract_discriminative_tokens(alt)
        tokens_per_set[s_lbl] = bag

    # Score each set: exclusive tokens (appearing ONLY in this set) get weight 3, shared get weight 1
    scores: dict[str, int] = {}
    matched_exclusive: dict[str, list[str]] = {}
    for s_lbl, bag in tokens_per_set.items():
        other_union: set[str] = set()
        for o_lbl, o_bag in tokens_per_set.items():
            if o_lbl != s_lbl:
                other_union |= o_bag
        exclusive = bag - other_union
        excl_hits = sorted(student_tokens & exclusive)
        shared_hits = student_tokens & (bag - exclusive)
        scores[s_lbl] = len(excl_hits) * 3 + len(shared_hits)
        matched_exclusive[s_lbl] = excl_hits[:5]

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    best_set, best_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0

    if best_score == 0:
        first_set = sorted(non_empty_sets.keys())[0]
        return first_set, f"Could not distinguish set from text; defaulted to Set {first_set}"

    hits_preview = ", ".join(matched_exclusive[best_set])
    if hits_preview:
        return (
            best_set,
            f"Auto-detected Set {best_set} from booklet SQL content ({hits_preview}; score {best_score} vs {second_score})",
        )
    return best_set, f"Auto-detected Set {best_set} by content similarity (score {best_score} vs {second_score})"


# ------------------------------------------------------------------
# Multi-page Booklet Offline Parser (Text / OCR -> per-question SQL)
# ------------------------------------------------------------------
_ANSWER_HEADER_RE = re.compile(
    r"^\s*(?:(?:Answer|Ans|Question|Query|Item|Problem|No\.?|Q|#)\s*#?\s*)?((?:(?:DQL|DML|DDL|Part\s*[A-Z])\s*[-:]\s*)?\d+[a-zA-Z]?)\s*(?:[\.\)\:\-]|(?:\s+(?=(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|SHOW|USE|WITH)\b)))\s*(.*)$",
    re.IGNORECASE,
)


def parse_multipage_booklet_text_offline(
    page_texts: list[str],
    expected_question_numbers: list[str],
    available_sets: list[str] | None = None,
) -> dict:
    """Parse student info, exam set label, and per-question SQL statements across multiple pages.

    Supports answers split across page breaks AND section-based numbering (DQL-1..10, DML-1..10).
    """
    student_name = ""
    student_id = ""
    detected_set, set_reason = detect_exam_set_from_text(
        "\n".join(page_texts), available_sets=available_sets
    )
    expected_set = {str(n).strip().lower(): str(n).strip() for n in expected_question_numbers}

    answers_map: dict[str, list[str]] = {str(n): [] for n in expected_question_numbers}
    answer_pages: dict[str, list[int]] = {str(n): [] for n in expected_question_numbers}
    current_qnum: str | None = None
    active_section = ""

    for page_idx, text in enumerate(page_texts, start=1):
        if not text or not text.strip():
            continue
        for raw_ln in text.splitlines():
            ln = _normalize_ocr_question_prefix(raw_ln.strip())
            if not ln:
                continue

            if page_idx == 1:
                m_name = re.match(r"^(?:Student\s*)?Name\s*[:\-]\s*(.+)$", ln, re.I)
                if m_name and not student_name:
                    student_name = m_name.group(1).strip()
                    continue
                m_id = re.match(r"^(?:Student\s*)?(?:ID|No\.?|Number)\s*[:\-]\s*(.+)$", ln, re.I)
                if m_id and not student_id:
                    student_id = m_id.group(1).strip()
                    continue
                if re.match(r"^(?:Section|Class|Date|Course|Subject|Page\s+\d+|Exam\s+Set|Set\s*[:\-]?\s*[A-Z])\s*[:\-]?.*$", ln, re.I) and "=" not in ln:
                    continue

            if re.match(r"^(?:Page\s*\d+(?:\s*of\s*\d+)?|\(continued\)|cont\.?)$", ln, re.I):
                continue

            sec_m = _SECTION_HEADER_RE.match(ln)
            if sec_m and len(ln) <= 45 and not re.search(r"\b(SELECT|INSERT|UPDATE|DELETE)\b", ln, re.I):
                active_section = re.sub(r"\s+", " ", sec_m.group(1)).strip().lower()
                continue

            m_ans = _ANSWER_HEADER_RE.match(ln)
            if m_ans:
                cand_raw = re.sub(r"\s+", "", m_ans.group(1)).strip().lower()
                rest = m_ans.group(2).strip()
                resolved_key = None
                if cand_raw in expected_set:
                    resolved_key = expected_set[cand_raw]
                elif active_section and f"{active_section}-{cand_raw}" in expected_set:
                    resolved_key = expected_set[f"{active_section}-{cand_raw}"]
                else:
                    # Try matching suffix (e.g., student wrote "1." when exam has "DQL-1")
                    for exp_low, exp_orig in expected_set.items():
                        if exp_low.endswith(f"-{cand_raw}") and not answers_map[exp_orig]:
                            resolved_key = exp_orig
                            break
                if resolved_key is not None:
                    current_qnum = resolved_key
                    if page_idx not in answer_pages[current_qnum]:
                        answer_pages[current_qnum].append(page_idx)
                    if rest:
                        answers_map[current_qnum].append(rest)
                    continue

            if current_qnum is not None:
                # If previous answer ended with ';' and this line starts a brand new SQL statement
                # (e.g. OCR missed "2." before "SELECT ..."), advance to the next expected question!
                prev_joined = "\n".join(answers_map[current_qnum]).strip()
                if prev_joined.endswith(";") and re.match(
                    r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", ln, re.I
                ):
                    try:
                        cur_idx = expected_question_numbers.index(current_qnum)
                        if cur_idx + 1 < len(expected_question_numbers):
                            current_qnum = expected_question_numbers[cur_idx + 1]
                            if page_idx not in answer_pages[current_qnum]:
                                answer_pages[current_qnum].append(page_idx)
                    except ValueError:
                        pass
                answers_map[current_qnum].append(ln)
                if page_idx not in answer_pages[current_qnum]:
                    answer_pages[current_qnum].append(page_idx)

    extracted: list[dict] = []
    for qnum in expected_question_numbers:
        key = str(qnum)
        sql = "\n".join(answers_map.get(key, [])).strip()
        pgs = answer_pages.get(key, [])
        if not pgs:
            page_label = ""
        elif len(pgs) == 1:
            page_label = f"Page {pgs[0]}"
        else:
            page_label = f"Pages {pgs[0]}-{pgs[-1]}"
        extracted.append(
            {
                "question_number": key,
                "extracted_sql": sql,
                "source_pages": page_label,
                "legibility_note": "",
            }
        )

    return {
        "student_name": student_name,
        "student_id": student_id,
        "detected_set": detected_set,
        "set_detection_reason": set_reason,
        "answers": extracted,
    }
