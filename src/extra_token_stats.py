"""Client-specific usage snapshots for Claude Desktop and DeepSeek Harness."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from assistant_data import atomic_bytes
from token_stats import _period_start


_CLIENT_LABELS = {"claude_desktop": "Claude 桌面端", "deepseek": "DeepSeek Harness"}
_EMPTY_SOURCE = {
    "claude_desktop": "暂无 Claude 桌面端用量。请导入只包含 Claude 桌面端调用的用量 JSON。",
    "deepseek": "暂无 DeepSeek Harness 桌面端用量。本机 Harness 记录缺少客户端标识，请导入桌面端用量 JSON。",
}
_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_TOKEN_COUNT = 2**53 - 1


def _client_label(mode: str) -> str:
    try:
        return _CLIENT_LABELS[mode]
    except KeyError:
        raise ValueError("请选择支持用量导入的客户端。") from None


def _snapshot_path(mode: str, workspace_root: Path) -> Path:
    return Path(workspace_root) / "token-usage" / f"{mode}.json"


def _parse_call(record: dict) -> dict:
    timestamp = record["timestamp"]
    model = record["model"]
    if not isinstance(timestamp, str) or len(timestamp) > 40:
        raise ValueError("timestamp 必须是带时区的 ISO 8601 时间。")
    try:
        date = datetime.fromisoformat(timestamp)
        if date.tzinfo is None:
            raise ValueError
        date.astimezone()
    except (OSError, OverflowError, ValueError):
        raise ValueError("timestamp 必须是带时区的 ISO 8601 时间。") from None
    if not isinstance(model, str) or not model.strip() or len(model) > 256 or not model.isprintable():
        raise ValueError("model 必须是 1–256 字符的模型名称。")

    call = {"timestamp": timestamp, "model": model.strip()}
    for key in ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens"):
        if key not in record and key in ("cached_input_tokens", "reasoning_tokens"):
            continue
        value = record[key]
        if type(value) is not int or not 0 <= value <= _MAX_TOKEN_COUNT:
            raise ValueError(f"{key} 必须是有效的非负整数。")
        call[key] = value
    if call.get("cached_input_tokens", 0) > call["input_tokens"]:
        raise ValueError("cached_input_tokens 是 input_tokens 的一部分。")
    if call.get("reasoning_tokens", 0) > call["output_tokens"]:
        raise ValueError("reasoning_tokens 是 output_tokens 的一部分。")

    for key, limit in (("session_id", 256), ("workspace", 4096)):
        if key in record:
            value = record[key]
            if not isinstance(value, str) or len(value) > limit or (value and not value.isprintable()):
                raise ValueError(f"{key} 必须是有效的文本。")
            if value.strip():
                call[key] = value.strip()
    return call


def _read_calls(path: Path, mode: str) -> list[dict]:
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(_MAX_JSON_BYTES + 1)
    except OSError:
        raise ValueError("读取用量文件失败，请确认文件仍可访问。") from None
    if len(data) > _MAX_JSON_BYTES:
        raise ValueError("用量 JSON 超过 16 MiB。")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError("用量文件必须是有效的 UTF-8 JSON。") from None
    if not isinstance(payload, dict) or "client" not in payload:
        raise ValueError("用量 JSON 缺少 client 字段。")
    if payload["client"] != mode:
        raise ValueError(f"用量文件的 client 与 {_client_label(mode)} 不匹配。")
    records = payload.get("records")
    if not isinstance(records, list):
        raise ValueError("用量 JSON 的 records 必须是数组。")

    calls = []
    for index, record in enumerate(records, start=1):
        try:
            if not isinstance(record, dict):
                raise ValueError("应为 JSON 对象。")
            calls.append(_parse_call(record))
        except KeyError as error:
            raise ValueError(f"第 {index} 条记录缺少 {error.args[0]}。") from None
        except ValueError as error:
            raise ValueError(f"第 {index} 条记录有误。{error}") from None
    return calls


def import_extra_usage(mode: str, source_path: Path, *, workspace_root: Path) -> int:
    """Validate the complete input and atomically replace this client's snapshot."""
    _client_label(mode)
    calls = _read_calls(source_path, mode)
    payload = json.dumps({"client": mode, "records": calls}, ensure_ascii=False, separators=(",", ":"))
    atomic_bytes(_snapshot_path(mode, workspace_root), payload.encode("utf-8"))
    return len(calls)


