#!/usr/bin/env python3
"""splice_voc_nginx.py — splice the canonical app.example.org block into
the ops_host VPS's /opt/nginx-proxy/nginx.conf.

Pattern (per docs/DEPLOY-DASHBOARD-WIRING.md):
  - Read the canonical content from ops/nginx/app.example.org.conf.
  - Read the live /opt/nginx-proxy/nginx.conf (target).
  - If sentinel markers exist, replace the block between them.
  - Otherwise, find the existing app.example.org server blocks (HTTP-redirect
    + 443 + the "app.example.org — VOC Control Tower" sentinel comment),
    wrap them in sentinels, and replace with the canonical content.
  - Indent canonical content to match http{} block context (4 spaces).
  - Write the result to a candidate file (default: /tmp/nginx.conf.candidate).
  - Print a unified diff (live → candidate) for human review.
  - Validate via `docker exec nginx-proxy nginx -t -c /tmp/nginx.conf.candidate`
    (only if --validate is passed AND docker is available).
  - DOES NOT swap the live file (operator does that manually).

Idempotent: re-running with the same canonical content is a no-op.

Usage:
    python3 ops/nginx/splice_voc_nginx.py \\
        --canonical ops/nginx/app.example.org.conf \\
        --target    /opt/nginx-proxy/nginx.conf \\
        --candidate /tmp/nginx.conf.candidate \\
        [--validate]   # runs `docker exec nginx-proxy nginx -t` against candidate
        [--apply]      # CAUTION: copies candidate over target. Operator only.
"""

from __future__ import annotations

import argparse
import difflib
import re
import shutil
import subprocess
import sys
from pathlib import Path

BEGIN = "    # ===== BEGIN app.example.org (managed by splice_voc_nginx.py) ====="
END   = "    # ===== END app.example.org (managed by splice_voc_nginx.py) ====="

# Marker inside the canonical block that identifies the app.example.org region
# when sentinels are not yet present (first-run splice).
LEGACY_HEADER = "# app.example.org — VOC Control Tower"


def indent(text: str, prefix: str = "    ") -> str:
    """Indent every line with prefix; preserve blank lines as-is (no trailing prefix)."""
    out: list[str] = []
    for ln in text.splitlines():
        if ln.strip() == "":
            out.append("")
        else:
            out.append(prefix + ln)
    return "\n".join(out)


def build_managed_block(canonical_text: str) -> str:
    """Indent canonical content + wrap in BEGIN/END sentinels."""
    body = indent(canonical_text, "    ")
    return f"{BEGIN}\n{body}\n{END}"


def splice_into_target(target_text: str, canonical_text: str) -> tuple[str, str]:
    """Return (new_target_text, change_kind)."""
    managed_block = build_managed_block(canonical_text)

    # Case 1 — sentinels already present.  Replace between them.
    if BEGIN in target_text and END in target_text:
        re_block = re.compile(
            re.escape(BEGIN) + r".*?" + re.escape(END),
            re.DOTALL,
        )
        new_text = re_block.sub(managed_block, target_text, count=1)
        return new_text, "replace_managed"

    # Case 2 — legacy block exists (no sentinels yet).  Find the boundary by
    # scanning for the LEGACY_HEADER comment, walk forward to consume the two
    # server{} blocks, then wrap.
    if LEGACY_HEADER in target_text:
        idx = target_text.find(LEGACY_HEADER)
        # Walk backward to the start of the line.
        start = target_text.rfind("\n", 0, idx) + 1
        # Walk forward consuming server{} blocks (HTTP redirect + HTTPS).
        # Count opening/closing braces from `start`.
        i = start
        # First, locate the first "server {" after the marker.
        m_open = re.search(r"server\s*\{", target_text[i:])
        if not m_open:
            raise SystemExit("legacy voc header found but no `server {` follows — aborting")
        i = i + m_open.start()
        # Consume two consecutive top-level server{} blocks.
        consumed = 0
        end_i = i
        while consumed < 2:
            depth = 0
            seen_open = False
            j = end_i
            while j < len(target_text):
                ch = target_text[j]
                if ch == "{":
                    depth += 1
                    seen_open = True
                elif ch == "}":
                    depth -= 1
                    if seen_open and depth == 0:
                        end_i = j + 1
                        consumed += 1
                        break
                j += 1
            else:
                raise SystemExit("unterminated server{} block while consuming legacy app.example.org region")
            # If still need to consume another, look for the next server { right after end_i.
            if consumed < 2:
                m_next = re.search(r"server\s*\{", target_text[end_i:])
                if not m_next:
                    raise SystemExit("could not find the second app.example.org `server {` block")
                end_i = end_i + m_next.start()
        # Splice.
        before = target_text[:start]
        after = target_text[end_i:]
        # Trim trailing blank lines before insertion to avoid creeping growth.
        new_text = before.rstrip() + "\n\n" + managed_block + "\n" + after.lstrip("\n")
        return new_text, "wrap_legacy"

    # Case 3 — no app.example.org region exists yet.  Insert before the
    # final `}` of the http{} block (best-effort).
    http_close = list(re.finditer(r"\n\}\s*$", target_text, flags=re.MULTILINE))
    if not http_close:
        raise SystemExit("target has no recognizable voc region AND no clear http{} terminator — aborting")
    insert_at = http_close[-1].start()
    new_text = target_text[:insert_at] + "\n" + managed_block + "\n" + target_text[insert_at:]
    return new_text, "insert_fresh"


