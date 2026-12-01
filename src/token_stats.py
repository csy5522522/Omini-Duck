"""Read-only local token usage, context auditing, and cost estimation for Antigravity and Codex."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from heapq import nlargest
import json
import math
from pathlib import Path
import sqlite3
from typing import Any


PERIOD_OPTIONS = (
    ("today", "今日"),
    ("7d", "近 7 天"),
    ("30d", "近 30 天"),
    ("month", "本月"),
    ("all", "全部"),
)

# Reference API prices in USD per 1M tokens (input / cached_read / output).
# Used for local cost estimation only; does not represent actual subscription billing.
DEFAULT_MODEL_PRICING: dict[str, dict[str, float]] = {
    "gemini-4-neon": {"input": 2.50, "cached": 0.25, "output": 15.00},
    "gemini-4-hydrogen": {"input": 1.25, "cached": 0.125, "output": 10.00},
    "gemini-3.8-flash": {"input": 0.30, "cached": 0.03, "output": 2.50},
    "gemini-3.5-pro": {"input": 1.25, "cached": 0.125, "output": 10.00},
    "gemini-2.5-pro": {"input": 1.25, "cached": 0.125, "output": 10.00},
    "gemini-2.5-flash": {"input": 0.30, "cached": 0.03, "output": 2.50},
    "claude-sonnet": {"input": 3.00, "cached": 0.30, "output": 15.00},
    "claude-opus": {"input": 15.00, "cached": 1.50, "output": 75.00},
    "claude-haiku": {"input": 0.80, "cached": 0.08, "output": 4.00},
    "gpt-6": {"input": 2.50, "cached": 0.25, "output": 15.00},
    "gpt-5": {"input": 1.25, "cached": 0.125, "output": 10.00},
    "gpt-4.1": {"input": 2.00, "cached": 0.50, "output": 8.00},
    "gpt-4o": {"input": 2.50, "cached": 1.25, "output": 10.00},
    "o3": {"input": 2.00, "cached": 0.50, "output": 8.00},
    "o4-mini": {"input": 1.10, "cached": 0.275, "output": 4.40},
    "codex": {"input": 1.50, "cached": 0.375, "output": 6.00},
    "deepseek": {"input": 0.27, "cached": 0.07, "output": 1.10},
}

DEFAULT_CONTEXT_WINDOWS: dict[str, int] = {
    "gemini-4-neon": 1_000_000,
    "gemini-4-hydrogen": 1_000_000,
    "gemini-3.8-flash": 1_000_000,
    "gemini-2.5-pro": 1_000_000,
    "gemini-2.5-flash": 1_000_000,
    "claude-opus": 200_000,
    "claude-sonnet": 200_000,
    "claude-haiku": 200_000,
    "gpt-6": 400_000,
    "gpt-5": 400_000,
    "gpt-4.1": 1_000_000,
    "o3": 200_000,
    "o4-mini": 200_000,
}

def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(float(value))
        return parsed if parsed >= 0 else default
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    except (TypeError, ValueError, OverflowError):
        return default


def parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Handle Go nanosecond timestamps like "2026-10-19 04:53:14.4908078+00:00"
    if "." in text:
        head, _, tail = text.partition(".")
        tz_pos = max(tail.find("+"), tail.find("-"))
        if tz_pos >= 0:
            frac, tz = tail[:tz_pos], tail[tz_pos:]
        else:
            frac, tz = tail, ""
        if len(frac) > 6 and frac.isdigit():
            text = f"{head}.{frac[:6]}{tz}"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def format_tokens(count: int | float) -> str:
    value = int(round(max(0.0, float(count))))
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 10_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:,}"


def format_currency(usd: float, currency: str = "USD", usd_to_cny: float = 7.2) -> str:
    amount = max(0.0, float(usd))
    if currency.upper() == "CNY":
        return f"¥{amount * max(0.1, float(usd_to_cny)):.2f}"
    return f"${amount:.2f}"


def normalize_model_key(model: str) -> str:
    raw = str(model or "").strip().lower()
    if not raw or raw.startswith("model_placeholder_"):
        return "unknown"
    raw = raw.replace(":", "-")
    return raw


def lookup_model_pricing(model: str, custom_pricing: dict[str, dict[str, float]] | None = None) -> dict[str, float] | None:
    key = normalize_model_key(model)
    if key == "unknown":
        return None
    for catalog in (custom_pricing or {}, DEFAULT_MODEL_PRICING):
        if key in catalog and isinstance(catalog[key], dict):
            return catalog[key]
        # Prefix / substring match ordered by longest pattern first
        for pattern in sorted(catalog, key=len, reverse=True):
            if pattern and pattern.lower() in key and isinstance(catalog[pattern], dict):
                return catalog[pattern]
    return None


def estimate_cost_usd(
    model: str,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    custom_pricing: dict[str, dict[str, float]] | None = None,
) -> tuple[float, bool]:
    rates = lookup_model_pricing(model, custom_pricing)
    if not rates:
        return 0.0, False
    in_rate = _safe_float(rates.get("input"), 0.0)
    cache_rate = _safe_float(rates.get("cached"), in_rate * 0.1)
    out_rate = _safe_float(rates.get("output"), 0.0)
    cost = (
        max(0, input_tokens) * in_rate
        + max(0, cached_tokens) * cache_rate
        + max(0, output_tokens) * out_rate
    ) / 1_000_000.0
    return cost, True


def default_context_window(model: str, custom_limits: dict[str, int] | None = None) -> int:
    key = normalize_model_key(model)
    if custom_limits:
        if model in custom_limits and _safe_int(custom_limits[model]) > 0:
            return _safe_int(custom_limits[model])
        if key in custom_limits and _safe_int(custom_limits[key]) > 0:
            return _safe_int(custom_limits[key])
    for pattern in sorted(DEFAULT_CONTEXT_WINDOWS, key=len, reverse=True):
        if pattern in key:
            return DEFAULT_CONTEXT_WINDOWS[pattern]
    return 256_000


def _period_start(period: str, now: datetime) -> datetime | None:
    local_now = now.astimezone()
    start_of_today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return start_of_today
    if period == "7d":
        return start_of_today - timedelta(days=6)
    if period == "30d":
        return start_of_today - timedelta(days=29)
    if period == "month":
        return start_of_today.replace(day=1)
    return None


def _date_in_period(date_str: str, period: str, now: datetime) -> bool:
    start = _period_start(period, now)
    if start is None:
        return True
    if not date_str or len(date_str) < 10:
        return False
    return start.strftime("%Y-%m-%d") <= date_str[:10] <= now.strftime("%Y-%m-%d")


def _estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, int(ascii_chars / 4.0 + non_ascii * 0.65))


def _default_antigravity_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity"


def _antigravity_source(value: Any) -> str:
    source = str(value or "").strip().lower()
    return source if source in ("desktop", "cli") else "unknown"


def _read_antigravity_summaries(ag_dir: Path) -> dict[str, dict[str, Any]]:
    db_path = ag_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    result: dict[str, dict[str, Any]] = {}
    try:
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            cur = con.execute(
                "SELECT conversation_id, title, step_count, last_modified_time, "
                "workspace_uris, status, source FROM conversation_summaries"
            )
            for row in cur.fetchall():
                conv_id = str(row[0] or "")
                if not conv_id:
                    continue
                result[conv_id] = {
                    "conversation_id": conv_id,
                    "title": str(row[1] or "") or conv_id[:12],
                    "step_count": _safe_int(row[2]),
                    "last_modified_time": str(row[3] or ""),
                    "workspace": str(row[4] or ""),
                    "status": str(row[5] or ""),
                    "source": _antigravity_source(row[6]),
                }
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}
    return result


def _parse_antigravity_transcript(
    transcript_path: Path,
    *,
    conv_id: str,
    summary: dict[str, Any] | None = None,
    session_source: str,
    ledger_calls: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    user_steps = 0
    model_steps = 0
    tool_calls_count = 0
    thinking_chars = 0
    user_chars = 0
    reply_chars = 0
    tool_chars = 0
    checkpoints = 0
    total_input = 0
    total_cache = 0
    total_output = 0
    latest_context = 0
    latest_model = ""
    latest_time: datetime | None = None
    first_time: datetime | None = None
    prev_ts: datetime | None = None
    speed_samples: list[dict[str, Any]] = []
    models_seen: dict[str, int] = {}

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_index = _safe_int(obj.get("step_index"), len(steps))
                source = str(obj.get("source") or "")
                kind = str(obj.get("type") or "")
                ts = parse_iso_timestamp(obj.get("created_at"))
                if ts is not None:
                    if first_time is None or ts < first_time:
                        first_time = ts
                    if latest_time is None or ts > latest_time:
                        latest_time = ts

                if kind == "USER_INPUT" or source == "USER_EXPLICIT":
                    user_steps += 1
                    user_chars += len(str(obj.get("content") or ""))
                elif kind == "CHECKPOINT":
                    checkpoints += 1

                inp = _safe_int(obj.get("input_tokens"))
                cache = _safe_int(obj.get("cache_read_tokens"))
                out = _safe_int(obj.get("output_tokens"))
                model = str(obj.get("model") or "").strip()
                thinking = str(obj.get("thinking") or "")
                response_text = str(obj.get("response") or obj.get("content") or "")
                tcalls = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else []

                if thinking:
                    thinking_chars += len(thinking)
                if tcalls:
                    tool_calls_count += len(tcalls)
                    tool_chars += len(json.dumps(tcalls, ensure_ascii=False))
                if source == "MODEL" and response_text:
                    reply_chars += len(response_text)

                if inp or cache or out or (source == "MODEL" and model):
                    model_steps += 1
                    total_input += inp
                    total_cache += cache
                    total_output += out
                    ctx = inp + cache + out
                    if ctx > 0:
                        latest_context = ctx
                    if model:
                        latest_model = model
                        models_seen[model] = models_seen.get(model, 0) + 1

                    # Prefer exact archived speed from ledger if available, else estimate from step delta
                    call_key = f"{conv_id}#{step_index}"
                    ledger_call = ledger_calls.get(call_key, {})
                    call_source = _antigravity_source(ledger_call.get("source"))
                    archived = ledger_call.get("speedArchive")
                    tps = 0.0
                    ttft = 0.0
                    duration = 0.0
                    if isinstance(archived, dict):
                        tps = _safe_float(archived.get("streamingTps") or archived.get("tps"))
                        ttft = _safe_float(archived.get("ttftSec"))
                        duration = _safe_float(archived.get("durationSec"))
                    elif ts is not None and prev_ts is not None and out > 0:
                        delta = (ts - prev_ts).total_seconds()
                        if 1.0 <= delta <= 600:
                            est_tps = out / delta
                            if est_tps <= 500.0:
                                duration = delta
                                tps = est_tps
                    sample = None
                    if tps > 0 and out > 0:
                        sample = {
                            "step_index": step_index,
                            "model": model or latest_model or "unknown",
                            "output_tokens": out,
                            "duration_sec": round(duration, 2),
                            "ttft_sec": round(ttft, 2),
                            "tps": round(tps, 1),
                        }
                        speed_samples.append(sample)

                    steps.append({
                        "call_id": call_key,
                        "step_index": step_index,
                        "conversation_id": conv_id,
                        "model": model or latest_model or "unknown",
                        "input_tokens": inp,
                        "cache_read_tokens": cache,
                        "output_tokens": out,
                        "total_tokens": inp + cache + out,
                        "timestamp": ts,
                        "date": ts.strftime("%Y-%m-%d") if ts else "",
                        "source": call_source if call_source != "unknown" else session_source,
                        "speed_tps": round(tps, 1) if out > 0 else 0.0,
                        "speed": sample,
                    })

                if ts is not None:
                    prev_ts = ts
    except OSError:
        pass

    if latest_time is None:
        try:
            latest_time = datetime.fromtimestamp(transcript_path.stat().st_mtime).astimezone()
        except OSError:
            latest_time = datetime.now().astimezone()

    title = (summary or {}).get("title") or conv_id[:12]
    workspace = (summary or {}).get("workspace") or ""
    weighted_dur = sum(s["duration_sec"] for s in speed_samples if s["duration_sec"] > 0)
    weighted_out = sum(s["output_tokens"] for s in speed_samples if s["duration_sec"] > 0)
    if weighted_dur > 0 and weighted_out > 0:
        avg_tps = round(weighted_out / weighted_dur, 1)
    elif speed_samples:
        avg_tps = round(sum(s["tps"] for s in speed_samples) / len(speed_samples), 1)
    else:
        avg_tps = 0.0
    last_speed = speed_samples[-1] if speed_samples else None

    return {
        "conversation_id": conv_id,
        "title": title,
        "workspace": workspace,
        "source": session_source,
        "status": (summary or {}).get("status", ""),
        "model": latest_model or "unknown",
        "models_seen": models_seen,
        "user_steps": user_steps,
        "model_steps": model_steps,
        "tool_calls_count": tool_calls_count,
        "checkpoints": checkpoints,
        "total_input": total_input,
        "total_cache": total_cache,
        "total_output": total_output,
        "total_tokens": total_input + total_cache + total_output,
        "latest_context_tokens": latest_context,
        "composition": {
            "user_est_tokens": _estimate_text_tokens("x" * user_chars) if user_chars else 0,
            "reply_est_tokens": _estimate_text_tokens("x" * reply_chars) if reply_chars else 0,
            "thinking_est_tokens": _estimate_text_tokens("x" * thinking_chars) if thinking_chars else 0,
            "tool_est_tokens": _estimate_text_tokens("x" * tool_chars) if tool_chars else 0,
        },
        "avg_tps": avg_tps,
        "last_speed": last_speed,
        "speed_samples": speed_samples[-20:],
        "last_active": latest_time,
        "last_active_text": latest_time.strftime("%Y-%m-%d %H:%M:%S"),
        "steps": steps,
        "transcript_path": str(transcript_path),
    }


def _load_json_quiet(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _antigravity_call_records(ledger):
    entries = ledger.get("calls")
    if not isinstance(entries, dict):
        return {}
    return {str(entry.get("callId") or key): entry for key, entry in entries.items() if isinstance(entry, dict)}


def _antigravity_call_session(call_id, call):
    return str(call.get("cascadeId") or call_id.rpartition("#")[0])


def _antigravity_ledger_sources(ledger_calls):
    sources: dict[str, set[str]] = {}
    for call_id, entry in ledger_calls.items():
        conv_id = _antigravity_call_session(call_id, entry)
        src = _antigravity_source(entry.get("source"))
        if conv_id and src != "unknown":
            sources.setdefault(conv_id, set()).add(src)
    return sources


def _antigravity_session_source(source, known_sources):
    source = _antigravity_source(source)
    if source == "unknown" and len(known_sources) == 1:
        return next(iter(known_sources))
    return "unknown" if known_sources - {source} else source


@lru_cache(maxsize=4)
def _cached_antigravity_ledger_sources(path: Path, _modified_ns: int, _size: int):
    return _antigravity_ledger_sources(_antigravity_call_records(_load_json_quiet(path)))


_CONTEXT_TAIL_BYTES = 1024 * 1024


def _read_last_antigravity_context(transcript: Path) -> tuple[int, str, datetime | None] | None:
    with transcript.open("rb") as stream:
        start = max(0, stream.seek(0, 2) - _CONTEXT_TAIL_BYTES)
        stream.seek(start)
        data = stream.read(_CONTEXT_TAIL_BYTES)
    lines = data.splitlines()
    if start:
        lines = lines[1:]
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        context = sum(max(0, _safe_int(entry.get(key))) for key in ("input_tokens", "cache_read_tokens", "output_tokens"))
        if context:
            model = str(entry.get("model") or "unknown")
            return context, model, parse_iso_timestamp(entry.get("created_at"))
    return None


def read_latest_antigravity_context(*, ag_dir=None, custom_context_limits=None) -> dict[str, Any] | None:
    """Read the latest bounded desktop transcript tail without loading its full history."""
    root = Path(ag_dir) if ag_dir is not None else _default_antigravity_dir()
    summaries = _read_antigravity_summaries(root)
    ledger_path = root / "pricing_ledger_v1.json"
    try:
        ledger_info = ledger_path.stat()
        ledger_sources = _cached_antigravity_ledger_sources(ledger_path, ledger_info.st_mtime_ns, ledger_info.st_size)
    except OSError:
        ledger_sources = {}

    candidates = []
    for conv_id in summaries.keys() | ledger_sources.keys():
        if not conv_id or Path(conv_id).name != conv_id or conv_id in (".", ".."):
            continue
        classified = _antigravity_session_source(summaries.get(conv_id, {}).get("source"), ledger_sources.get(conv_id, set()))
        if classified != "desktop":
            continue
        transcript = root / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            modified = transcript.stat().st_mtime
        except OSError:
            continue
        candidates.append((modified, transcript))

    for modified, transcript in nlargest(8, candidates, key=lambda item: item[0]):
        try:
            snapshot = _read_last_antigravity_context(transcript)
        except OSError:
            continue
        if snapshot is not None:
            context, model, timestamp = snapshot
            limit = default_context_window(model, custom_context_limits)
            last_active = timestamp or datetime.fromtimestamp(modified).astimezone()
            return {
                "context_tokens": context, "context_limit": limit,
                "context_percent": round(min(999.0, context / limit * 100.0), 1),
                "model": model, "last_active": last_active.strftime("%Y-%m-%d %H:%M:%S"),
            }
    return None


def _antigravity_session_row(calls, parsed, summary, source_filter, period, custom_context_limits):
    latest = max(calls, key=lambda c: (c["date"], c["timestamp"].timestamp() if c["timestamp"] else 0))
    conversation_id = latest["conversation_id"]
    measured_sources = {call["source"] for call in calls}
    source = next(iter(measured_sources)) if len(measured_sources) == 1 else "unknown"
    if source_filter == "all" and parsed:
        source = parsed["source"]
    full_transcript = bool(parsed) and period == "all" and (source_filter == "all" or parsed["source"] == source_filter)
    model = latest["model"]
    context = latest["total_tokens"] if latest.get("is_transcript") else 0
    limit = default_context_window(model, custom_context_limits) if context > 0 else 0
    speeds = [call["speed_tps"] for call in calls if call["speed_tps"] > 0]
    last_active = latest["timestamp"].strftime("%Y-%m-%d %H:%M:%S") if latest["timestamp"] else latest["date"]
    return {
        "id": conversation_id,
        "title": parsed.get("title") or summary.get("title") or conversation_id[:12],
        "model": model,
        "workspace": parsed.get("workspace") or summary.get("workspace") or "",
        "source": source,
        "last_active": last_active,
        "total_tokens": sum(call["total_tokens"] for call in calls),
        "input_tokens": sum(call["input_tokens"] for call in calls),
        "cache_tokens": sum(call["cache_read_tokens"] for call in calls),
        "output_tokens": sum(call["output_tokens"] for call in calls),
        "context_tokens": context,
        "context_limit": limit,
        "context_percent": round(min(999.0, context / limit * 100.0), 1) if limit else 0.0,
        "user_steps": parsed.get("user_steps") if full_transcript else None,
        "model_steps": len(calls),
        "tool_calls_count": parsed.get("tool_calls_count") if full_transcript else None,
        "checkpoints": parsed.get("checkpoints") if full_transcript else None,
        "avg_tps": parsed["avg_tps"] if full_transcript else round(sum(speeds) / len(speeds), 1) if speeds else 0.0,
        "last_speed": parsed["last_speed"] if full_transcript else latest.get("speed"),
        "composition": parsed.get("composition", {}) if full_transcript else {},
        "transcript_path": parsed.get("transcript_path", ""),
    }


def scan_antigravity_usage(
    *,
    ag_dir: Path | None = None,
    period: str = "all",
    source_filter: str = "all",
    custom_pricing: dict[str, dict[str, float]] | None = None,
    custom_context_limits: dict[str, int] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Scan local Antigravity transcripts + legacy archive without double-counting."""
    root = Path(ag_dir) if ag_dir is not None else _default_antigravity_dir()
    current_now = (now or datetime.now().astimezone()).astimezone()
    summaries = _read_antigravity_summaries(root)
    ledger = _load_json_quiet(root / "pricing_ledger_v1.json")
    archive = _load_json_quiet(root / "token_usage_archive_v2.json")

    ledger_calls = _antigravity_call_records(ledger)
    ledger_sources = _antigravity_ledger_sources(ledger_calls)

    sessions: dict[str, dict[str, Any]] = {}
    seen_call_ids: set[str] = set()
    all_calls: list[dict[str, Any]] = []

    brain_dir = root / "brain"
    if brain_dir.is_dir():
        for transcript in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
            conv_id = transcript.parent.parent.parent.name
            summary = summaries.get(conv_id, {})
            src = _antigravity_session_source(summary.get("source"), ledger_sources.get(conv_id, set()))
            parsed = _parse_antigravity_transcript(
                transcript,
                conv_id=conv_id,
                summary=summary,
                session_source=src,
                ledger_calls=ledger_calls,
            )
            sessions[conv_id] = parsed
            for step in parsed["steps"]:
                seen_call_ids.add(step["call_id"])
                step["is_transcript"] = True
                all_calls.append(step)

    # Backfill older calls recorded in pricing_ledger_v1.json that are no longer in brain/
    for call_key, entry in ledger_calls.items():
        if not call_key or call_key in seen_call_ids:
            continue
        inp = _safe_int(entry.get("inputTokens"))
        cache = _safe_int(entry.get("cacheReadTokens", entry.get("cacheTokens")))
        out = _safe_int(entry.get("outputTokens"))
        total = _safe_int(entry.get("totalTokens"), inp + cache + out)
        if total <= 0:
            continue
        ts = parse_iso_timestamp(entry.get("created_at"))
        date_str = ts.strftime("%Y-%m-%d") if ts else str(entry.get("date") or "")
        speed = entry.get("speedArchive")
        speed_tps = _safe_float(speed.get("streamingTps") or speed.get("tps")) if isinstance(speed, dict) else 0.0
        model = str(entry.get("model") or entry.get("modelKey") or entry.get("requestedModel") or "unknown")
        all_calls.append({
            "call_id": call_key,
            "conversation_id": _antigravity_call_session(call_key, entry),
            "model": model,
            "input_tokens": inp,
            "cache_read_tokens": cache,
            "output_tokens": out,
            "total_tokens": total,
            "timestamp": ts,
            "date": date_str[:10],
            "source": _antigravity_source(entry.get("source")),
            "archived_cost_usd": _safe_float(entry.get("costUSD"), -1.0),
            "is_priced_archived": bool(entry.get("isPriced")),
            "speed_tps": speed_tps,
        })

    # Aggregate daily, model, source, and totals
    daily_all: dict[str, dict[str, Any]] = {}
    observed_source_days: set[tuple[str, str]] = set()
    daily_period: dict[str, dict[str, Any]] = {}
    models_map: dict[str, dict[str, Any]] = {}
    sources_map = {
        src: {"total": 0, "input": 0, "cache": 0, "output": 0, "calls": 0}
        for src in ("desktop", "cli", "unknown")
    }
    model_speeds: dict[str, list[float]] = {}
    period_sessions: dict[str, list[dict[str, Any]]] = {}
    total_input = total_cache = total_output = total_tokens = total_calls = 0
    total_cost_usd = 0.0
    priced_calls = 0

    for call in all_calls:
        src = call["source"]
        if source_filter in ("desktop", "cli") and src != source_filter:
            continue
        date_str = str(call.get("date") or "")
        inp = _safe_int(call.get("input_tokens"))
        cache = _safe_int(call.get("cache_read_tokens"))
        out = _safe_int(call.get("output_tokens"))
        tot = _safe_int(call.get("total_tokens"), inp + cache + out)
        if date_str:
            observed_source_days.add((src, date_str))
            bucket = daily_all.setdefault(date_str, {"date": date_str, "input": 0, "cache": 0, "output": 0, "total": 0, "calls": 0, "cost_usd": 0.0})
            bucket["input"] += inp
            bucket["cache"] += cache
            bucket["output"] += out
            bucket["total"] += tot
            bucket["calls"] += 1

        if not _date_in_period(date_str, period, current_now):
            continue

        model = str(call.get("model") or "unknown")
        cost, priced = estimate_cost_usd(
            model,
            input_tokens=inp,
            cached_tokens=cache,
            output_tokens=out,
            custom_pricing=custom_pricing,
        )
        if not priced and call.get("is_priced_archived") and _safe_float(call.get("archived_cost_usd"), -1.0) >= 0:
            cost = _safe_float(call.get("archived_cost_usd"))
            priced = True

        total_input += inp
        total_cache += cache
        total_output += out
        total_tokens += tot
        total_calls += 1
        total_cost_usd += cost
        if priced:
            priced_calls += 1
        if call["conversation_id"]:
            period_sessions.setdefault(call["conversation_id"], []).append(call)

        sources_map[src]["input"] += inp
        sources_map[src]["cache"] += cache
        sources_map[src]["output"] += out
        sources_map[src]["total"] += tot
        sources_map[src]["calls"] += 1

        if date_str:
            pb = daily_period.setdefault(date_str, {"date": date_str, "input": 0, "cache": 0, "output": 0, "total": 0, "calls": 0, "cost_usd": 0.0})
            pb["input"] += inp
            pb["cache"] += cache
            pb["output"] += out
            pb["total"] += tot
            pb["calls"] += 1
            pb["cost_usd"] += cost
            daily_all[date_str]["cost_usd"] += cost

        mb = models_map.setdefault(model, {
            "model": model, "calls": 0, "input": 0, "cache": 0, "output": 0,
            "reasoning": 0, "total": 0, "cost_usd": 0.0, "avg_tps": 0.0,
        })
        mb["calls"] += 1
        mb["input"] += inp
        mb["cache"] += cache
        mb["output"] += out
        mb["total"] += tot
        mb["cost_usd"] += cost

        if call["speed_tps"] > 0:
            model_speeds.setdefault(model, []).append(call["speed_tps"])

    for model, row in models_map.items():
        samples = model_speeds.get(model, [])
        row["avg_tps"] = round(sum(samples) / len(samples), 1) if samples else 0.0
        prompt_sum = row["input"] + row["cache"]
        row["cache_hit_rate"] = round(row["cache"] / prompt_sum * 100.0, 1) if prompt_sum > 0 else 0.0
        row["cost_usd"] = round(row["cost_usd"], 4)

    # A day-level archive can fill a missing source/day, but cannot safely overlap a measured one.
    if isinstance(archive.get("dailyMapBySource"), dict):
        for src in ("desktop", "cli", "unknown"):
            if source_filter in ("desktop", "cli") and src != source_filter:
                continue
            src_map = archive["dailyMapBySource"].get(src)
            if not isinstance(src_map, dict):
                continue
            for date_str, item in src_map.items():
                if not isinstance(item, dict) or (src, date_str) in observed_source_days:
                    continue
                tot = _safe_int(item.get("total"))
                if tot > 0:
                    bucket = daily_all.setdefault(date_str, {"date": date_str, "input": 0, "cache": 0, "output": 0,
                                                              "total": 0, "calls": 0, "cost_usd": 0.0})
                    for key in ("input", "cache", "output", "total"):
                        bucket[key] += _safe_int(item.get(key))
                    bucket["calls"] += _safe_int(item.get("steps"))

    prompt_total = total_input + total_cache
    cache_hit_rate = round(total_cache / prompt_total * 100.0, 1) if prompt_total > 0 else 0.0

    plan_status = archive.get("planStatus") if isinstance(archive.get("planStatus"), dict) else {}
    session_rows = [
        _antigravity_session_row(calls, sessions.get(conv_id, {}), summaries.get(conv_id, {}), source_filter,
                                 period, custom_context_limits)
        for conv_id, calls in period_sessions.items()
    ]
    session_rows.sort(key=lambda row: row["last_active"], reverse=True)
    return {
        "kind": "antigravity",
        "period": period,
        "source_filter": source_filter,
        "generated_at": current_now.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": {
            "total_tokens": total_tokens,
            "input_tokens": total_input,
            "cache_tokens": total_cache,
            "output_tokens": total_output,
            "reasoning_tokens": 0,
            "cache_hit_rate": cache_hit_rate,
            "calls": total_calls,
            "sessions": len(period_sessions),
            "cost_usd": round(total_cost_usd, 4),
            "priced_calls": priced_calls,
            "active_days": len(daily_period),
        },
        "sources": sources_map,
        "models": sorted(models_map.values(), key=lambda r: r["total"], reverse=True),
        "daily": sorted(daily_period.values(), key=lambda r: r["date"], reverse=True),
        "heatmap": daily_all,
        "sessions": session_rows[:100],
        "plan_status": {
            "status": str(plan_status.get("status") or ""),
            "tier": str(plan_status.get("tierKey") or plan_status.get("planName") or ""),
        },
        "data_root": str(root),
    }


