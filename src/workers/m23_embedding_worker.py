"""M23 embedding worker — bge-m3 (Ollama) / voyage-3 (Anthropic) embeddings
+ nightly clustering over voc_complaints.case.

Typer CLI with two subcommands:

  compute-embeddings : 5-min systemd cron. Scans voc_complaints.case WHERE
                       summary IS NOT NULL AND voc_case_id NOT IN
                       (SELECT voc_case_id FROM incident_intelligence.case_embedding)
                       ORDER BY received_at DESC. For each row, calls Ollama
                       (bge-m3) at OLLAMA_BGE_M3_URL. Falls back to Anthropic
                       voyage-3 ONLY if env VOC_EMBED_ANTHROPIC_FALLBACK=1.
                       Cost tracking per row; advisory lock 822.

  recompute-clusters : Daily 03:30 UTC. Reads all case_embedding rows from the
                       last 90 days, runs simple k-means (numpy-only — no
                       sklearn dep). Atomically TRUNCATE + INSERT recurrence_cluster
                       and cluster_membership inside one transaction so consumers
                       see consistent snapshots. Advisory lock 823.

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 23 (line 115).
Connection: psycopg[binary] sync, voc_incident_intel role.

# DESCRIPTIVE — caching only, no batching
(LLM cost engineering exemption: embeddings ARE batched at the HTTP layer per
provider — bge-m3 takes one input per request; voyage-3 supports batching but
v1-slim keeps loop-per-row to make cost-per-row attribution exact.)

Exit codes (src.workers._cli.ExitCode):
  0 = ok            | 1 = upstream-error (Ollama / Anthropic unreachable)
  2 = data-error    | 3 = config-error (DB unreachable / role unset)
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import VocIntelEmbedSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Advisory lock keys — disjoint from M16 (816/817/818/819) and existing workers.
_LOCK_EMBED = 822  # compute-embeddings
_LOCK_CLUSTER = 823  # recompute-clusters

# Embedding model surface
_EMBED_DIM = 1024  # bge-m3 default; voyage-3 also 1024
_BGE_M3_MODEL = "bge-m3"
_VOYAGE_3_MODEL = "voyage-3"

# Per-row HTTP timeouts
_OLLAMA_TIMEOUT_S = 20.0
_ANTHROPIC_TIMEOUT_S = 30.0

# Cluster recompute window — caps memory + keeps centroids relevant
_CLUSTER_WINDOW_DAYS = 90

# k-means tunables (v1-slim)
_CLUSTER_K_DEFAULT = 20
_CLUSTER_MAX_ITER = 30
_CLUSTER_MIN_CASES = 5  # below this, skip recompute (not enough data)


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_EMBEDS_OK = Counter(
        "voc_incident_intel_embeddings_total",
        "Embedding rows produced by m23 worker, by provider",
        ["provider"],
    )
    _M_EMBEDS_FAIL = Counter(
        "voc_incident_intel_embedding_errors_total",
        "Embedding errors by provider",
        ["provider", "reason"],
    )
    _M_CLUSTERS = Counter(
        "voc_incident_intel_clusters_recomputed_total",
        "Cluster recompute runs",
    )
else:  # pragma: no cover
    _M_EMBEDS_OK = _M_EMBEDS_FAIL = _M_CLUSTERS = None


def _metric_inc(metric, labels: Optional[dict] = None, n: int = 1) -> None:
    if metric is None or n == 0:
        return
    try:
        if labels:
            metric.labels(**labels).inc(n)
        else:
            metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_incident_intel sole writer
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_incident_intel via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_incident_intel", autocommit=False)


def _try_advisory_lock(conn, key: int) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, key: int) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Embedding provider — bge-m3 via Ollama (primary) + Anthropic voyage-3 (fallback)
# ---------------------------------------------------------------------------


@dataclass
class _EmbedResult:
    vector: list[float]
    model: str
    cost_usd: float


def _embed_bge_m3_ollama(text: str, base_url: str) -> _EmbedResult:
    """Call Ollama at `{base_url}/api/embeddings` with model bge-m3.

    Ollama returns shape: {"embedding": [float, ...]}.
    Cost = $0 (local). Pre-existing infra at OLLAMA_BGE_M3_URL.
    """
    import httpx  # type: ignore[import]

    url = base_url.rstrip("/") + "/api/embeddings"
    resp = httpx.post(
        url,
        json={"model": _BGE_M3_MODEL, "prompt": text[:8192]},
        timeout=_OLLAMA_TIMEOUT_S,
    )
    resp.raise_for_status()
    payload = resp.json()
    vec = payload.get("embedding") or []
    if not isinstance(vec, list) or len(vec) == 0:
        raise RuntimeError(f"ollama bge-m3 returned empty embedding payload: {payload!r}"[:300])
    # M23 iter-2 fix (F6): hard-raise on dim mismatch. The prior silent
    # pad/trim was honor-system DNA — if Ollama got reconfigured to serve
    # a non-bge-m3 model (e.g. nomic-embed-text at 768d), the worker would
    # zero-pad to 1024 and corrupt every downstream cosine similarity +
    # cluster centroid silently. Raising surfaces the misconfig at the
    # first call; row gets counted as failed and the worker emits status
    # 'error' or 'partial', visible via sync_state + Prometheus.
    if len(vec) != _EMBED_DIM:
        raise ValueError(f"bge-m3 returned {len(vec)} dims, expected {_EMBED_DIM} — " "model swap or Ollama misconfig?")
    return _EmbedResult(vector=[float(x) for x in vec], model=_BGE_M3_MODEL, cost_usd=0.0)


def _embed_voyage_anthropic(text: str) -> _EmbedResult:
    """Anthropic-routed voyage-3 fallback.

    Anthropic doesn't host an embedding endpoint directly — this fallback
    uses voyage-3 via the voyageai SDK if available, else raises. Keeping
    the surface thin so v1.1+ can swap providers without touching the worker
    main loop.
    """
    try:
        import voyageai  # type: ignore[import]
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "voyageai SDK not installed; cannot fall back from Ollama. "
            "Either fix Ollama URL or pip install voyageai."
        ) from exc

    api_key = os.environ.get("VOYAGE_API_KEY", "").strip()
    if not api_key:  # pragma: no cover
        raise RuntimeError("VOYAGE_API_KEY env not set; cannot use voyage-3 fallback")

    client = voyageai.Client(api_key=api_key)
    result = client.embed([text[:8192]], model=_VOYAGE_3_MODEL, input_type="document")
    vecs = getattr(result, "embeddings", None) or []
    if not vecs or not isinstance(vecs[0], list):  # pragma: no cover
        raise RuntimeError(f"voyage-3 returned no embeddings: {result!r}"[:300])
    vec = vecs[0]
    if len(vec) > _EMBED_DIM:
        vec = vec[:_EMBED_DIM]
    elif len(vec) < _EMBED_DIM:
        vec = list(vec) + [0.0] * (_EMBED_DIM - len(vec))
    # voyage-3 is ~$0.06 / 1M tokens. Per-row rough cost = chars/4 tokens * 0.06/1M.
    approx_tokens = max(1, len(text) // 4)
    cost = approx_tokens * 6e-8
    return _EmbedResult(vector=[float(x) for x in vec], model=_VOYAGE_3_MODEL, cost_usd=cost)


def _embed_one(text: str, log: logging.Logger) -> Optional[_EmbedResult]:
    """Try Ollama first; fall back to voyage-3 only if env opts in."""
    ollama_url = os.environ.get("OLLAMA_BGE_M3_URL", "").strip()
    if ollama_url:
        try:
            return _embed_bge_m3_ollama(text, ollama_url)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "ollama_embed_failed",
                extra={"reason": str(exc)[:200]},
            )
            _metric_inc(_M_EMBEDS_FAIL, {"provider": "bge-m3", "reason": "http_error"})

    fallback_on = os.environ.get("VOC_EMBED_ANTHROPIC_FALLBACK", "0") == "1"
    if not fallback_on:
        return None

    try:
        return _embed_voyage_anthropic(text)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "voyage_embed_failed",
            extra={"reason": str(exc)[:200]},
        )
        _metric_inc(_M_EMBEDS_FAIL, {"provider": "voyage-3", "reason": "http_error"})
        return None


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------


_SCAN_CASES_SQL = """
SELECT c.voc_case_id, c.summary
  FROM voc_complaints.case c
 WHERE c.summary IS NOT NULL
   AND LENGTH(c.summary) > 0
   AND NOT EXISTS (
        SELECT 1 FROM incident_intelligence.case_embedding e
         WHERE e.voc_case_id = c.voc_case_id
   )
 ORDER BY c.received_at DESC
 LIMIT %s
