"""
stt-worker — LLD §6.

Transcribes a single audio file for a given queue row.
Provider chain: Groq Whisper Large v3 (primary) → OpenAI Whisper (fallback).
Hash-cache prevents double-spend: second invocation on same recording exits 0, cached=True.

Invocation (LLD §6.2):
    python -m src.workers.stt_worker --queue-id INT [--lang-hint en|hi|kn]
                                     [--provider groq|openai] [--dry-run]

Exit codes:
    0 = ok | 1 = upstream-error (both providers down) | 2 = data-error (file unreadable)
    3 = config-error

Stdout summary fields (LLD §6.3):
    transcript_id, queue_id, raw_text_length (NOT text — PII surface),
    language, confidence, stt_provider, stt_model, duration_s, cached.

Phase 1: Groq → OpenAI with hash-cache. DB calls gated behind a real DB connection.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import TranscriptResult

app = typer.Typer(
    name="stt-worker",
    help="Transcribe one audio file for a callback queue row. See LLD §6.",
    add_completion=False,
)

# Supported language hints (LLD §6.5 provider pseudocode + §6.3 language field).
_SUPPORTED_LANG_HINTS = {"en", "hi", "kn"}

# Provider constants
_GROQ_MODEL = "whisper-large-v3"
_OPENAI_MODEL = "whisper-1"

# Channel labels (Left=Agent, Right=Customer — verified 2026-05-07 on TelephonyProvider recordings)
CHANNEL_LABELS = {0: "Agent", 1: "Customer"}

# Recording-host hosts known to return 403 from the VPS (access-locked since
# 2026-05-16 — see memory/project_cdr_recording_host_split.md). A recording from
# one of these can never be downloaded for STT, so a missing local file for it is
# EXPECTED, not a data error: skip cleanly (exit OK) instead of failing the unit
# (which cascaded the pipeline-sweeper to a permanently-red state, 2026-06-19).
# Kookoo-hosted recordings are public + downloadable and are NOT in this list.
_HOST_LOCKED_RECORDING_MARKERS = ("3m-pu.TelephonyProvider.com", ".TelephonyProvider.com")


def _is_host_locked_recording(url: Optional[str]) -> bool:
    """True if the recording URL is on a known 403-locked host (un-fetchable)."""
    if not url:
        return False
    return any(marker in url for marker in _HOST_LOCKED_RECORDING_MARKERS)


# ---------------------------------------------------------------------------
# Audio utilities (lifted from tools/listen_call.py — same proven pattern)
# ---------------------------------------------------------------------------


def _sha256_file(p: Path) -> str:
    """SHA-256 of file bytes — cache key."""
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_stereo(mp3_path: Path) -> bool:
    """Return True iff mp3 has >= 2 audio channels."""
    try:
        from mutagen.mp3 import MP3

        return MP3(mp3_path).info.channels >= 2
    except Exception:
        try:
            import av

            with av.open(str(mp3_path)) as c:
                return c.streams.audio[0].codec_context.layout.nb_channels >= 2
        except Exception:
            return False


def _split_stereo_to_wavs(mp3_path: Path) -> tuple[Path, Path]:
    """Decode stereo mp3 → two mono 16-bit PCM WAV files.
    Left=Agent (ch 0), Right=Customer (ch 1).
    Returns (left_wav, right_wav).
    """
    import wave

    import av
    import numpy as np

    container = av.open(str(mp3_path))
    stream = container.streams.audio[0]
    src_rate = stream.codec_context.sample_rate
    L_chunks, R_chunks = [], []
    for frame in container.decode(stream):
        arr = frame.to_ndarray()
        if arr.ndim == 2 and arr.shape[0] == 2:
            L = arr[0]
            R = arr[1]
        elif arr.shape[0] == 1:
            flat = arr[0]
            L = flat[0::2]
            R = flat[1::2]
        else:
            L = R = arr.flatten()
        L_chunks.append(L)
        R_chunks.append(R)
    container.close()

    L = np.concatenate(L_chunks).astype("float32")
    R = np.concatenate(R_chunks).astype("float32")
    L_i16 = (L * 32767).clip(-32768, 32767).astype("int16")
    R_i16 = (R * 32767).clip(-32768, 32767).astype("int16")

    base = mp3_path.with_suffix("")
    left_wav = base.parent / f"{base.name}.L.wav"
    right_wav = base.parent / f"{base.name}.R.wav"
    for path, data in [(left_wav, L_i16), (right_wav, R_i16)]:
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(src_rate)
            w.writeframes(data.tobytes())
    return left_wav, right_wav


# ---------------------------------------------------------------------------
# STT provider calls
# ---------------------------------------------------------------------------


def _transcribe_groq(
    audio_path: Path, lang_hint: Optional[str]
) -> tuple[str, list[dict], Optional[str], Optional[float]]:
    """Call Groq Whisper Large v3. Returns (text, segments, language, duration_s)."""
    from groq import Groq

    client = Groq(api_key=os.environ["GROQ_API_KEY"])
    with open(audio_path, "rb") as fh:
        kwargs: dict = {
            "file": (audio_path.name, fh.read()),
            "model": _GROQ_MODEL,
            "response_format": "verbose_json",
        }
        if lang_hint:
            kwargs["language"] = lang_hint
        resp = client.audio.transcriptions.create(**kwargs)
    text = getattr(resp, "text", None) or (resp.get("text", "") if isinstance(resp, dict) else "")
    lang = getattr(resp, "language", None) or (resp.get("language") if isinstance(resp, dict) else None)
    dur = getattr(resp, "duration", None) or (resp.get("duration") if isinstance(resp, dict) else None)
    segs_raw = getattr(resp, "segments", None) or (resp.get("segments", []) if isinstance(resp, dict) else [])
    segs = []
    for s in segs_raw or []:
        if isinstance(s, dict):
            segs.append({"start": s.get("start", 0.0), "end": s.get("end", 0.0), "text": (s.get("text") or "").strip()})
        else:
            segs.append(
                {
                    "start": getattr(s, "start", 0.0),
                    "end": getattr(s, "end", 0.0),
                    "text": (getattr(s, "text", "") or "").strip(),
                }
            )
    return text, segs, lang, dur


def _transcribe_openai(
    audio_path: Path, lang_hint: Optional[str]
) -> tuple[str, list[dict], Optional[str], Optional[float]]:
    """Call OpenAI Whisper-1 fallback. Returns (text, segments, language, duration_s)."""
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    with open(audio_path, "rb") as fh:
        kwargs: dict = {"file": fh, "model": _OPENAI_MODEL, "response_format": "verbose_json"}
        if lang_hint:
            kwargs["language"] = lang_hint
        resp = client.audio.transcriptions.create(**kwargs)
    text = resp.text
    lang = getattr(resp, "language", None)
    dur = getattr(resp, "duration", None)
    segs_raw = getattr(resp, "segments", []) or []
    segs = [
        {
            "start": getattr(s, "start", 0.0),
            "end": getattr(s, "end", 0.0),
            "text": (getattr(s, "text", "") or "").strip(),
        }
        for s in segs_raw
    ]
    return text, segs, lang, dur


def _merge_speaker_segments(left_segs: list[dict], right_segs: list[dict]) -> str:
    """Merge per-channel segments → **Agent:** / **Customer:** labeled transcript."""
    tagged = [(s["start"], "Agent", s["text"]) for s in left_segs if s.get("text")]
    tagged += [(s["start"], "Customer", s["text"]) for s in right_segs if s.get("text")]
    tagged.sort(key=lambda x: x[0])

    out, cur_speaker, cur_text = [], None, []
    for _start, speaker, text in tagged:
        if speaker != cur_speaker:
            if cur_speaker is not None:
                out.append(f"**{cur_speaker}:** {' '.join(cur_text).strip()}")
            cur_speaker = speaker
            cur_text = [text]
        else:
            cur_text.append(text)
    if cur_speaker:
        out.append(f"**{cur_speaker}:** {' '.join(cur_text).strip()}")
    return "\n\n".join(out)


def transcribe_file(
    mp3_path: Path,
    lang_hint: Optional[str],
    provider: str = "groq",
) -> tuple[str, str, str, Optional[str], Optional[float]]:
    """Transcribe mp3 with stereo-split + speaker labels.

    Returns (raw_text, stt_provider, stt_model, language, duration_s).
    Provider chain: groq (primary) → openai (fallback on error).
    Stereo: split L/R → transcribe each → merge with Agent/Customer labels.
    Mono: single Whisper call, no labels.
    """
    errors = []

    def _call_provider(p: str, audio: Path) -> tuple[str, list[dict], Optional[str], Optional[float], str, str]:
        if p == "groq" and os.environ.get("GROQ_API_KEY"):
            try:
                text, segs, lang, dur = _transcribe_groq(audio, lang_hint)
                return text, segs, lang, dur, "groq", _GROQ_MODEL
            except Exception as e:
                errors.append(f"groq: {type(e).__name__}: {e}")
        if os.environ.get("OPENAI_API_KEY"):
            try:
                text, segs, lang, dur = _transcribe_openai(audio, lang_hint)
                return text, segs, lang, dur, "openai", _OPENAI_MODEL
            except Exception as e:
                errors.append(f"openai: {type(e).__name__}: {e}")
        raise RuntimeError(
            "STT failed on all providers: " + " | ".join(errors)
            if errors
            else "no STT credentials (need GROQ_API_KEY or OPENAI_API_KEY)"
        )

    # Try stereo split first
    if _is_stereo(mp3_path):
        try:
            left_wav, right_wav = _split_stereo_to_wavs(mp3_path)
        except Exception as e:
            # Stereo split failed — fall through to mono
            errors.append(f"stereo_split: {type(e).__name__}: {e}")
        else:
            l_text, l_segs, l_lang, l_dur, prov, model = _call_provider(provider, left_wav)
            r_text, r_segs, r_lang, r_dur, _, _ = _call_provider(provider, right_wav)
            labeled = _merge_speaker_segments(l_segs, r_segs)
            if not labeled.strip():
                labeled = f"**Agent:** {l_text.strip()}\n\n**Customer:** {r_text.strip()}".strip()
            lang = l_lang or r_lang
            dur = max(l_dur or 0, r_dur or 0) or None
            return labeled, prov, model, lang, dur

    # Mono fallback
    text, _segs, lang, dur, prov, model = _call_provider(provider, mp3_path)
    return text, prov, model, lang, dur


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@app.command()
def main(
    queue_id: int = typer.Option(
        ...,
        "--queue-id",
        help="nps.callback_queue.queue_id to transcribe.",
    ),
    lang_hint: Optional[str] = typer.Option(
        None,
        "--lang-hint",
        help="Language hint for Whisper: en | hi | kn",
    ),
    provider: str = typer.Option(
        "groq",
        "--provider",
        help="STT provider to try first: groq | openai",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate args only; no DB or STT API calls.",
    ),
) -> None:
    """Transcribe audio for a callback queue row. See LLD §6."""
    log = setup_worker_logging("stt-worker")

    # Validate lang_hint early — config-error if unrecognised.
    if lang_hint is not None and lang_hint not in _SUPPORTED_LANG_HINTS:
        summary = TranscriptResult(
            transcript_id=0,
            queue_id=queue_id,
            raw_text_length=0,
            language="unknown",
            confidence=0.0,
            stt_provider="groq",
            stt_model=_GROQ_MODEL,
            duration_s=0,
            cached=False,
        )
        log.error(
            "config_error",
            extra={"reason": f"invalid lang_hint '{lang_hint}'; must be en|hi|kn"},
        )
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.CONFIG)

    # Validate provider
    if provider not in ("groq", "openai"):
        summary = TranscriptResult(
            transcript_id=0,
            queue_id=queue_id,
            raw_text_length=0,
            language="unknown",
            confidence=0.0,
            stt_provider="groq",
            stt_model=_GROQ_MODEL,
            duration_s=0,
            cached=False,
        )
        log.error("config_error", extra={"reason": f"invalid provider '{provider}'; must be groq|openai"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "stt_worker_start",
        extra={"queue_id": queue_id, "lang_hint": lang_hint, "provider": provider, "dry_run": dry_run},
    )

    if dry_run:
        summary = TranscriptResult(
            transcript_id=0,
            queue_id=queue_id,
            raw_text_length=0,
            language=lang_hint or "en",
            confidence=0.0,
            stt_provider=provider,  # type: ignore[arg-type]
            stt_model=_GROQ_MODEL if provider == "groq" else _OPENAI_MODEL,
            duration_s=0,
            cached=False,
        )
        log.info("stt_worker_dry_run_ok")
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.OK)

    # -------------------------------------------------------------------------
    # Phase 1: Groq → OpenAI transcription with hash-cache + PII scrub.
    # Requires live DB (psycopg) and API keys. Exits 3 if DB not reachable.
    # -------------------------------------------------------------------------
    try:
        import psycopg  # noqa: F401 — availability-probe import
    except ImportError:
        summary = TranscriptResult(
            transcript_id=0,
            queue_id=queue_id,
            raw_text_length=0,
            language=lang_hint or "en",
            confidence=0.0,
            stt_provider=provider,  # type: ignore[arg-type]
            stt_model=_GROQ_MODEL,
            duration_s=0,
            cached=False,
        )
        log.error("config_error", extra={"reason": "psycopg not available"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Substrate move 2026-05-16: route through src.lib.sync_db so worker
    # connection resolution stays canonical with the rest of the fleet.
    try:
        from src.lib.sync_db import get_sync_conn

        conn = get_sync_conn("voc_stt_worker")
    except Exception as e:
        summary = TranscriptResult(
            transcript_id=0,
            queue_id=queue_id,
            raw_text_length=0,
            language=lang_hint or "en",
            confidence=0.0,
            stt_provider=provider,  # type: ignore[arg-type]
            stt_model=_GROQ_MODEL,
            duration_s=0,
            cached=False,
        )
        log.error("config_error", extra={"reason": f"DB connection failed: {e}"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    with conn:
        with conn.cursor() as cur:
            # 1. Load queue row; verify status = 'recording_received'
            cur.execute(
                "SELECT queue_id, status FROM nps.callback_queue WHERE queue_id = %s",
                (queue_id,),
            )
            row = cur.fetchone()
            if not row:
                summary = TranscriptResult(
                    transcript_id=0,
                    queue_id=queue_id,
                    raw_text_length=0,
                    language=lang_hint or "en",
                    confidence=0.0,
                    stt_provider=provider,
                    stt_model=_GROQ_MODEL,
                    duration_s=0,
                    cached=False,  # type: ignore[arg-type]
                )
                log.error("data_error", extra={"reason": f"queue_id {queue_id} not found"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            # 2. Load TelephonyProvider.call_recording for this queue row
            cur.execute(
                "SELECT recording_id, file_path, file_hash, duration_s, recording_url_source "
                "FROM TelephonyProvider.call_recording WHERE queue_id = %s ORDER BY fetched_at DESC LIMIT 1",
                (queue_id,),
            )
            rec = cur.fetchone()
            if not rec:
                summary = TranscriptResult(
                    transcript_id=0,
                    queue_id=queue_id,
                    raw_text_length=0,
                    language=lang_hint or "en",
                    confidence=0.0,
                    stt_provider=provider,
                    stt_model=_GROQ_MODEL,
                    duration_s=0,
                    cached=False,  # type: ignore[arg-type]
                )
                log.error("data_error", extra={"reason": f"no recording for queue_id {queue_id}"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            recording_id, file_path, file_hash, rec_duration_s, rec_url = rec
            mp3_path = Path(file_path)

            if not mp3_path.exists():
                summary = TranscriptResult(
                    transcript_id=0,
                    queue_id=queue_id,
                    raw_text_length=0,
                    language=lang_hint or "en",
                    confidence=0.0,
                    stt_provider=provider,
                    stt_model=_GROQ_MODEL,
                    duration_s=0,
                    cached=False,  # type: ignore[arg-type]
                )
                # A host-locked (403) recording can NEVER be fetched, so a missing
                # local file is EXPECTED — skip cleanly (exit OK) rather than
                # failing as a data error. Failing here cascaded the
                # pipeline-sweeper to a permanently-red unit (2026-06-19).
                if _is_host_locked_recording(rec_url):
                    log.warning(
                        "skipped_host_locked_recording",
                        extra={
                            "queue_id": queue_id,
                            "recording_id": recording_id,
                            "host": rec_url,
                            "reason": "recording on 403-locked host; un-fetchable, skipping",
                        },
                    )
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.OK)
                log.error("data_error", extra={"reason": f"audio file not found: {file_path}"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            # 3. Cache lookup — same file_hash = skip STT
            cur.execute(
                "SELECT transcript_id, raw_text, language, stt_provider, stt_model, duration_s "
                "FROM TelephonyProvider.transcript WHERE file_hash = %s LIMIT 1",
                (file_hash,),
            )
            cached_row = cur.fetchone()
            if cached_row:
                transcript_id, raw_text, lang, stt_prov, stt_model, t_dur = cached_row
                log.info("stt_cache_hit", extra={"file_hash": file_hash[:12], "transcript_id": transcript_id})
                summary = TranscriptResult(
                    transcript_id=transcript_id,
                    queue_id=queue_id,
                    raw_text_length=len(raw_text or ""),
                    language=lang or lang_hint or "en",
                    confidence=0.0,
                    stt_provider=stt_prov,  # type: ignore[arg-type]
                    stt_model=stt_model,
                    duration_s=t_dur or 0,
                    cached=True,
                    # Cache-hit observability
                    cache_hit=True,
                    provider_used="cache",
                    transcription_seconds=0.0,
                )
                log.info("stt_worker_ok_cached")
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.OK)

            # 4. Transcribe (timed for observability)
            _stt_t0 = time.monotonic()
            try:
                raw_text, actual_provider, actual_model, lang, dur = transcribe_file(mp3_path, lang_hint, provider)
            except Exception as e:
                summary = TranscriptResult(
                    transcript_id=0,
                    queue_id=queue_id,
                    raw_text_length=0,
                    language=lang_hint or "en",
                    confidence=0.0,
                    stt_provider=provider,
                    stt_model=_GROQ_MODEL,
                    duration_s=0,
                    cached=False,  # type: ignore[arg-type]
                    cache_hit=False,
                    provider_used=provider,  # type: ignore[arg-type]
                    transcription_seconds=round(time.monotonic() - _stt_t0, 3),
                )
                log.error("stt_upstream_error", extra={"reason": str(e)})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)
            _stt_elapsed = round(time.monotonic() - _stt_t0, 3)

            # 5. PII scrub
            from src.lib.pii_scrubber import scrub

            raw_text_redacted = scrub(raw_text)

            # 6. INSERT TelephonyProvider.transcript
            purge_at_expr = "NOW() + INTERVAL '90 days'"
            cur.execute(
                f"""
                INSERT INTO TelephonyProvider.transcript
                    (recording_id, queue_id, file_hash, raw_text, raw_text_redacted,
                     language, stt_provider, stt_model, duration_s, purge_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, {purge_at_expr})
                ON CONFLICT (file_hash) DO NOTHING
                RETURNING transcript_id
                """,
                (
                    recording_id,
                    queue_id,
                    file_hash,
                    raw_text,
                    raw_text_redacted,
                    lang or lang_hint or "en",
                    actual_provider,
                    actual_model,
                    int(dur) if dur else rec_duration_s or 0,
                ),
            )
            result = cur.fetchone()
            transcript_id = result[0] if result else 0

            # Advance queue status → 'transcribed'
            cur.execute(
                "UPDATE nps.callback_queue SET status = 'transcribed', updated_at = NOW() " "WHERE queue_id = %s",
                (queue_id,),
            )

    summary = TranscriptResult(
        transcript_id=transcript_id,
        queue_id=queue_id,
        raw_text_length=len(raw_text),
        language=lang or lang_hint or "en",
        confidence=0.0,
        stt_provider=actual_provider,  # type: ignore[arg-type]
        stt_model=actual_model,
        duration_s=int(dur) if dur else rec_duration_s or 0,
        cached=False,
        # Cache-hit observability (Wave-3 §Thing 2)
        cache_hit=False,
        provider_used=actual_provider,  # type: ignore[arg-type]
        transcription_seconds=_stt_elapsed,
    )
    log.info(
        "stt_worker_ok",
        extra={
            "transcript_id": transcript_id,
            "provider": actual_provider,
            "transcription_seconds": _stt_elapsed,
        },
    )
    emit_summary(summary)  # MUST be the very last stdout line
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