def discover_codex_homes(extra_root: Path | None = None) -> list[tuple[str, Path]]:
    """Locate native ~/.codex plus Omini Duck isolated CODEX_HOME directories."""
    homes: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def add(label: str, candidate: Path) -> None:
        try:
            resolved = candidate.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_dir():
            return
        if (resolved / "sessions").is_dir() or (resolved / "archived_sessions").is_dir():
            seen.add(resolved)
            homes.append((label, resolved))

    add("native", Path.home() / ".codex")
    if extra_root is not None:
        base = Path(extra_root)
        add("isolated", base / "codex-pool")
        for sub in ("codex-official", "codex-api"):
            folder = base / sub
            if not folder.is_dir():
                continue
            for child in folder.rglob("sessions"):
                if child.is_dir():
                    add("isolated", child.parent)
    return homes


def scan_codex_usage(
    *,
    codex_homes: list[tuple[str, Path]] | None = None,
    workspace_root: Path | None = None,
    period: str = "all",
    scope_filter: str = "all",
    custom_pricing: dict[str, dict[str, float]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate Codex token usage across native and Omini-isolated session rollouts."""
    homes = codex_homes if codex_homes is not None else discover_codex_homes(workspace_root)
    current_now = (now or datetime.now().astimezone()).astimezone()

    daily_all: dict[str, dict[str, Any]] = {}
    daily_period: dict[str, dict[str, Any]] = {}
    models_map: dict[str, dict[str, Any]] = {}
    workspaces_map: dict[str, dict[str, Any]] = {}
    session_totals: dict[Path | str, dict[str, Any]] = {}
    seen_files: set[Path] = set()
    seen_events: set[tuple] = set()
    homes_scanned = []
    total_input = total_cache = total_output = total_reasoning = total_tokens = total_calls = 0
    total_cost_usd = 0.0
    priced_calls = 0

    for scope, home in homes:
        if scope_filter in ("native", "isolated") and scope != scope_filter:
            continue
        homes_scanned.append(str(home))
        for folder_name in ("sessions", "archived_sessions"):
            folder = home / folder_name
            if not folder.is_dir():
                continue
            for jsonl in folder.rglob("*.jsonl"):
                try:
                    resolved = jsonl.resolve()
                except OSError:
                    continue
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)

                session_id = jsonl.stem
                session_key: Path | str = resolved
                cwd = ""
                current_model = "unknown"
                prev_total_sig: tuple[int, ...] | None = None
                ctx_window = 0

                try:
                    with jsonl.open("r", encoding="utf-8", errors="replace") as stream:
                        for line in stream:
                            if '"token_count"' not in line and '"turn_context"' not in line and '"session_meta"' not in line:
                                continue
                            try:
                                obj = json.loads(line)
                            except ValueError:
                                continue
                            if not isinstance(obj, dict):
                                continue
                            entry_type = obj.get("type")
                            payload = obj.get("payload")
                            if not isinstance(payload, dict):
                                continue
                            ts = parse_iso_timestamp(obj.get("timestamp"))
                            if entry_type == "session_meta":
                                sid = payload.get("id") or payload.get("session_id")
                                if isinstance(sid, str) and sid:
                                    session_id = session_key = sid
                                if not cwd and isinstance(payload.get("cwd"), str):
                                    cwd = payload["cwd"]
                            elif entry_type == "turn_context":
                                if isinstance(payload.get("model"), str) and payload["model"].strip():
                                    current_model = payload["model"].strip()
                                if isinstance(payload.get("cwd"), str) and payload["cwd"].strip():
                                    cwd = payload["cwd"].strip()
                            elif entry_type == "event_msg" and payload.get("type") == "token_count":
                                info = payload.get("info")
                                if not isinstance(info, dict):
                                    continue
                                total_usage = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                                last_usage = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
                                total_sig = (
                                    _safe_int(total_usage.get("input_tokens")),
                                    _safe_int(total_usage.get("cached_input_tokens")),
                                    _safe_int(total_usage.get("output_tokens")),
                                    _safe_int(total_usage.get("reasoning_output_tokens")),
                                    _safe_int(total_usage.get("total_tokens")),
                                )
                                if not any(total_sig):
                                    total_sig = None
                                if prev_total_sig is not None and total_sig == prev_total_sig:
                                    continue
                                prev_total_sig = total_sig

                                raw_inp = _safe_int(last_usage.get("input_tokens"))
                                cached = _safe_int(last_usage.get("cached_input_tokens"))
                                # In Codex/OpenAI usage, input_tokens includes cached_input_tokens.
                                uncached_inp = max(0, raw_inp - cached)
                                out = _safe_int(last_usage.get("output_tokens"))
                                reasoning = _safe_int(last_usage.get("reasoning_output_tokens"))
                                tot = _safe_int(last_usage.get("total_tokens"), raw_inp + out)
                                if tot <= 0:
                                    continue

                                cw = _safe_int(info.get("model_context_window"))
                                if cw > 0:
                                    ctx_window = cw

                                # Match copied events only with an explicit session ID, timestamp,
                                # cumulative counters and per-call usage. A matching filename alone
                                # cannot distinguish independent calls or identify shorter copies.
                                if isinstance(session_key, str) and ts is not None and total_sig is not None:
                                    event_key = (session_key, ts, total_sig, raw_inp, cached, out, reasoning, tot)
                                    if event_key in seen_events:
                                        continue
                                    seen_events.add(event_key)

                                event_ts = ts
                                if event_ts is None:
                                    try:
                                        event_ts = datetime.fromtimestamp(jsonl.stat().st_mtime).astimezone()
                                    except OSError:
                                        event_ts = current_now
                                date_str = event_ts.strftime("%Y-%m-%d")

                                bucket = daily_all.setdefault(date_str, {
                                    "date": date_str, "input": 0, "cache": 0, "output": 0,
                                    "reasoning": 0, "total": 0, "calls": 0, "cost_usd": 0.0,
                                })
                                bucket["input"] += uncached_inp
                                bucket["cache"] += cached
                                bucket["output"] += out
                                bucket["reasoning"] += reasoning
                                bucket["total"] += tot
                                bucket["calls"] += 1

                                if not _date_in_period(date_str, period, current_now):
                                    continue

                                session = session_totals.setdefault(session_key, {
                                    "id": session_id, "input_tokens": 0, "cache_tokens": 0, "output_tokens": 0,
                                    "reasoning_tokens": 0, "total_tokens": 0, "calls": 0,
                                })
                                if "latest" not in session or event_ts >= session["latest"][0]:
                                    session["latest"] = (event_ts, current_model, cwd, raw_inp + out, ctx_window, scope)
                                session["input_tokens"] += uncached_inp
                                session["cache_tokens"] += cached
                                session["output_tokens"] += out
                                session["reasoning_tokens"] += reasoning
                                session["total_tokens"] += tot
                                session["calls"] += 1

                                cost, priced = estimate_cost_usd(
                                    current_model,
                                    input_tokens=uncached_inp,
                                    cached_tokens=cached,
                                    output_tokens=out,
                                    custom_pricing=custom_pricing,
                                )
                                total_input += uncached_inp
                                total_cache += cached
                                total_output += out
                                total_reasoning += reasoning
                                total_tokens += tot
                                total_calls += 1
                                total_cost_usd += cost
                                if priced:
                                    priced_calls += 1
                                pb = daily_period.setdefault(date_str, {
                                    "date": date_str, "input": 0, "cache": 0, "output": 0,
                                    "reasoning": 0, "total": 0, "calls": 0, "cost_usd": 0.0,
                                })
                                pb["input"] += uncached_inp
                                pb["cache"] += cached
                                pb["output"] += out
                                pb["reasoning"] += reasoning
                                pb["total"] += tot
                                pb["calls"] += 1
                                pb["cost_usd"] += cost
                                daily_all[date_str]["cost_usd"] += cost

                                mb = models_map.setdefault(current_model, {
                                    "model": current_model, "calls": 0, "input": 0, "cache": 0,
                                    "output": 0, "reasoning": 0, "total": 0, "cost_usd": 0.0,
                                })
                                mb["calls"] += 1
                                mb["input"] += uncached_inp
                                mb["cache"] += cached
                                mb["output"] += out
                                mb["reasoning"] += reasoning
                                mb["total"] += tot
                                mb["cost_usd"] += cost

                                ws_key = cwd or "(未记录工作区)"
                                wb = workspaces_map.setdefault(ws_key, {
                                    "workspace": ws_key, "calls": 0, "total": 0, "cost_usd": 0.0, "sessions": set(),
                                })
                                wb["calls"] += 1
                                wb["total"] += tot
                                wb["cost_usd"] += cost
                                wb["sessions"].add(session_key)
                except OSError:
                    continue

    for row in models_map.values():
        prompt_sum = row["input"] + row["cache"]
        row["cache_hit_rate"] = round(row["cache"] / prompt_sum * 100.0, 1) if prompt_sum > 0 else 0.0
        row["cost_usd"] = round(row["cost_usd"], 4)

    workspaces_rows = [
        {
            "workspace": row["workspace"],
            "sessions": len(row["sessions"]),
            "calls": row["calls"],
            "total": row["total"],
            "cost_usd": round(row["cost_usd"], 4),
        }
        for row in workspaces_map.values()
    ]
    workspaces_rows.sort(key=lambda r: r["total"], reverse=True)
    sessions_list = sorted(session_totals.values(), key=lambda row: row["latest"][0], reverse=True)[:100]
    for session in sessions_list:
        last_ts, last_model, last_workspace, latest_ctx, last_window, scope = session.pop("latest")
        effective_window = last_window or default_context_window(last_model)
        session.update({
            "title": Path(last_workspace).name if last_workspace else session["id"][:16],
            "model": last_model,
            "workspace": last_workspace,
            "source": scope,
            "last_active": last_ts.strftime("%Y-%m-%d %H:%M:%S"),
            "context_tokens": latest_ctx,
            "context_limit": effective_window,
            "context_percent": round(min(999.0, latest_ctx / max(1, effective_window) * 100.0), 1),
        })

    prompt_total = total_input + total_cache
    cache_hit_rate = round(total_cache / prompt_total * 100.0, 1) if prompt_total > 0 else 0.0

    return {
        "kind": "codex",
        "period": period,
        "source_filter": scope_filter,
        "generated_at": current_now.strftime("%Y-%m-%d %H:%M:%S"),
        "homes_scanned": homes_scanned,
        "summary": {
            "total_tokens": total_tokens,
            "input_tokens": total_input,
            "cache_tokens": total_cache,
            "output_tokens": total_output,
            "reasoning_tokens": total_reasoning,
            "cache_hit_rate": cache_hit_rate,
            "calls": total_calls,
            "sessions": len(session_totals),
            "cost_usd": round(total_cost_usd, 4),
            "priced_calls": priced_calls,
            "active_days": len(daily_period),
        },
        "models": sorted(models_map.values(), key=lambda r: r["total"], reverse=True),
        "workspaces": workspaces_rows,
        "daily": sorted(daily_period.values(), key=lambda r: r["date"], reverse=True),
        "heatmap": daily_all,
        "sessions": sessions_list,
    }


def export_usage_csv(report: dict[str, Any], destination: Path) -> None:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["日期", "调用次数", "输入 Token", "缓存读取 Token", "输出 Token", "推理 Token", "总 Token", "预估费用 (USD)"])
        for row in report.get("daily", []):
            cost_usd = row.get("cost_usd")
            writer.writerow([
                row.get("date", ""),
                row.get("calls", 0),
                row.get("input", 0),
                row.get("cache", 0),
                row.get("output", 0),
                row.get("reasoning", 0),
                row.get("total", 0),
                "" if cost_usd is None else f"{_safe_float(cost_usd):.4f}",
            ])


def export_usage_json(report: dict[str, Any], destination: Path) -> None:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