"""


_UPSERT_EMBEDDING_SQL = """
INSERT INTO incident_intelligence.case_embedding (voc_case_id, embedding, model, cost_usd)
VALUES (%s, %s::vector, %s, %s)
ON CONFLICT (voc_case_id) DO UPDATE SET
    embedding    = EXCLUDED.embedding,
    model        = EXCLUDED.model,
    generated_at = NOW(),
    cost_usd     = EXCLUDED.cost_usd
"""


_UPDATE_SYNC_STATE_SQL = """
UPDATE incident_intelligence.sync_state
   SET last_run_at = NOW(),
       last_run_rows_processed = %s,
       last_run_status = %s,
       last_error = %s
 WHERE worker_name = %s
"""


_FETCH_EMBEDDINGS_FOR_CLUSTER_SQL = """
SELECT e.voc_case_id, e.embedding, c.voc_category, c.received_at
  FROM incident_intelligence.case_embedding e
  JOIN voc_complaints.case c ON c.voc_case_id = e.voc_case_id
 WHERE e.generated_at > NOW() - INTERVAL '%s days'
 ORDER BY e.generated_at DESC
"""


_TRUNCATE_CLUSTERS_SQL = """
TRUNCATE incident_intelligence.cluster_membership;
TRUNCATE incident_intelligence.recurrence_cluster RESTART IDENTITY CASCADE;
"""


_INSERT_CLUSTER_SQL = """
INSERT INTO incident_intelligence.recurrence_cluster
       (label, voc_category, member_count, first_seen_at, last_seen_at, centroid, computed_at)