def show_diff(before: str, after: str, before_label: str, after_label: str) -> None:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=before_label,
        tofile=after_label,
        n=3,
    )
    sys.stdout.write("".join(diff))


def docker_validate(candidate_path: Path) -> bool:
    """Run `docker exec nginx-proxy nginx -t` against the candidate.

    Host /tmp is NOT shared with container /tmp on ops_host's nginx-proxy
    (single-file mount only). So we must `docker cp` the candidate INTO the
    container first, validate the in-container path, then clean up.

    Returns True iff `nginx -t` exits 0.
    """
    if shutil.which("docker") is None:
        print("[validate] docker not on PATH; skipping nginx -t", file=sys.stderr)
        return False
    in_container_path = "/tmp/nginx.conf.candidate.splice"
    # Clean stale before copy (idempotent).
    subprocess.run(
        ["docker", "exec", "nginx-proxy", "rm", "-f", in_container_path],
        capture_output=True, text=True,
    )
    cp = subprocess.run(
        ["docker", "cp", str(candidate_path), f"nginx-proxy:{in_container_path}"],
        capture_output=True, text=True,
    )
    if cp.returncode != 0:
        sys.stderr.write(cp.stderr)
        print("[validate] docker cp failed — refusing to claim PASS", file=sys.stderr)
        return False
    cmd = ["docker", "exec", "nginx-proxy", "nginx", "-t", "-c", in_container_path]
    print("[validate] $", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    sys.stderr.write(r.stderr)
    # Best-effort cleanup; don't fail validation on cleanup errors.
    subprocess.run(
        ["docker", "exec", "nginx-proxy", "rm", "-f", in_container_path],
        capture_output=True, text=True,
    )
    return r.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--canonical", required=True, type=Path,
                    help="Path to canonical app.example.org.conf (in repo).")
    ap.add_argument("--target", required=True, type=Path,
                    help="Path to live /opt/nginx-proxy/nginx.conf.")
    ap.add_argument("--candidate", required=True, type=Path,
                    help="Where to write the spliced result (e.g. /tmp/nginx.conf.candidate).")
    ap.add_argument("--validate", action="store_true",
                    help="Run `docker exec nginx-proxy nginx -t -c <candidate>` after writing.")
    ap.add_argument("--apply", action="store_true",
                    help="DANGEROUS: copy candidate over target. Do not pass unless explicitly authorized.")
    ap.add_argument("--quiet", action="store_true",
                    help="Suppress diff output (still writes candidate).")
    args = ap.parse_args()

    if not args.canonical.is_file():
        print(f"canonical not found: {args.canonical}", file=sys.stderr); return 2
    if not args.target.is_file():
        print(f"target not found: {args.target}", file=sys.stderr); return 2

    canonical = args.canonical.read_text(encoding="utf-8").rstrip() + "\n"
    target = args.target.read_text(encoding="utf-8")

    new_target, change_kind = splice_into_target(target, canonical)

    if new_target == target:
        print(f"[splice] no changes (already managed; canonical matches live).")
        # Still write candidate so the operator can compare.
        args.candidate.write_text(new_target, encoding="utf-8")
        return 0

    args.candidate.write_text(new_target, encoding="utf-8")
    print(f"[splice] mode={change_kind}  candidate={args.candidate}")

    if not args.quiet:
        show_diff(target, new_target,
                  before_label=f"a/{args.target}",
                  after_label=f"b/{args.candidate}")

    if args.validate:
        if not docker_validate(args.candidate):
            print("[validate] FAILED — refusing to --apply.", file=sys.stderr)
            return 3
        print("[validate] PASS")

    if args.apply:
        if not args.validate:
            print("[apply] refusing to apply without --validate", file=sys.stderr); return 4
        backup = args.target.with_suffix(args.target.suffix + ".bak-splice")
        shutil.copy2(args.target, backup)
        shutil.copy2(args.candidate, args.target)
        print(f"[apply] backup={backup}  target={args.target}")
        print("[apply] Run `docker restart nginx-proxy` (FULL restart, NOT reload).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