def _empty_totals() -> dict:
    return dict.fromkeys(("calls", "input", "cache", "output", "reasoning", "total"), 0) | {"cost_usd": None}


def _add_usage(row: dict, call: dict) -> None:
    cache = call.get("cached_input_tokens", 0)
    row["calls"] += 1
    row["input"] += call["input_tokens"] - cache
    row["cache"] += cache
    row["output"] += call["output_tokens"]
    row["reasoning"] += call.get("reasoning_tokens", 0)
    row["total"] += call["input_tokens"] + call["output_tokens"]


def _cache_hit_rate(row: dict) -> float:
    input_tokens = row["input"] + row["cache"]
    return round(row["cache"] * 100 / input_tokens, 1) if input_tokens else 0.0


def scan_extra_usage(
    mode: str, *, import_path: Path | None = None, workspace_root: Path | None = None,
    period: str = "all", now: datetime | None = None,
) -> dict:
    """Read one explicitly attributed source and summarize its measured Token counts."""
    label = _client_label(mode)
    path = Path(import_path) if import_path is not None else None
    if path is None and workspace_root is not None:
        snapshot = _snapshot_path(mode, workspace_root)
        if snapshot.exists():
            path = snapshot
    calls = _read_calls(path, mode) if path is not None else []
    current = (now or datetime.now()).astimezone()
    start = _period_start(period, current)
    totals = _empty_totals()
    models, workspaces, daily, heatmap, sessions = {}, {}, {}, {}, {}

    for call in calls:
        timestamp = datetime.fromisoformat(call["timestamp"]).astimezone()
        day = timestamp.date().isoformat()
        heatmap_row = heatmap.setdefault(day, {"date": day, **_empty_totals()})
        _add_usage(heatmap_row, call)
        if start is not None and not start.date() <= timestamp.date() <= current.date():
            continue
        _add_usage(totals, call)
        daily[day] = heatmap_row
        model, session_id, workspace = call["model"], call.get("session_id"), call.get("workspace")
        model_row = models.setdefault(model, {"model": model, **_empty_totals()})
        _add_usage(model_row, call)
        if workspace:
            row = workspaces.setdefault(workspace, {"workspace": workspace, "session_ids": set(), **_empty_totals()})
            _add_usage(row, call)
            if session_id:
                row["session_ids"].add(session_id)
        if session_id:
            row = sessions.setdefault(session_id, {
                "id": session_id, "source": "imported", "models": set(), "timestamp": timestamp,
                "workspace": workspace or "",
                **_empty_totals(),
            })
            _add_usage(row, call)
            row["models"].add(model)
            if timestamp >= row["timestamp"]:
                row["timestamp"] = timestamp
                row["workspace"] = workspace or ""

    for row in models.values():
        row["cache_hit_rate"] = _cache_hit_rate(row)
    for row in workspaces.values():
        row["sessions"] = len(row.pop("session_ids"))
    session_rows = sorted(sessions.values(), key=lambda row: row["timestamp"], reverse=True)
    for row in session_rows:
        row["last_active"] = row.pop("timestamp").strftime("%Y-%m-%d %H:%M:%S")
        used_models = row.pop("models")
        row["model"] = next(iter(used_models)) if len(used_models) == 1 else "多个模型"
        for key in ("input", "cache", "output", "reasoning", "total"):
            row[f"{key}_tokens"] = row.pop(key)

    message = _EMPTY_SOURCE[mode]
    if path is not None:
        message = f"{label} · 本地导入 {len(calls):,} 条调用记录 · 当前时段 {totals['calls']:,} 条。"
    return {
        "kind": mode,
        "period": period,
        "source_filter": "imported" if path is not None else "all",
        "source_message": message,
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S"),
        "homes_scanned": [],
        "summary": {
            "total_tokens": totals["total"], "input_tokens": totals["input"], "cache_tokens": totals["cache"],
            "output_tokens": totals["output"], "reasoning_tokens": totals["reasoning"],
            "cache_hit_rate": _cache_hit_rate(totals), "calls": totals["calls"], "sessions": len(sessions),
            "cost_usd": None, "priced_calls": 0, "active_days": len(daily),
        },
        "models": sorted(models.values(), key=lambda row: row["total"], reverse=True),
        "workspaces": sorted(workspaces.values(), key=lambda row: row["total"], reverse=True),
        "daily": sorted(daily.values(), key=lambda row: row["date"], reverse=True),
        "heatmap": heatmap,
        "sessions": session_rows[:100],
    }
