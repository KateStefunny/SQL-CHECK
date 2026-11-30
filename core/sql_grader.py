"""Offline MySQL Answer Key generator, SQL parser/syntax checker,
SQLite/MySQL sandbox execution verifier, and Hybrid scoring engine."""
from __future__ import annotations

import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any

import sqlparse

from core.models import Question
from core.sql_key_generator import (
    generate_offline_answers,
    infer_tables_from_questions,
)


# ------------------------------------------------------------------
# Schema parsing & offline answer key synthesis
# ------------------------------------------------------------------
def extract_tables_from_schema(schema_text: str, schema_sql: str = "") -> dict[str, list[str]]:
    """Extract {table_name: [col1, col2, ...]} from CREATE TABLE DDL or shorthand descriptions."""
    tables: dict[str, list[str]] = {}

    combined = f"{schema_sql}\n{schema_text}"

    # 1. CREATE TABLE name (col1 TYPE, col2 TYPE, ...)
    for m in re.finditer(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?\s*\((.*?)\)\s*;",
        combined,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        tname = m.group(1)
        body = m.group(2)
        cols: list[str] = []
        for line in re.split(r",(?![^(]*\))", body):
            part = line.strip()
            if not part:
                continue
            low = part.lower()
            if low.startswith(("primary key", "foreign key", "constraint", "unique", "key ", "index ", "check")):
                continue
            col_m = re.match(r"`?(\w+)`?\s+\w+", part)
            if col_m:
                cols.append(col_m.group(1))
        if cols:
            tables[tname] = cols

    # 2. Shorthand: Table: students(student_id, first_name, last_name, gpa)
    for m in re.finditer(
        r"(?:Table\s*:?\s*)?`?([a-zA-Z_]\w*)`?\s*\(([^()\n]{4,250})\)",
        schema_text,
        flags=re.IGNORECASE,
    ):
        tname = m.group(1)
        if tname.lower() in {
            "select", "where", "varchar", "decimal", "numeric", "char", "int",
            "count", "sum", "avg", "min", "max", "points", "pts", "note", "example",
            "primary", "foreign", "references",
        }:
            continue
        raw_cols = [c.strip().strip("`") for c in m.group(2).split(",")]
        cols = []
        for rc in raw_cols:
            tok = re.match(r"([a-zA-Z_]\w*)", rc)
            if tok and tok.group(1).lower() not in {"pk", "fk", "primary", "foreign"}:
                cols.append(tok.group(1))
        if len(cols) >= 2 and tname not in tables:
            tables[tname] = cols

    return tables


def synthesize_ddl_and_seed(tables: dict[str, list[str]]) -> tuple[str, str]:
    """Generate simple runnable MySQL CREATE TABLE + INSERT seed statements from parsed tables."""
    if not tables:
        return "", ""
    ddl_parts: list[str] = []
    seed_parts: list[str] = []

    for tname, cols in tables.items():
        col_defs = []
        for idx, c in enumerate(cols):
            cl = c.lower()
            if idx == 0 and ("id" in cl or cl.endswith("_no")):
                col_defs.append(f"  {c} INT PRIMARY KEY")
            elif any(k in cl for k in ("price", "salary", "amount", "gpa", "grade", "rate", "fee", "total", "balance", "score")):
                col_defs.append(f"  {c} DECIMAL(10,2)")
            elif any(k in cl for k in ("age", "qty", "quantity", "units", "year", "count", "stock", "credits", "_id")):
                col_defs.append(f"  {c} INT")
            elif any(k in cl for k in ("date", "created", "hired", "enrolled")):
                col_defs.append(f"  {c} DATE")
            else:
                col_defs.append(f"  {c} VARCHAR(100)")
        ddl_parts.append(f"CREATE TABLE {tname} (\n" + ",\n".join(col_defs) + "\n);")

        # Seed 3 sample rows
        for row_i in range(1, 4):
            vals = []
            for idx, c in enumerate(cols):
                cl = c.lower()
                if idx == 0 and ("id" in cl or cl.endswith("_no")):
                    vals.append(str(row_i))
                elif cl.endswith("_id"):
                    vals.append(str(row_i))
                elif any(k in cl for k in ("gpa",)):
                    vals.append(str(round(1.25 + 0.5 * row_i, 2)))
                elif any(k in cl for k in ("price", "salary", "amount", "fee", "total", "balance")):
                    vals.append(str(1000 * row_i))
                elif any(k in cl for k in ("grade", "score")):
                    vals.append(str(75 + 8 * row_i))
                elif any(k in cl for k in ("age",)):
                    vals.append(str(18 + row_i))
                elif any(k in cl for k in ("qty", "quantity", "units", "stock", "credits")):
                    vals.append(str(3 * row_i))
                elif any(k in cl for k in ("year",)):
                    vals.append(str(row_i))
                elif any(k in cl for k in ("date", "created", "hired", "enrolled")):
                    vals.append(f"'2026-0{row_i}-15'")
                elif "status" in cl:
                    vals.append("'Active'" if row_i <= 2 else "'Inactive'")
                elif "course" in cl or "program" in cl:
                    vals.append("'BSIT'" if row_i <= 2 else "'BSCS'")
                elif "dept" in cl or "department" in cl:
                    vals.append("'IT'" if row_i <= 2 else "'CS'")
                else:
                    vals.append(f"'{c}_{row_i}'")
            col_csv = ", ".join(cols)
            val_csv = ", ".join(vals)
            seed_parts.append(f"INSERT INTO {tname} ({col_csv}) VALUES ({val_csv});")

    return "\n\n".join(ddl_parts), "\n".join(seed_parts)


def generate_answer_key_offline(
    schema_description: str,
    schema_sql: str,
    questions: list[Question],
) -> dict[str, Any]:
    """Context-aware offline MySQL answer key generator supporting DQL, aggregates, functions, and DML."""
    tables = extract_tables_from_schema(schema_description, schema_sql)
    inferred = infer_tables_from_questions(questions)
    for tname, cols in inferred.items():
        if tname not in tables:
            tables[tname] = cols
        else:
            for c in cols:
                if c not in tables[tname]:
                    tables[tname].append(c)
    if not tables:
        tables = {"students": ["student_id", "first_name", "last_name", "course", "gpa"]}

    if not schema_description.strip() and tables:
        schema_description = "\n".join(
            f"Table: {t}({', '.join(cols)})" for t, cols in tables.items()
        )

    gen_schema_sql = schema_sql.strip()
    if not gen_schema_sql:
        gen_schema_sql, gen_seed_sql = synthesize_ddl_and_seed(tables)
    else:
        _, gen_seed_sql = synthesize_ddl_and_seed(tables)

    answers_out = generate_offline_answers(questions, tables)
    return {
        "schema_description": schema_description,
        "schema_sql": gen_schema_sql,
        "seed_sql": gen_seed_sql,
        "answers": answers_out,
    }


# ------------------------------------------------------------------
# SQL Normalization, Syntax Validation, and Clause Extraction
# ------------------------------------------------------------------
_COMMON_TYPOS = {
    "SELCT": "SELECT",
    "SELEC": "SELECT",
    "SLECT": "SELECT",
    "FORM": "FROM",
    "FRON": "FROM",
    "WERE": "WHERE",
    "WHRE": "WHERE",
    "GROP": "GROUP",
    "ODER": "ORDER",
    "TABEL": "TABLE",
    "CREAT": "CREATE",
    "INSET": "INSERT",
    "UPDAT": "UPDATE",
    "DELET": "DELETE",
    "VALUS": "VALUES",
    "DISTINT": "DISTINCT",
    "JION": "JOIN",
}


def _extract_ordered_tables(sql: str) -> list[str]:
    """Extract unique table names in order of first appearance, ignoring string literals."""
    if not sql:
        return []
    no_strings = re.sub(r"'[^']*'|\"[^\"]*\"", " '' ", sql)
    tables: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        lo = name.lower()
        if lo.upper() not in _SQL_KEYWORDS and lo not in seen:
            seen.add(lo)
            tables.append(name)

    for m in re.finditer(
        r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?`?([a-zA-Z_]\w*)`?",
        no_strings,
        flags=re.IGNORECASE,
    ):
        _add(m.group(1))

    # Also capture comma-separated tables inside FROM clauses (e.g., FROM t1 a, t2 b WHERE ...)
    for m in re.finditer(
        r"\bFROM\s+([^;()]+?)(?=\b(?:WHERE|JOIN|INNER|LEFT|RIGHT|CROSS|FULL|ORDER|GROUP|HAVING|LIMIT|UNION)\b|;|$)",
        no_strings,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        for piece in m.group(1).split(","):
            tok = re.match(r"\s*`?([a-zA-Z_]\w*)`?", piece)
            if tok:
                _add(tok.group(1))

    return tables


def _table_stem(name: str) -> str:
    """Normalize common table naming conventions (tbl_employees / tblemployees / employees -> employee)."""
    s = name.lower().strip()
    s = re.sub(r"^(?:tbl_|tbl|tb_|t_)", "", s)
    s = s.replace("_", "")
    if len(s) > 4 and s.endswith("ies"):
        s = s[:-3] + "y"
    elif len(s) > 3 and s.endswith("s") and not s.endswith("ss"):
        s = s[:-1]
    return s


def _replace_table_refs(sql: str, mapping: dict[str, str]) -> str:
    """Replace table references in SQL (in table clauses and qualified table.col prefixes) without touching string literals."""
    if not sql or not mapping:
        return sql
    lower_map = {k.lower(): v for k, v in mapping.items()}

    # Split preserving quoted strings so literals like 'employees' are never modified
    parts = re.split(r"('(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\")", sql)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        if not seg:
            continue

        # 1. Replace table names directly following FROM / JOIN / INTO / UPDATE / TABLE
        def _repl_clause(m: re.Match[str]) -> str:
            prefix, quote1, ident, quote2 = m.group(1), m.group(2) or "", m.group(3), m.group(4) or ""
            rep = lower_map.get(ident.lower())
            if rep is None:
                return m.group(0)
            return f"{prefix}{quote1}{rep}{quote2}"

        seg = re.sub(
            r"(\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?)(`?)([a-zA-Z_]\w*)(`?)",
            _repl_clause,
            seg,
            flags=re.IGNORECASE,
        )

        # 2. Replace comma-separated table names inside FROM clauses
        def _repl_from_list(m: re.Match[str]) -> str:
            head, body = m.group(1), m.group(2)
            chunks = body.split(",")
            out_chunks = []
            for ch in chunks:
                tm = re.match(r"^(\s*)(`?)([a-zA-Z_]\w*)(`?)(.*)$", ch, flags=re.DOTALL)
                if tm and tm.group(3).lower() in lower_map:
                    out_chunks.append(
                        f"{tm.group(1)}{tm.group(2)}{lower_map[tm.group(3).lower()]}{tm.group(4)}{tm.group(5)}"
                    )
                else:
                    out_chunks.append(ch)
            return head + ",".join(out_chunks)

        seg = re.sub(
            r"(\bFROM\s+)([^;()]+?)(?=\b(?:WHERE|JOIN|INNER|LEFT|RIGHT|CROSS|FULL|ORDER|GROUP|HAVING|LIMIT|UNION)\b|;|$)",
            _repl_from_list,
            seg,
            flags=re.IGNORECASE | re.DOTALL,
        )

        # 3. Replace qualified table prefixes (e.g. tblemployees.lastName -> employees.lastName)
        def _repl_qual(m: re.Match[str]) -> str:
            q1, ident, q2 = m.group(1) or "", m.group(2), m.group(3) or ""
            rep = lower_map.get(ident.lower())
            if rep is None:
                return m.group(0)
            return f"{q1}{rep}{q2}."

        seg = re.sub(r"(`?)([a-zA-Z_]\w*)(`?)\.", _repl_qual, seg)
        parts[idx] = seg

    return "".join(parts)


def _remap_student_tables_to_key(student_sql: str, key_sql: str) -> str:
    """Remap student table names to corresponding answer-key table names for logic-focused verification."""
    stu_tables = _extract_ordered_tables(student_sql)
    key_tables = _extract_ordered_tables(key_sql)
    if not stu_tables or not key_tables:
        return student_sql

    key_lower = {k.lower(): k for k in key_tables}
    used_keys: set[str] = set()
    mapping: dict[str, str] = {}

    # Pass 1: Keep tables that already match an answer-key table exactly
    unmatched_stu: list[str] = []
    for st in stu_tables:
        if st.lower() in key_lower:
            used_keys.add(st.lower())
        else:
            unmatched_stu.append(st)

    if not unmatched_stu:
        return student_sql

    remaining_keys = [k for k in key_tables if k.lower() not in used_keys]

    # Pass 2: Match by normalized stem (e.g. tblemployees -> employees, tbl_orders -> orders)
    still_unmatched: list[str] = []
    for st in unmatched_stu:
        st_stem = _table_stem(st)
        hit = next((k for k in remaining_keys if _table_stem(k) == st_stem), None)
        if hit:
            mapping[st] = hit
            remaining_keys.remove(hit)
        else:
            still_unmatched.append(st)

    # Pass 3: Positional fallback for arbitrary table names (e.g. staff -> employees)
    for st in still_unmatched:
        if remaining_keys:
            mapping[st] = remaining_keys.pop(0)
        elif len(key_tables) == 1:
            mapping[st] = key_tables[0]

    return _replace_table_refs(student_sql, mapping)


def normalize_sql(sql: str, ignore_table_names: bool = False) -> str:
    """Canonicalize SQL string for exact/structural equivalence comparisons."""
    if not sql:
        return ""
    src = sql.strip()
    if ignore_table_names:
        tbls = _extract_ordered_tables(src)
        if tbls:
            placeholder_map = {t: f"__TBL{i}__" for i, t in enumerate(tbls, start=1)}
            src = _replace_table_refs(src, placeholder_map)
    # Strip SQL comments
    cleaned = sqlparse.format(
        src,
        strip_comments=True,
        keyword_case="upper",
        reindent=False,
    )
    cleaned = cleaned.replace("`", "")
    cleaned = cleaned.replace('"', "'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.rstrip(";").strip()
    # Normalize operator spacing
    cleaned = re.sub(r"\s*([,()=<>!+*/])\s*", r"\1", cleaned)
    cleaned = cleaned.replace("!=", "<>")
    cleaned = re.sub(r"\bINNER JOIN\b", "JOIN", cleaned, flags=re.I)
    return cleaned.upper()


@dataclass
class SqlAnalysis:
    command: str = ""
    syntax_valid: bool = True
    syntax_errors: list[str] = field(default_factory=list)
    tables: set[str] = field(default_factory=set)
    columns_and_idents: set[str] = field(default_factory=set)
    clauses: set[str] = field(default_factory=set)
    functions: set[str] = field(default_factory=set)
    literals: set[str] = field(default_factory=set)
    operators: set[str] = field(default_factory=set)


_SQL_KEYWORDS = {
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "OUTER", "FULL", "CROSS",
    "ON", "AS", "AND", "OR", "NOT", "IN", "IS", "NULL", "LIKE", "BETWEEN", "ORDER", "BY",
    "GROUP", "HAVING", "LIMIT", "OFFSET", "ASC", "DESC", "DISTINCT", "ALL", "UNION",
    "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE", "CREATE", "TABLE", "ALTER",
    "DROP", "ADD", "COLUMN", "MODIFY", "PRIMARY", "KEY", "FOREIGN", "REFERENCES",
    "AUTO_INCREMENT", "DEFAULT", "UNIQUE", "CHECK", "CONSTRAINT", "VIEW", "INDEX",
    "INT", "INTEGER", "VARCHAR", "CHAR", "TEXT", "DECIMAL", "FLOAT", "DOUBLE", "DATE",
    "DATETIME", "TIMESTAMP", "BOOLEAN", "BOOL", "IF", "EXISTS", "CASE", "WHEN", "THEN",
    "ELSE", "END", "TRUE", "FALSE", "COUNT", "SUM", "AVG", "MIN", "MAX", "CONCAT",
    "UPPER", "LOWER", "ROUND", "COALESCE", "NOW", "YEAR", "MONTH", "DAY",
}


def _split_top_level_csv(text: str) -> tuple[bool, list[str]]:
    """Split a comma-separated list respecting quotes and nested parentheses.

    Returns (ok, items). ok=False if quotes/parens are unbalanced or an item is empty.
    """
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(text[i])
            elif ch == in_quote:
                # SQL doubled quote escape (e.g., '')
                if i + 1 < n and text[i + 1] == in_quote:
                    i += 1
                    buf.append(text[i])
                else:
                    in_quote = None
        else:
            if ch in ("'", '"'):
                in_quote = ch
                buf.append(ch)
            elif ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False, []
                buf.append(ch)
            elif ch == "," and depth == 0:
                piece = "".join(buf).strip()
                if not piece:
                    return False, []
                items.append(piece)
                buf = []
            else:
                buf.append(ch)
        i += 1

    if in_quote is not None or depth != 0:
        return False, []
    last = "".join(buf).strip()
    if not last:
        return False, []
    items.append(last)
    return True, items


def _parse_values_tuples(values_body: str) -> tuple[bool, list[list[str]], str]:
    """Parse one or more VALUES tuples: (...), (...), ... verifying commas, parens, and quotes."""
    body = re.sub(r"\bON\s+DUPLICATE\s+KEY\s+UPDATE\b.*$", "", values_body, flags=re.I | re.S).strip()
    body = body.rstrip(";").strip()
    if not body:
        return False, [], "INSERT VALUES clause is empty."

    tuples: list[list[str]] = []
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i].isspace():
            i += 1
        if i >= n:
            break
        if body[i] != "(":
            return False, [], "Expected '(' to start a VALUES tuple."

        # Find matching ')'
        start = i + 1
        depth = 1
        in_quote: str | None = None
        i += 1
        while i < n and depth > 0:
            ch = body[i]
            if in_quote:
                if ch == "\\" and i + 1 < n:
                    i += 1
                elif ch == in_quote:
                    if i + 1 < n and body[i + 1] == in_quote:
                        i += 1
                    else:
                        in_quote = None
            else:
                if ch in ("'", '"'):
                    in_quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            i += 1

        if in_quote is not None or depth != 0:
            return False, [], "Unbalanced parentheses or unclosed quote inside VALUES tuple."

        inner = body[start : i - 1].strip()
        ok_items, vals = _split_top_level_csv(inner)
        if not ok_items or not vals:
            return False, [], f"Invalid or empty value list in VALUES row {len(tuples) + 1}."
        tuples.append(vals)

        while i < n and body[i].isspace():
            i += 1
        if i < n:
            if body[i] != ",":
                return False, [], "Missing comma (,) between VALUES tuples."
            i += 1
            while i < n and body[i].isspace():
                i += 1
            if i >= n:
                return False, [], "Trailing comma after the last VALUES tuple."

    if not tuples:
        return False, [], "No value tuples found after VALUES."
    return True, tuples, ""


def validate_mysql_insert(sql: str) -> tuple[bool, int, list[str], int | None]:
    """Validate single-row, multi-row (VALUES (...), (...)), and multi-statement MySQL INSERT syntax.

    Returns (is_valid, total_rows_inserted, errors, value_arity).
    """
    raw = (sql or "").strip()
    if not raw:
        return False, 0, ["Empty INSERT statement."], None

    stmts = [s.strip() for s in sqlparse.split(raw) if s and s.strip() and s.strip() != ";"]
    if not stmts:
        return False, 0, ["Empty INSERT statement."], None

    total_rows = 0
    errors: list[str] = []
    common_arity: int | None = None

    for idx, stmt in enumerate(stmts, start=1):
        clean_stmt = sqlparse.format(stmt, strip_comments=True).strip().rstrip(";").strip()
        if not clean_stmt:
            continue

        # Must start with INSERT [LOW_PRIORITY|DELAYED|HIGH_PRIORITY] [IGNORE] INTO <table>
        m = re.match(
            r"^INSERT\s+(?:(?:LOW_PRIORITY|DELAYED|HIGH_PRIORITY)\s+)?(?:IGNORE\s+)?INTO\s+"
            r"`?([a-zA-Z_]\w*)`?\s*(.*)$",
            clean_stmt,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not m:
            if re.match(r"^INSERT\b", clean_stmt, flags=re.IGNORECASE):
                errors.append(f"Statement {idx}: INSERT is missing INTO or table name.")
            else:
                errors.append(f"Statement {idx}: Expected INSERT INTO statement.")
            continue

        rest = m.group(2).strip()
        col_count: int | None = None

        # Optional explicit column list: (col1, col2, ...)
        if rest.startswith("("):
            depth = 0
            close_pos = -1
            for ci, ch in enumerate(rest):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        close_pos = ci
                        break
            if close_pos == -1:
                errors.append(f"Statement {idx}: Unclosed column list parenthesis.")
                continue
            col_body = rest[1:close_pos].strip()
            ok_cols, cols = _split_top_level_csv(col_body)
            if not ok_cols or not cols:
                errors.append(f"Statement {idx}: Invalid column list in INSERT.")
                continue
            col_count = len(cols)
            rest = rest[close_pos + 1 :].strip()

        # INSERT ... SELECT ...
        if re.match(r"^SELECT\b", rest, flags=re.IGNORECASE):
            total_rows += 1
            continue

        vm = re.match(r"^VALUES?\s*(.*)$", rest, flags=re.IGNORECASE | re.DOTALL)
        if not vm:
            errors.append(f"Statement {idx}: INSERT is missing VALUES clause.")
            continue

        values_body = vm.group(1).strip()
        # Catch invalid repeated VALUES keyword inside one INSERT (missing semicolon / second INSERT INTO)
        no_str_body = re.sub(r"'[^']*'|\"[^\"]*\"", "''", values_body)
        if re.search(r"\bVALUES?\b", no_str_body, flags=re.IGNORECASE):
            errors.append(
                f"Statement {idx}: Unexpected repeated VALUES keyword — separate tuples with a comma (,) or use a second INSERT INTO statement."
            )
            continue

        ok_tup, tuples, tup_err = _parse_values_tuples(values_body)
        if not ok_tup:
            errors.append(f"Statement {idx}: {tup_err}")
            continue

        for r_idx, row_vals in enumerate(tuples, start=1):
            if col_count is not None and len(row_vals) != col_count:
                errors.append(
                    f"Statement {idx}, row {r_idx}: Column count ({col_count}) does not match value count ({len(row_vals)})."
                )
            elif common_arity is not None and len(row_vals) != common_arity:
                errors.append(
                    f"Statement {idx}, row {r_idx}: Value count ({len(row_vals)}) does not match earlier row ({common_arity})."
                )
            else:
                common_arity = len(row_vals)

        total_rows += len(tuples)

    return (len(errors) == 0 and total_rows > 0), total_rows, errors, common_arity


def analyze_mysql_statement(sql: str) -> SqlAnalysis:
    """Inspect a MySQL statement for syntax issues, command type, tables, clauses, and tokens."""
    res = SqlAnalysis()
    raw = (sql or "").strip()
    if not raw:
        res.syntax_valid = False
        res.syntax_errors.append("No SQL statement provided.")
        return res

    # Check balanced quotes and parentheses
    single_q = raw.count("'") - raw.count("\\'")
    if single_q % 2 != 0:
        res.syntax_valid = False
        res.syntax_errors.append("Unclosed single quote (').")
    if raw.count("(") != raw.count(")"):
        res.syntax_valid = False
        res.syntax_errors.append("Unbalanced parentheses.")

    # Check common SQL keyword typos
    upper_words = re.findall(r"\b[A-Z_]+\b", raw.upper())
    for w in upper_words:
        if w in _COMMON_TYPOS:
            res.syntax_valid = False
            res.syntax_errors.append(f"Possible keyword typo '{w}' (did you mean '{_COMMON_TYPOS[w]}'?).")

    parsed = sqlparse.parse(raw)
    if not parsed:
        res.syntax_valid = False
        res.syntax_errors.append("Could not parse SQL statement.")
        return res

    stmt = parsed[0]
    first_kw = ""
    for tok in stmt.flatten():
        if not tok.is_whitespace and tok.ttype not in sqlparse.tokens.Comment:
            first_kw = tok.value.upper()
            break
    res.command = first_kw

    valid_starts = {"SELECT", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "WITH", "SHOW", "USE", "DESCRIBE", "DESC", "TRUNCATE"}
    if res.command not in valid_starts:
        res.syntax_valid = False
        res.syntax_errors.append(f"Invalid SQL starting keyword '{res.command}'.")

    # Clause detection
    upper_sql = re.sub(r"\s+", " ", raw.upper())
    for clause in ("SELECT", "FROM", "WHERE", "JOIN", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "SET", "VALUES", "INTO", "DISTINCT", "UNION", "CREATE TABLE", "ALTER TABLE", "DROP TABLE"):
        if re.search(rf"\b{re.escape(clause)}\b", upper_sql):
            res.clauses.add(clause)

    # Structural syntax checks per command
    if res.command == "UPDATE" and "SET" not in res.clauses:
        res.syntax_valid = False
        res.syntax_errors.append("UPDATE statement is missing a SET clause.")
    if res.command == "INSERT":
        ins_ok, _, ins_errs, _ = validate_mysql_insert(raw)
        if not ins_ok:
            res.syntax_valid = False
            for err in ins_errs:
                if err not in res.syntax_errors:
                    res.syntax_errors.append(err)
    if res.command == "DELETE" and "FROM" not in res.clauses:
        res.syntax_valid = False
        res.syntax_errors.append("DELETE statement is missing FROM clause.")
    if re.search(r"\bORDER\s+BY\b[^;]*\bAND\b", upper_sql):
        res.syntax_valid = False
        res.syntax_errors.append("Invalid ORDER BY syntax: separate sort columns with a comma (,), not AND.")

    # Extract tables after FROM / JOIN / INTO / UPDATE / TABLE
    for m in re.finditer(
        r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?`?([a-zA-Z_]\w*)`?",
        raw,
        flags=re.IGNORECASE,
    ):
        tname = m.group(1).lower()
        if tname.upper() not in _SQL_KEYWORDS:
            res.tables.add(tname)

    # Extract SQL functions
    for m in re.finditer(r"\b(COUNT|SUM|AVG|MIN|MAX|CONCAT|UPPER|LOWER|ROUND|COALESCE|LENGTH|SUBSTRING|YEAR|MONTH|DAY|NOW|CURDATE|IFNULL)\s*\(", raw, re.I):
        res.functions.add(m.group(1).upper())

    # Extract literals (quoted strings and numbers)
    for m in re.finditer(r"'([^']*)'|\"([^\"]*)\"", raw):
        lit = (m.group(1) if m.group(1) is not None else m.group(2)).lower()
        res.literals.add(lit)
    for m in re.finditer(r"(?<![a-zA-Z_])\b(\d+(?:\.\d+)?)\b", raw):
        res.literals.add(m.group(1))

    # Extract operators
    for op in (">=", "<=", "<>", "!=", "=", ">", "<", "LIKE", "BETWEEN", "IN", "IS NULL", "IS NOT NULL", "AND", "OR", "ASC", "DESC"):
        if op in (">=", "<=", "<>", "!=", "=", ">", "<"):
            if op in raw:
                res.operators.add("<>" if op == "!=" else op)
        elif re.search(rf"\b{re.escape(op)}\b", upper_sql):
            res.operators.add(op)

    # Extract identifiers (columns, aliases, etc.) excluding keywords and table names
    stripped_quotes = re.sub(r"'[^']*'|\"[^\"]*\"", " ", raw)
    for ident in re.findall(r"`?([a-zA-Z_]\w*)`?", stripped_quotes):
        up = ident.upper()
        lo = ident.lower()
        if up not in _SQL_KEYWORDS and lo not in res.tables:
            res.columns_and_idents.add(lo)

    if "*" in stripped_quotes:
        res.columns_and_idents.add("*")

    return res


# ------------------------------------------------------------------
# Live SQL Sandbox Execution (SQLite In-Memory + Optional MySQL Server)
# ------------------------------------------------------------------
def _mysql_to_sqlite_ddl(sql: str) -> str:
    """Translate standard MySQL DDL/query syntax to SQLite-compatible SQL for local sandbox verification."""
    out = sql
    out = re.sub(r"\bINT\s*\(\d+\)", "INTEGER", out, flags=re.I)
    out = re.sub(r"\bINTEGER\s*\(\d+\)", "INTEGER", out, flags=re.I)
    out = re.sub(r"\bBIGINT(?:\(\d+\))?", "INTEGER", out, flags=re.I)
    out = re.sub(r"\bTINYINT(?:\(\d+\))?", "INTEGER", out, flags=re.I)
    out = re.sub(r"\bSMALLINT(?:\(\d+\))?", "INTEGER", out, flags=re.I)
    out = re.sub(r"\bUNSIGNED\b", "", out, flags=re.I)
    out = re.sub(r"\bAUTO_INCREMENT\b", "AUTOINCREMENT", out, flags=re.I)
    # SQLite only allows AUTOINCREMENT on INTEGER PRIMARY KEY
    out = re.sub(r"\bINT\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "INTEGER PRIMARY KEY AUTOINCREMENT", out, flags=re.I)
    out = re.sub(r"\bINT\s+AUTOINCREMENT\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", out, flags=re.I)
    out = re.sub(r"\bINTEGER\s+AUTOINCREMENT\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", out, flags=re.I)
    out = re.sub(r"\bENUM\s*\([^)]*\)", "TEXT", out, flags=re.I)
    out = re.sub(r"\bENGINE\s*=\s*\w+", "", out, flags=re.I)
    out = re.sub(r"\bDEFAULT\s+CHARSET\s*=\s*\w+", "", out, flags=re.I)
    out = re.sub(r"\bCHARACTER\s+SET\s+\w+", "", out, flags=re.I)
    out = re.sub(r"\bCOLLATE\s+\w+", "", out, flags=re.I)
    out = re.sub(r"\bNOW\s*\(\s*\)", "CURRENT_TIMESTAMP", out, flags=re.I)
    out = re.sub(r"\bCURDATE\s*\(\s*\)", "DATE('now')", out, flags=re.I)
    out = re.sub(r"\bIFNULL\s*\(", "COALESCE(", out, flags=re.I)
    return out


def _normalize_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
    norm = []
    for val in row:
        if isinstance(val, float):
            norm.append(round(val, 4))
        elif val is None:
            norm.append(None)
        else:
            s = str(val).strip()
            try:
                f = float(s)
                norm.append(round(f, 4))
            except ValueError:
                norm.append(s.lower())
    return tuple(norm)


def _sqlite_snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    snap: dict[str, list[tuple[Any, ...]]] = {}
    tbls = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    for t in tbls:
        rows = conn.execute(f'SELECT * FROM "{t}"').fetchall()
        snap[t.lower()] = sorted(_normalize_row(tuple(r)) for r in rows)
    return snap


def execute_and_compare_sqlite(
    schema_sql: str,
    seed_sql: str,
    key_sql: str,
    student_sql: str,
    ignore_table_names: bool = True,
) -> tuple[bool | None, str]:
    """Run answer key & student query in isolated in-memory SQLite sandboxes and compare outputs.

    Returns (True/False/None, message). None means sandbox couldn't execute the key query itself.
    """
    if not key_sql.strip() or not student_sql.strip():
        return None, ""
    if not schema_sql.strip() and not key_sql.strip().upper().startswith("CREATE"):
        return None, ""

    effective_student_sql = (
        _remap_student_tables_to_key(student_sql, key_sql) if ignore_table_names else student_sql
    )

    def _run_one(query: str, include_seed: bool = True) -> tuple[bool, Any, str]:
        conn = sqlite3.connect(":memory:")
        try:
            if schema_sql.strip():
                conn.executescript(_mysql_to_sqlite_ddl(schema_sql))
            if include_seed and seed_sql.strip():
                conn.executescript(_mysql_to_sqlite_ddl(seed_sql))
            q_sqlite = _mysql_to_sqlite_ddl(query.strip())
            q_upper = q_sqlite.lstrip().upper()
            if q_upper.startswith(("SELECT", "WITH")):
                cur = conn.execute(q_sqlite)
                rows = [_normalize_row(tuple(r)) for r in cur.fetchall()]
                return True, ("SELECT", rows), ""
            else:
                conn.executescript(q_sqlite)
                return True, ("STATE", _sqlite_snapshot(conn)), ""
        except Exception as exc:
            return False, None, str(exc)
        finally:
            conn.close()

    key_is_insert = key_sql.lstrip().upper().startswith("INSERT")
    stu_is_insert = effective_student_sql.lstrip().upper().startswith("INSERT")

    key_ok, key_res, key_err = _run_one(key_sql, include_seed=True)
    if not key_ok and key_is_insert and "unique constraint" in key_err.lower():
        key_ok, key_res, key_err = _run_one(key_sql, include_seed=False)
    if not key_ok:
        return None, f"Sandbox skipped (key DDL/dialect: {key_err})"

    stu_ok, stu_res, stu_err = _run_one(effective_student_sql, include_seed=True)
    seed_pk_retry = False
    if not stu_ok and stu_is_insert and "unique constraint" in stu_err.lower():
        # Retry against empty schema table so synthetic seed IDs (1,2,3) don't falsely reject valid student INSERTs
        stu_ok, stu_res, stu_err = _run_one(effective_student_sql, include_seed=False)
        seed_pk_retry = stu_ok
    if not stu_ok:
        return False, f"SQLite sandbox execution error: {stu_err}"

    key_kind, key_val = key_res
    stu_kind, stu_val = stu_res
    if key_kind != stu_kind:
        return False, "Query type did not match expected operation."

    if key_kind == "SELECT":
        order_sensitive = bool(re.search(r"\bORDER\s+BY\b", key_sql, re.I))
        if order_sensitive:
            matched = key_val == stu_val
        else:
            matched = sorted(key_val, key=str) == sorted(stu_val, key=str)
        if matched:
            return True, f"Sandbox verified: exact output match ({len(stu_val)} rows)."
        return False, f"Output mismatch: expected {len(key_val)} row(s), got {len(stu_val)} row(s)."
    else:
        matched = (not seed_pk_retry) and (key_val == stu_val)
        if matched:
            return True, "Sandbox verified: resulting database state matches answer key."
        if key_is_insert and stu_is_insert:
            ins_ok, ins_rows, _, _ = validate_mysql_insert(student_sql)
            if ins_ok and ins_rows >= 2:
                return True, f"Sandbox verified: valid INSERT syntax executed cleanly ({ins_rows} VALUES rows)."
            if ins_ok:
                return None, f"Sandbox syntax verified: INSERT executed cleanly ({ins_rows} row inserted)."
        return False, "Resulting database state does not match answer key."


def test_mysql_connection(host: str, port: int, user: str, password: str) -> tuple[bool, str]:
    """Verify optional live MySQL server credentials."""
    try:
        import mysql.connector

        conn = mysql.connector.connect(
            host=host,
            port=int(port),
            user=user,
            password=password,
            connection_timeout=5,
        )
        ver = conn.get_server_info()
        conn.close()
        return True, f"Connected to MySQL {ver}"
    except Exception as exc:
        return False, f"MySQL connection failed: {exc}"


def execute_and_compare_mysql(
    mysql_cfg: dict[str, str],
    schema_sql: str,
    seed_sql: str,
    key_sql: str,
    student_sql: str,
) -> tuple[bool | None, str]:
    """Execute answer key & student SQL in isolated temporary MySQL databases."""
    if not key_sql.strip() or not student_sql.strip():
        return None, ""
    try:
        import mysql.connector
    except ImportError:
        return None, "mysql-connector-python not installed."

    def _run_in_temp_db(query: str) -> tuple[bool, Any, str]:
        db_name = f"sqlcheck_tmp_{uuid.uuid4().hex[:12]}"
        conn = None
        try:
            conn = mysql.connector.connect(
                host=mysql_cfg.get("mysql_host", "localhost"),
                port=int(mysql_cfg.get("mysql_port", "3306") or 3306),
                user=mysql_cfg.get("mysql_user", "root"),
                password=mysql_cfg.get("mysql_password", ""),
                connection_timeout=5,
            )
            cur = conn.cursor()
            cur.execute(f"CREATE DATABASE `{db_name}`")
            cur.execute(f"USE `{db_name}`")
            for block in (schema_sql, seed_sql):
                for stmt in sqlparse.split(block or ""):
                    s = stmt.strip().rstrip(";")
                    if s:
                        cur.execute(s)
            conn.commit()

            q_clean = query.strip().rstrip(";")
            if q_clean.upper().startswith(("SELECT", "WITH", "SHOW")):
                cur.execute(q_clean)
                rows = [_normalize_row(tuple(r)) for r in cur.fetchall()]
                return True, ("SELECT", rows), ""
            else:
                for stmt in sqlparse.split(query):
                    s = stmt.strip().rstrip(";")
                    if s:
                        cur.execute(s)
                conn.commit()
                cur.execute("SHOW TABLES")
                tbls = [r[0] for r in cur.fetchall()]
                snap: dict[str, list[tuple[Any, ...]]] = {}
                for t in sorted(tbls):
                    cur.execute(f"SELECT * FROM `{t}`")
                    snap[t.lower()] = sorted(_normalize_row(tuple(r)) for r in cur.fetchall())
                return True, ("STATE", snap), ""
        except Exception as exc:
            return False, None, str(exc)
        finally:
            if conn:
                try:
                    c2 = conn.cursor()
                    c2.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
                    conn.close()
                except Exception:
                    pass

    key_ok, key_res, key_err = _run_in_temp_db(key_sql)
    if not key_ok:
        return None, f"MySQL sandbox skipped ({key_err})"
    stu_ok, stu_res, stu_err = _run_in_temp_db(student_sql)
    if not stu_ok:
        return False, f"MySQL error: {stu_err}"

    key_kind, key_val = key_res
    stu_kind, stu_val = stu_res
    if key_kind != stu_kind:
        return False, "Query type mismatch in MySQL."
    if key_kind == "SELECT":
        order_sensitive = bool(re.search(r"\bORDER\s+BY\b", key_sql, re.I))
        matched = (key_val == stu_val) if order_sensitive else (sorted(key_val, key=str) == sorted(stu_val, key=str))
        return (
            (True, f"MySQL verified: exact output match ({len(stu_val)} rows).")
            if matched
            else (False, f"MySQL output mismatch: expected {len(key_val)} row(s), got {len(stu_val)} row(s).")
        )
    matched = key_val == stu_val
    return (
        (True, "MySQL verified: resulting table state matches.")
        if matched
        else (False, "MySQL table state mismatch.")
    )


# ------------------------------------------------------------------
# Structural Partial-Credit Grader & Hybrid Fusion
# ------------------------------------------------------------------
def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _round_score(value: float, max_points: float) -> float:
    clamped = max(0.0, min(float(max_points), float(value)))
    # Round to nearest 0.5 for clean exam grading
    return round(clamped * 2.0) / 2.0


def grade_question_structural(
    question: Question,
    student_sql: str,
    ignore_table_names: bool = True,
) -> dict[str, Any]:
    """Deterministic offline MySQL structural & partial-credit evaluation."""
    max_pts = float(question.points)
    stu_raw = (student_sql or "").strip()
    if not stu_raw:
        return {
            "score": 0.0,
            "status": "blank",
            "syntax_valid": False,
            "feedback": "No answer found in scanned booklet.",
        }

    key_candidates = [question.answer_sql] + list(question.alt_answers or [])
    key_candidates = [k for k in key_candidates if k and k.strip()]
    if not key_candidates:
        analysis = analyze_mysql_statement(stu_raw)
        return {
            "score": max_pts if analysis.syntax_valid else _round_score(max_pts * 0.5, max_pts),
            "status": "partial",
            "syntax_valid": analysis.syntax_valid,
            "feedback": "No answer key set; checked SQL syntax only."
            + (" " + "; ".join(analysis.syntax_errors) if analysis.syntax_errors else ""),
        }

    stu_norm = normalize_sql(stu_raw, ignore_table_names=False)
    for cand in key_candidates:
        if stu_norm == normalize_sql(cand, ignore_table_names=False):
            return {
                "score": max_pts,
                "status": "exact",
                "syntax_valid": True,
                "feedback": "Exact MySQL match with the answer key.",
            }

    stu_an = analyze_mysql_statement(stu_raw)
    if ignore_table_names and stu_an.syntax_valid:
        stu_norm_agnostic = normalize_sql(stu_raw, ignore_table_names=True)
        for cand in key_candidates:
            remapped_stu = _remap_student_tables_to_key(stu_raw, cand)
            if (
                stu_norm_agnostic == normalize_sql(cand, ignore_table_names=True)
                or normalize_sql(remapped_stu, ignore_table_names=False) == normalize_sql(cand, ignore_table_names=False)
            ):
                return {
                    "score": max_pts,
                    "status": "exact",
                    "syntax_valid": True,
                    "feedback": "Logic and MySQL syntax match the answer key (table name difference ignored).",
                }

    # Accept valid 2-VALUES INSERT (either multi-row VALUES (...), (...) or 2 separate INSERT ... VALUES statements)
    if stu_an.command == "INSERT" and stu_an.syntax_valid:
        stu_ins_ok, stu_ins_rows, _, stu_arity = validate_mysql_insert(stu_raw)
        if stu_ins_ok and stu_ins_rows >= 2:
            for cand in key_candidates:
                key_an = analyze_mysql_statement(cand)
                if key_an.command != "INSERT":
                    continue
                table_ok = (ignore_table_names and bool(stu_an.tables)) or (
                    bool(stu_an.tables) and stu_an.tables == key_an.tables
                )
                if not table_ok:
                    continue
                _, _, _, key_arity = validate_mysql_insert(cand)
                # Ensure value count matches expected column count when both are known (unless student explicitly listed matching cols)
                has_explicit_cols = bool(re.match(r"^INSERT\s+(?:IGNORE\s+)?INTO\s+`?\w+`?\s*\(", stu_raw.strip(), re.I))
                arity_ok = (
                    key_arity is None
                    or stu_arity is None
                    or stu_arity == key_arity
                    or has_explicit_cols
                )
                if arity_ok:
                    return {
                        "score": max_pts,
                        "status": "exact",
                        "syntax_valid": True,
                        "feedback": f"Valid MySQL INSERT syntax with {stu_ins_rows} VALUES rows accepted.",
                    }

    best_ratio = -1.0
    best_notes: list[str] = []

    for cand in key_candidates:
        key_an = analyze_mysql_statement(cand)
        notes: list[str] = []

        # 1. Command match (25%)
        cmd_score = 1.0 if stu_an.command == key_an.command else 0.0
        if cmd_score == 0.0:
            notes.append(f"Expected {key_an.command} statement, found {stu_an.command or 'unknown'}.")

        # 2. Tables match (20%)
        if ignore_table_names:
            if not key_an.tables:
                tbl_score = 1.0
            elif not stu_an.tables:
                tbl_score = 0.0
                notes.append("Missing table name.")
            else:
                tbl_score = min(1.0, len(stu_an.tables) / max(1, len(key_an.tables)))
                if len(stu_an.tables) < len(key_an.tables):
                    notes.append(f"Expected {len(key_an.tables)} table(s), found {len(stu_an.tables)}.")
        else:
            tbl_score = _jaccard(stu_an.tables, key_an.tables)
            missing_tbls = key_an.tables - stu_an.tables
            if missing_tbls:
                notes.append(f"Missing table(s): {', '.join(sorted(missing_tbls))}.")

        # 3. Clauses match (20%)
        clause_score = _jaccard(stu_an.clauses, key_an.clauses)
        missing_clauses = key_an.clauses - stu_an.clauses
        if missing_clauses:
            notes.append(f"Missing clause(s): {', '.join(sorted(missing_clauses))}.")

        # 4. Columns / identifiers & functions (20%)
        ident_score = _jaccard(stu_an.columns_and_idents, key_an.columns_and_idents)
        fn_score = _jaccard(stu_an.functions, key_an.functions)
        col_fn_score = 0.65 * ident_score + 0.35 * fn_score if key_an.functions else ident_score
        if key_an.functions - stu_an.functions:
            notes.append(f"Missing function(s): {', '.join(sorted(key_an.functions - stu_an.functions))}.")

        # 5. Conditions: operators & literals (15%)
        cond_key = key_an.operators | key_an.literals
        cond_stu = stu_an.operators | stu_an.literals
        cond_score = _jaccard(cond_stu, cond_key) if cond_key else 1.0
        if key_an.literals - stu_an.literals:
            notes.append("Filter value/literal differs from answer key.")

        ratio = (
            0.25 * cmd_score
            + 0.20 * tbl_score
            + 0.20 * clause_score
            + 0.20 * col_fn_score
            + 0.15 * cond_score
        )

        # Syntax error deduction
        if not stu_an.syntax_valid:
            ratio = max(0.0, ratio - 0.15)
            notes.extend(stu_an.syntax_errors)

        if cmd_score == 0.0:
            ratio = min(ratio, 0.2)

        if ratio > best_ratio:
            best_ratio = ratio
            best_notes = notes

    score = _round_score(best_ratio * max_pts, max_pts)
    # Only a true normalized match gets 'exact'; approximate structural matches stay 'partial'
    # so sandbox verification and Gemini semantic grading still inspect subtle logic/formula errors.
    if score >= max_pts and (best_notes or best_ratio < 0.99):
        score = max(0.0, max_pts - 0.5)

    if score >= max_pts:
        status = "verified"
        feedback = "Matches answer key structure."
    elif score > 0:
        status = "partial"
        feedback = " ".join(best_notes) if best_notes else "Partial structural match."
    else:
        status = "incorrect"
        feedback = " ".join(best_notes) if best_notes else "Incorrect MySQL statement."

    return {
        "score": score,
        "status": status,
        "syntax_valid": stu_an.syntax_valid,
        "feedback": feedback.strip(),
    }


def fuse_hybrid_grade(
    question: Question,
    student_sql: str,
    structural: dict[str, Any],
    exec_match: bool | None,
    exec_note: str,
    ai_grade: dict[str, Any] | None = None,
    grading_mode: str = "hybrid",
) -> dict[str, Any]:
    """Fuse structural analysis, live sandbox execution, and optional Gemini semantic grading."""
    max_pts = float(question.points)
    if not (student_sql or "").strip():
        return {
            "score": 0.0,
            "status": "blank",
            "syntax_valid": False,
            "execution_match": None,
            "feedback": "No answer written for this item.",
        }

    # Exact canonical match always gets full marks
    if structural["status"] == "exact":
        note = structural["feedback"]
        if exec_match is True and exec_note:
            note = f"{note} {exec_note}"
        return {
            "score": max_pts,
            "status": "exact",
            "syntax_valid": True,
            "execution_match": exec_match,
            "feedback": note,
        }

    # Live sandbox verified identical output -> award full points (or 90% if minor syntax note)
    if exec_match is True and grading_mode != "ai_only":
        score = max_pts if structural["syntax_valid"] else _round_score(max_pts * 0.9, max_pts)
        feedback_parts = [exec_note]
        if ai_grade and ai_grade.get("feedback"):
            feedback_parts.append(ai_grade["feedback"])
        return {
            "score": score,
            "status": "verified",
            "syntax_valid": True,
            "execution_match": True,
            "feedback": " ".join(p for p in feedback_parts if p).strip(),
        }

    # AI-only mode (when AI grade exists)
    if grading_mode == "ai_only" and ai_grade is not None:
        score = _round_score(float(ai_grade.get("score", 0.0)), max_pts)
        status = ai_grade.get("status") or ("verified" if score >= max_pts else ("partial" if score > 0 else "incorrect"))
        return {
            "score": score,
            "status": status,
            "syntax_valid": bool(ai_grade.get("syntax_valid", structural["syntax_valid"])),
            "execution_match": exec_match,
            "feedback": str(ai_grade.get("feedback") or structural["feedback"]).strip(),
        }

    # Hybrid fusion (Gemini semantic + structural + sandbox execution signal)
    if ai_grade is not None:
        ai_score = max(0.0, min(max_pts, float(ai_grade.get("score", 0.0))))
        st_score = float(structural["score"])
        # Weight semantic AI higher (70%) since it understands equivalent SQL & handwriting,
        # anchored by structural parser (30%)
        blended = 0.70 * ai_score + 0.30 * st_score
        if exec_match is False and blended >= max_pts:
            # Cap slightly below full credit when sandbox explicitly proved wrong output
            blended = max_pts * 0.85
        final_score = _round_score(blended, max_pts)
        if final_score >= max_pts:
            status = "verified"
        elif final_score > 0:
            status = "partial"
        else:
            status = "incorrect"

        fb = str(ai_grade.get("feedback") or "").strip()
        if exec_match is False and exec_note:
            fb = f"{fb} [{exec_note}]".strip()
        return {
            "score": final_score,
            "status": status,
            "syntax_valid": bool(ai_grade.get("syntax_valid", structural["syntax_valid"])),
            "execution_match": exec_match,
            "feedback": fb or structural["feedback"],
        }

    # Pure offline mode (structural + optional sandbox)
    final_score = float(structural["score"])
    fb = structural["feedback"]
    if exec_match is False and exec_note:
        fb = f"{fb} [{exec_note}]".strip()
        if final_score >= max_pts:
            final_score = _round_score(max_pts * 0.8, max_pts)
    status = "exact" if final_score >= max_pts else ("partial" if final_score > 0 else "incorrect")
    return {
        "score": final_score,
        "status": status,
        "syntax_valid": structural["syntax_valid"],
        "execution_match": exec_match,
        "feedback": fb,
    }
