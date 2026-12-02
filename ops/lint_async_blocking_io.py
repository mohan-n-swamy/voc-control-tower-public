#!/usr/bin/env python3
"""ops/lint_async_blocking_io.py — G-guard for two audit-2026-06-10 findings.

CHECK A (C2 — event-loop blocking):
  A synchronous Snowflake / LLM call placed directly inside an ``async def``
  body blocks the FastAPI event loop for seconds (a cold Snowflake query or an
  LLM call), freezing every other request on that uvicorn worker.

  Caught (a Call to one of these patterns whose nearest enclosing function is
  ``async def``)::

      async def h(...):
          rec = sf.customer_record(phone)          # sf.<method>(...)
          resp = ac.messages.create(...)           # *.messages.create(...)
          gist = _summarise_ticket_via_llm(...)    # *_via_llm(...)

  Allowed — wrapped off the loop (no Call node for the sync fn; it's passed by
  reference to to_thread / run_in_executor)::

      rec = await asyncio.to_thread(sf.customer_record, phone)

  Sync helper functions (plain ``def``) that call ``ac.messages.create`` are
  fine — only ``async def`` bodies are scanned.

CHECK B (H3 — Snowflake SQL injection):
  An extractor module under ``src/lib/extractors/`` that interpolates a
  request_id into SQL (Snowflake REST API can't bind params) MUST call
  ``validate_request_id`` somewhere in the module. The validator is the only
  injection barrier on those paths.

  Caught: an f-string/``.format()`` SQL containing ``REQUEST_ID = '`` with an
  interpolated value, in a module that never references ``validate_request_id``.

Escape hatch:
  ``# guard:blocking-io ignore`` on the offending line.

Usage:
  python3 ops/lint_async_blocking_io.py                 # full repo
  python3 ops/lint_async_blocking_io.py src/foo.py       # specific files

Exit codes:
  0 — no violations · 1 — one or more violations
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {".git", ".venv", "node_modules", "__pycache__", "dist", "build", "tests"}

# CHECK A scope: service route handlers (where async def + sync I/O collide).
SERVICE_PREFIX = "src/services/"
# CHECK B scope: extractor SQL builders.
EXTRACTOR_PREFIX = "src/lib/extractors/"

RED = "\033[0;31m"
GREEN = "\033[0;32m"
CYAN = "\033[0;36m"
NC = "\033[0m"


def _root_name(node: ast.AST) -> str | None:
    """Return the leftmost Name.id of an attribute/name chain, else None."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_blocking_call(call: ast.Call) -> str | None:
    """If this Call matches a known sync-I/O pattern, return a label, else None."""
    func = call.func
    # *.messages.create(...)
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "create"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "messages"
    ):
        return "LLM messages.create"
    # sf.<method>(...)  — convention: snowflake client bound to a var named `sf`
    if isinstance(func, ast.Attribute) and _root_name(func) == "sf":
        return f"Snowflake sf.{func.attr}"
    # *_via_llm(...)
    if isinstance(func, ast.Name) and func.id.endswith("_via_llm"):
        return f"LLM helper {func.id}"
    return None


def _scan_blocking(tree: ast.AST, lines: list[str]) -> list[tuple[int, str, str]]:
    """CHECK A: blocking sync-I/O call whose nearest enclosing func is async."""
    violations: list[tuple[int, str, str]] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.async_depth = 0

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.async_depth += 1
            self.generic_visit(node)
            self.async_depth -= 1

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            # A plain `def` nested in an async def resets the async context.
            saved, self.async_depth = self.async_depth, 0
            self.generic_visit(node)
            self.async_depth = saved

        def visit_Call(self, node: ast.Call) -> None:
            if self.async_depth > 0:
                label = _is_blocking_call(node)
                if label is not None:
                    ln = node.lineno
                    line = lines[ln - 1] if 0 < ln <= len(lines) else ""
                    if "# guard:blocking-io ignore" not in line:
                        violations.append((ln, label, line.strip()))
            self.generic_visit(node)

    Visitor().visit(tree)
    return violations


def _has_request_id_sql(tree: ast.AST) -> list[int]:
    """CHECK B: lines where SQL interpolates a request_id value."""
    hits: list[int] = []
    for node in ast.walk(tree):
        # f-string SQL: a JoinedStr with a literal "REQUEST_ID = '" + a FormattedValue
        if isinstance(node, ast.JoinedStr):
            literal = "".join(
                v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            has_fmt = any(isinstance(v, ast.FormattedValue) for v in node.values)
            if "REQUEST_ID = '" in literal.upper().replace("REQUEST_ID = '", "REQUEST_ID = '") and has_fmt:
                hits.append(node.lineno)
        # .format() on a string literal containing {req_alpha}/REQUEST_ID = '{
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            base = node.func.value
            text = base.value if isinstance(base, ast.Constant) and isinstance(base.value, str) else ""
            if "{req_alpha}" in text or "REQUEST_ID = '{" in text.upper():
                hits.append(node.lineno)
    return sorted(set(hits))


def _scan_file(filepath: Path, rel: str) -> list[tuple[int, str, str]]:
    try:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(filepath))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []
    lines = source.splitlines()
    out: list[tuple[int, str, str]] = []

    if rel.startswith(SERVICE_PREFIX):
        out.extend(_scan_blocking(tree, lines))

    if rel.startswith(EXTRACTOR_PREFIX) and filepath.name != "__init__.py":
        sql_hits = _has_request_id_sql(tree)
        if sql_hits and "validate_request_id" not in source:
            for ln in sql_hits:
                snippet = lines[ln - 1].strip() if 0 < ln <= len(lines) else ""
                out.append((ln, "raw request_id SQL (no validate_request_id in module)", snippet))
    return out


def _collect_files(args: list[str]) -> list[Path]:
    if args:
        out: list[Path] = []
        for arg in args:
            p = Path(arg)
            if not p.is_absolute():
                p = REPO_ROOT / arg
            if p.is_file() and p.suffix == ".py":
                out.append(p)
        return out
    out = []
    for p in REPO_ROOT.rglob("*.py"):
        if any(part in EXCLUDE_DIRS for part in p.parts):
            continue
        out.append(p)
    return sorted(out)


def main(argv: list[str]) -> int:
    files = _collect_files(argv[1:])
    total = 0
    checked = 0
    for f in files:
        try:
            rel = str(f.relative_to(REPO_ROOT))
        except ValueError:
            rel = str(f)
        # Only service + extractor files are in scope; skip the rest fast.
        if not (rel.startswith(SERVICE_PREFIX) or rel.startswith(EXTRACTOR_PREFIX)):
            continue
        checked += 1
        for lineno, label, snippet in _scan_file(f, rel):
            print(f"{RED}[ERROR]{NC} {rel}:{lineno} — {label}")
            print(f"        {snippet}")
            total += 1

    print()
    print(f"{CYAN}[async-blocking-io-lint]{NC} Checked: {checked} in-scope .py files")
    if total:
        print(f"{RED}[async-blocking-io-lint] FAILED — {total} violation(s).{NC}", file=sys.stderr)
        print(f"{RED}  CHECK A: wrap sync sf./LLM calls in `await asyncio.to_thread(fn, ...)`.{NC}", file=sys.stderr)
        print(f"{RED}  CHECK B: call validate_request_id(...) before interpolating request_id into SQL.{NC}", file=sys.stderr)
        print(f"{RED}  Escape (CHECK A only): '# guard:blocking-io ignore' on the line.{NC}", file=sys.stderr)
        return 1
    print(f"{GREEN}[async-blocking-io-lint] PASSED.{NC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