VALUES (%s,    %s,           %s,           %s,            %s,           %s::vector, NOW())
RETURNING cluster_id
"""


_INSERT_MEMBERSHIP_SQL = """
INSERT INTO incident_intelligence.cluster_membership (voc_case_id, cluster_id, similarity)
VALUES (%s, %s, %s)
"""


def _vector_to_pg(vec: Iterable[float]) -> str:
    """psycopg auto-cast: render Python list as the literal '[1.0, 2.0, ...]' that
    pgvector parses via the ::vector cast.
    """
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


def _pg_to_vector(s: Any) -> list[float]:
    """Parse pgvector return value (str like '[0.1,0.2,...]' or list)."""
    if isinstance(s, list):
        return [float(x) for x in s]
    if isinstance(s, str):
        body = s.strip().lstrip("[").rstrip("]")
        if not body:
            return []
        return [float(x) for x in body.split(",")]
    return []


# ---------------------------------------------------------------------------
# k-means (numpy only — no sklearn dep in v1-slim)
# ---------------------------------------------------------------------------


def _kmeans(vectors: list[list[float]], k: int, max_iter: int = _CLUSTER_MAX_ITER):
    """Numpy k-means. Returns (labels: list[int], centroids: list[list[float]]).

    Deterministic seed for reproducibility (seed=42). Bounded by max_iter;
    no convergence detection beyond "centroid delta < 1e-4".

    M23 iter-2 fix (F1): replaced full (n x k x d) broadcast distance tensor
    with a per-cluster vectorized inner loop. Old path allocated
    n * k * d * 4 bytes (e.g. 10K x 20 x 1024 float32 = ~820 MB) every
    iteration and would SIGKILL the worker once M16 backfilled cases
    acquired summaries. New path holds at most one (n,) float32 distance
    array (~40 KB at n=10K) plus a (k, n) min-distance buffer (~800 KB
    at k=20, n=10K). Peak alloc dominated by X itself (n * d * 4).
    """
    import numpy as np  # type: ignore[import]

    X = np.asarray(vectors, dtype=np.float32)
    n = X.shape[0]
    if n == 0 or k <= 0:
        return [], []
    k = min(k, n)
    rng = np.random.default_rng(42)
    # K-means++ init (lite version): pick k distinct random indices.
    idx = rng.choice(n, size=k, replace=False)
    centroids = X[idx].copy()
    labels = np.zeros(n, dtype=np.int32)
    # Pre-allocated (k, n) buffer reused every iteration — replaces the
    # ephemeral (n, k, d) broadcast tensor. Streaming per-cluster ||X - c||
    # keeps peak alloc at O(n) per cluster instead of O(n*k*d).
    dist_buf = np.empty((k, n), dtype=np.float32)
    for _ in range(max_iter):
        # Per-cluster distance scan: (n, d) - (d,) -> (n, d), norm -> (n,).
        # Memory footprint per iteration: one (n, d) temp + one (n,) norm.
        for ci in range(k):
            diff = X - centroids[ci]
            dist_buf[ci] = np.linalg.norm(diff, axis=1)
        new_labels = np.argmin(dist_buf, axis=0).astype(np.int32)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        # Update centroids.
        new_centroids = np.zeros_like(centroids)
        for ci in range(k):
            mask = labels == ci
            if mask.sum() > 0:
                new_centroids[ci] = X[mask].mean(axis=0)
            else:
                new_centroids[ci] = centroids[ci]
        if np.linalg.norm(new_centroids - centroids) < 1e-4:
            centroids = new_centroids
            break
        centroids = new_centroids
    return labels.tolist(), centroids.tolist()


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    import numpy as np  # type: ignore[import]

    av = np.asarray(a, dtype=np.float32)
    bv = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(av))
    nb = float(np.linalg.norm(bv))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(av.dot(bv) / (na * nb))


# ---------------------------------------------------------------------------
# compute-embeddings
# ---------------------------------------------------------------------------


def _run_compute_embeddings(
    conn,
    limit: int,
    dry_run: bool,
    log: logging.Logger,
) -> dict[str, Any]:
    """Scan voc_complaints.case missing embeddings; embed; upsert."""
    seen = 0
    written = 0
    failed = 0
    cost_total = 0.0
    by_provider: dict[str, int] = {}

    with conn.cursor() as cur:
        cur.execute(_SCAN_CASES_SQL, (int(limit),))
        rows = cur.fetchall()

    seen = len(rows)
    log.info("scan_done", extra={"rows": seen, "limit": limit})

    if dry_run or not rows:
        return {
            "seen": seen,
            "written": 0,
            "failed": 0,
            "cost_usd": 0.0,
            "by_provider": {},
            "dry_run": dry_run,
        }

    for voc_case_id, summary in rows:
        try:
            # Per-row SAVEPOINT — isolates failures from the rest of the batch.
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT row_sp")
                try:
                    result = _embed_one(summary, log)
                    if result is None:
                        cur.execute("RELEASE SAVEPOINT row_sp")
                        failed += 1
                        continue
                    pg_vec = _vector_to_pg(result.vector)
                    cur.execute(
                        _UPSERT_EMBEDDING_SQL,
                        (int(voc_case_id), pg_vec, result.model, float(result.cost_usd)),
                    )
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    written += 1
                    cost_total += float(result.cost_usd)
                    by_provider[result.model] = by_provider.get(result.model, 0) + 1
                    _metric_inc(_M_EMBEDS_OK, {"provider": result.model})
                except Exception as exc:  # noqa: BLE001
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT row_sp")
                        cur.execute("RELEASE SAVEPOINT row_sp")
                    except Exception:  # pragma: no cover
                        pass
                    failed += 1
                    log.warning(
                        "row_upsert_failed",
                        extra={
                            "voc_case_id": int(voc_case_id),
                            "reason": str(exc)[:200],
                        },
                    )
                    continue
            # Commit every 25 rows to avoid long-running tx in case Ollama
            # is slow on early rows.
            if written % 25 == 0 and written > 0:
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            failed += 1
            log.warning(
                "outer_row_failed",
                extra={
                    "voc_case_id": int(voc_case_id),
                    "reason": str(exc)[:200],
                },
            )

    try:
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.error("final_commit_failed", extra={"reason": str(exc)[:200]})

    return {
        "seen": seen,
        "written": written,
        "failed": failed,
        "cost_usd": float(cost_total),
        "by_provider": by_provider,
        "dry_run": False,
    }


# ---------------------------------------------------------------------------
# recompute-clusters
# ---------------------------------------------------------------------------


def _run_recompute_clusters(
    conn,
    k: int,
    dry_run: bool,
    log: logging.Logger,
) -> dict[str, Any]:
    """Read last-window embeddings; run k-means; rewrite cluster tables atomically."""
    # Note: psycopg can't parameterise INTERVAL literals via %s directly — use a
    # literal format with the trusted CONST window value.
    sql = _FETCH_EMBEDDINGS_FOR_CLUSTER_SQL.replace("%s days", f"{int(_CLUSTER_WINDOW_DAYS)} days")
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()

    n = len(rows)
    log.info("cluster_fetch_done", extra={"rows": n, "window_days": _CLUSTER_WINDOW_DAYS})

    if n < _CLUSTER_MIN_CASES:
        log.info("skip_recompute_too_few_cases", extra={"rows": n, "min": _CLUSTER_MIN_CASES})
        return {
            "cases_in_window": n,
            "clusters_created": 0,
            "members_written": 0,
            "k_used": 0,
            "skipped": True,
            "dry_run": dry_run,
        }

    case_ids: list[int] = []
    vectors: list[list[float]] = []
    categories: list[Optional[str]] = []
    received_ats: list[datetime] = []
    for row in rows:
        voc_case_id, embedding, voc_category, received_at = row
        case_ids.append(int(voc_case_id))
        vectors.append(_pg_to_vector(embedding))
        categories.append(voc_category)
        received_ats.append(received_at)

    k_use = max(2, min(k, n // 2)) if n >= 4 else 2
    labels, centroids = _kmeans(vectors, k=k_use)
    if not labels:
        return {
            "cases_in_window": n,
            "clusters_created": 0,
            "members_written": 0,
            "k_used": 0,
            "skipped": True,
            "dry_run": dry_run,
        }

    # Build cluster summary structures.
    cluster_to_members: dict[int, list[int]] = {}  # cluster_id (label) -> [row_index]
    for ridx, lbl in enumerate(labels):
        cluster_to_members.setdefault(lbl, []).append(ridx)

    if dry_run:
        return {
            "cases_in_window": n,
            "clusters_created": len(cluster_to_members),
            "members_written": n,
            "k_used": k_use,
            "skipped": False,
            "dry_run": True,
        }

    # Atomic rewrite — TRUNCATE + INSERT inside one transaction so consumers
    # never see a partial state.
    clusters_created = 0
    members_written = 0
    try:
        with conn.cursor() as cur:
            # Two TRUNCATE statements; cluster_membership first (FK depends on cluster).
            cur.execute("TRUNCATE incident_intelligence.cluster_membership")
            cur.execute("TRUNCATE incident_intelligence.recurrence_cluster RESTART IDENTITY CASCADE")

            for cluster_label, row_indices in cluster_to_members.items():
                # Modal voc_category over members.
                cat_counts: dict[str, int] = {}
                for ri in row_indices:
                    cat = categories[ri]
                    if cat:
                        cat_counts[cat] = cat_counts.get(cat, 0) + 1
                modal_cat = max(cat_counts, key=cat_counts.get) if cat_counts else None
                # Member-time window.
                member_dates = [received_ats[ri] for ri in row_indices if received_ats[ri] is not None]
                first_seen = min(member_dates) if member_dates else None
                last_seen = max(member_dates) if member_dates else None
                centroid_vec = centroids[cluster_label]
                # Label: "category × N cases" — light, human-readable.
                label_str = f"{modal_cat or 'unclassified'} × {len(row_indices)} cases"

                cur.execute(
                    _INSERT_CLUSTER_SQL,
                    (
                        label_str,
                        modal_cat,
                        len(row_indices),
                        first_seen,
                        last_seen,
                        _vector_to_pg(centroid_vec),
                    ),
                )
                db_cluster_id = int(cur.fetchone()[0])
                clusters_created += 1

                for ri in row_indices:
                    sim = _cosine_similarity(vectors[ri], centroid_vec)
                    # Clamp [0,1] for NUMERIC(4,3).
                    sim_clamped = max(0.0, min(1.0, sim))
                    cur.execute(
                        _INSERT_MEMBERSHIP_SQL,
                        (case_ids[ri], db_cluster_id, round(sim_clamped, 3)),
                    )
                    members_written += 1

        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.error("recompute_failed", extra={"reason": str(exc)[:200]})
        raise

    _metric_inc(_M_CLUSTERS)

    return {
        "cases_in_window": n,
        "clusters_created": clusters_created,
        "members_written": members_written,
        "k_used": k_use,
        "skipped": False,
        "dry_run": False,
    }


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="m23-embedding-worker",
    help=(
        "M23 incident_intelligence worker — bge-m3 embeddings (Ollama) + "
        "nightly k-means clustering. Subcommands: compute-embeddings | "
        "recompute-clusters."
    ),
    add_completion=False,
)


@app.command("compute-embeddings")
def cli_compute_embeddings(
    limit: int = typer.Option(
        100,
        "--limit",
        help="Max cases scanned in one run.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Scan + report; do NOT call provider or write.",
    ),
) -> None:
    """Scan voc_complaints.case for cases missing embeddings; upsert."""
    log = setup_worker_logging("m23-embedding-worker")
    start = time.monotonic()
    summary = VocIntelEmbedSummary(mode="compute-embeddings", dry_run=dry_run)

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn, _LOCK_EMBED):
            summary.status = "lock_not_acquired"
            log.info("lock_not_acquired", extra={"lock": _LOCK_EMBED})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info("compute_embeddings_start", extra={"limit": limit, "dry_run": dry_run})
            result = _run_compute_embeddings(conn, limit=limit, dry_run=dry_run, log=log)
            summary.rows_seen = int(result.get("seen", 0))
            summary.rows_written = int(result.get("written", 0))
            summary.rows_failed = int(result.get("failed", 0))
            summary.cost_usd_total = float(result.get("cost_usd", 0.0))
            summary.by_provider = dict(result.get("by_provider", {}))

            # Watermark
            if not dry_run:
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            _UPDATE_SYNC_STATE_SQL,
                            (
                                summary.rows_written,
                                "ok" if summary.rows_failed == 0 else "partial",
                                None,
                                "embed_compute",
                            ),
                        )
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    log.warning(
                        "sync_state_update_failed",
                        extra={"reason": str(exc)[:200]},
                    )

            if dry_run:
                summary.status = "dry_run"
            elif summary.rows_failed > 0 and summary.rows_written == 0:
                summary.status = "error"
                summary.error = "all embed calls failed (Ollama unreachable + no fallback?)"
            elif summary.rows_failed > 0:
                summary.status = "partial"
        finally:
            _release_advisory_lock(conn, _LOCK_EMBED)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = round(time.monotonic() - start, 3)
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("recompute-clusters")
def cli_recompute_clusters(
    k: int = typer.Option(
        _CLUSTER_K_DEFAULT,
        "--k",
        help="Target number of clusters (k-means).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Compute clusters in-memory; do NOT TRUNCATE/INSERT.",
    ),
) -> None:
    """Run nightly k-means over the last 90 days of case embeddings."""
    log = setup_worker_logging("m23-embedding-worker")
    start = time.monotonic()
    summary = VocIntelEmbedSummary(mode="recompute-clusters", dry_run=dry_run)

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn, _LOCK_CLUSTER):
            summary.status = "lock_not_acquired"
            log.info("lock_not_acquired", extra={"lock": _LOCK_CLUSTER})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info("recompute_clusters_start", extra={"k": k, "dry_run": dry_run})
            try:
                result = _run_recompute_clusters(conn, k=k, dry_run=dry_run, log=log)
            except Exception as exc:  # noqa: BLE001
                summary.status = "error"
                summary.error = f"recompute failed: {str(exc)[:200]}"
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)

            summary.rows_seen = int(result.get("cases_in_window", 0))
            summary.clusters_created = int(result.get("clusters_created", 0))
            summary.members_written = int(result.get("members_written", 0))
            summary.k_used = int(result.get("k_used", 0))
            summary.cluster_skipped = bool(result.get("skipped", False))

            if not dry_run and not summary.cluster_skipped:
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            _UPDATE_SYNC_STATE_SQL,
                            (
                                summary.members_written,
                                "ok",
                                None,
                                "cluster_recompute",
                            ),
                        )
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    log.warning(
                        "sync_state_update_failed",
                        extra={"reason": str(exc)[:200]},
                    )

            if dry_run:
                summary.status = "dry_run"
            elif summary.cluster_skipped:
                summary.status = "skipped_too_few"
        finally:
            _release_advisory_lock(conn, _LOCK_CLUSTER)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = round(time.monotonic() - start, 3)
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
