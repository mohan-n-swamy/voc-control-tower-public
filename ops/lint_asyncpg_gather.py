#!/usr/bin/env python3
"""ops/lint_asyncpg_gather.py — G-guard for asyncpg same-connection concurrency.

Background (2026-05-12, hit TWICE in one session — commits 2bfa0b1 + be59bb6):
  asyncpg connections cannot serve concurrent operations. Calling
  ``asyncio.gather`` over multiple ``fetchrow`` / ``fetch`` calls that share
  the same connection raises:

      InterfaceError: cannot perform operation: another operation is in
      progress

  Two different Sonnets fell into this trap inside the same session — once
  during the original bootstrap (commit 2bfa0b1), then again after a
  refactor reintroduced it (commit be59bb6). The pattern is well-defined
  enough to detect at lint time.

What this catches:
  ``asyncio.gather(...)`` (with or without ``await``) where two or more of
  its arguments are function calls that share the same first positional
  argument and that argument is named ``db``, ``conn``, or ``connection``.

  Example (caught)::

      await asyncio.gather(
          _fetch_queue_row(db, queue_id),
          _fetch_extraction_row(db, queue_id),
      )

  Example (allowed)::

      await asyncio.gather(
          httpx_client.get("..."),         # different transport
          _fetch_queue_row(db, queue_id),  # only one DB call
      )

  Example (allowed — explicit different conns)::

      await asyncio.gather(
          _fetch_queue_row(conn_a, queue_id),
          _fetch_extraction_row(conn_b, queue_id),
      )

Escape hatch:
  Add ``# guard:asyncpg-gather ignore`` on the line containing
  ``asyncio.gather`` to suppress a single occurrence. Use only when the
  connection objects are demonstrably distinct pool acquisitions (rare).

Usage:
  python3 ops/lint_asyncpg_gather.py                # full repo
  python3 ops/lint_asyncpg_gather.py src/foo.py     # specific files
  git diff --name-only --cached | grep '\\.py$' | \\
    xargs python3 ops/lint_asyncpg_gather.py        # pre-commit mode

Exit codes:
  0 — no violations
  1 — one or more violations found
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Names that indicate a shared asyncpg connection (caller-defined convention).
# These align with how the codebase declares its dependency-injected conn.
CONN_NAMES = {"db", "conn", "connection"}

# Directories to exclude from the full-repo scan
EXCLUDE_DIRS = {".git", ".venv", "node_modules", "__pycache__", "dist", "build"}

RED = "\033[0;31m"
GREEN = "\033[0;32m"
CYAN = "\033[0;36m"
NC = "\033[0m"


def _is_gather_call(node: ast.AST) -> bool:
    """Return True if node is `asyncio.gather(...)` or `gather(...)` (imported)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return (
            func.attr == "gather"
            and isinstance(func.value, ast.Name)
            and func.value.id == "asyncio"
        )
    if isinstance(func, ast.Name):
        return func.id == "gather"
    return False


def _first_arg_name(call: ast.Call) -> str | None:
    """If the call's first positional arg is a Name, return its id; else None."""
    if not call.args:
        return None
    first = call.args[0]
    if isinstance(first, ast.Name):
        return first.id
    return None


def _scan_file(filepath: Path) -> list[tuple[int, str, str]]:
    """Return list of (lineno, conn_name, snippet) violations for one file."""
    try:
        source = filepath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    # Per-line escape-hatch check
    lines = source.splitlines()

    try:
        tree = ast.parse(source, filename=str(filepath))
    except SyntaxError:
        return []

    violations: list[tuple[int, str, str]] = []

    for node in ast.walk(tree):
        if not _is_gather_call(node):
            continue

        # Walk the gather() args: collect (first_arg_name) per Call arg
        conn_args: list[str] = []
        for arg in node.args:
            if isinstance(arg, ast.Call):
                fname = _first_arg_name(arg)
                if fname is not None and fname in CONN_NAMES:
                    conn_args.append(fname)

        # Need >=2 calls sharing the same conn name
        if len(conn_args) < 2:
            continue

        # Confirm at least one name is shared (handles `db, db` and `db, conn`)
        shared = {n for n in conn_args if conn_args.count(n) >= 2}
        if not shared:
            continue

        lineno = node.lineno

        # Escape hatch — look at the line of the call site
        if 0 < lineno <= len(lines):
            if "# guard:asyncpg-gather ignore" in lines[lineno - 1]:
                continue

        snippet = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""
        conn_name = sorted(shared)[0]
        violations.append((lineno, conn_name, snippet))

    return violations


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
    total_violations = 0
    checked = 0

    for f in files:
        checked += 1
        for lineno, conn_name, snippet in _scan_file(f):
            try:
                rel = f.relative_to(REPO_ROOT)
            except ValueError:
                # File outside the repo (e.g. test fixture in tmpdir) — show absolute path
                rel = f
            print(
                f"{RED}[ERROR]{NC} {rel}:{lineno} — asyncio.gather over "
                f"multiple calls sharing `{conn_name}` (asyncpg same-conn)"
            )
            print(f"        {snippet}")
            print(
                "        Fix: serialize the awaits (sequential), OR acquire a "
                "separate pool conn per call."
            )
            print(
                "        Why: asyncpg conn raises InterfaceError "
                '"another operation is in progress" under same-conn concurrency.'
            )
            total_violations += 1

    print()
    print(
        f"{CYAN}[asyncpg-gather-lint]{NC} Checked: {checked} .py files  "
        f"Conn names tracked: {sorted(CONN_NAMES)}"
    )

    if total_violations:
        print(
            f"{RED}[asyncpg-gather-lint] FAILED — {total_violations} "
            f"violation(s) found.{NC}",
            file=sys.stderr,
        )
        print(
            f"{RED}  Serialize the awaits OR use distinct pool conns.{NC}",
            file=sys.stderr,
        )
        print(
            f"{RED}  Escape hatch (one occurrence): "
            f"'# guard:asyncpg-gather ignore' on the gather() line.{NC}",
            file=sys.stderr,
        )
        return 1

    print(f"{GREEN}[asyncpg-gather-lint] PASSED.{NC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
