#!/usr/bin/env python3
"""Read saved Antigravity App index, transcript, and output without contacting the App."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
import uuid


DEFAULT_APP_DATA_DIR = Path.home() / ".gemini" / "antigravity"
MAX_DB_BYTES = 128 * 1024 * 1024
IDLE_STATUS = "CASCADE_RUN_STATUS_IDLE"
SUMMARY_COLUMNS = (
    "conversation_id", "title", "status", "step_count", "not_fully_idle",
    "killed", "last_modified_time", "source",
)
INDEX_COLUMNS = (
    "conversation_id", "chunk_index", "chunk_first_step", "chunk_last_step",
    "user_body", "agent_body",
)
LIMITATIONS = [
    "A stable local snapshot with recorded idle state does not prove task completion or current live state.",
    "Search-index text can omit content; user and agent text are grouped separately, not a reconstructed interleaved transcript.",
    "Tool arguments, tool results, and saved thinking are not available in the search-index view.",
    "This is a compatibility reader for the verified App 2.37.0 disk schema, not an official history API.",
]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _plain_path(path, directory=False):
    """Reject symlink traversal before opening a source, including parent paths."""
    for parent in reversed(path.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Source parent must be a plain directory: " + str(parent))
    info = path.lstat()
    wanted = stat.S_ISDIR if directory else stat.S_ISREG
    if stat.S_ISLNK(info.st_mode) or not wanted(info.st_mode):
        raise ValueError("Source must be a plain %s: %s" %
                         ("directory" if directory else "file", path))
    return info


def _no_sidecars(path):
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(path) + suffix):
            raise ValueError("Source has a SQLite sidecar; wait for a stable snapshot: " + str(path) + suffix)


def _source_info(path):
    info = _plain_path(path)
    _no_sidecars(path)
    if info.st_size > MAX_DB_BYTES:
        raise ValueError("Source file exceeds the 128 MiB limit: " + str(path))
    return _identity(info)


def _read_source(path, destination=None):
    """Hash a bounded source; optionally copy it into an already private file."""
    before = _source_info(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    total = 0
    with os.fdopen(descriptor, "rb") as source:
        if _identity(os.fstat(source.fileno())) != before:
            raise ValueError("Source changed before it could be read: " + str(path))
        while True:
            block = source.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > MAX_DB_BYTES:
                raise ValueError("Source file exceeds the 128 MiB limit: " + str(path))
            digest.update(block)
            if destination is not None:
                destination.write(block)
        if _identity(os.fstat(source.fileno())) != before:
            raise ValueError("Source changed while it was being read: " + str(path))
    if total != before[3] or _source_info(path) != before:
        raise ValueError("Source changed while it was being read: " + str(path))
    return before, digest.hexdigest()


class Snapshot:
    def __init__(self, source, temporary_directory, name):
        self.source = source
        self.copy = Path(temporary_directory) / name
        descriptor = os.open(self.copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as destination:
            self.fingerprint = _read_source(source, destination)

    def connect(self):
        connection = sqlite3.connect(self.copy.as_uri() + "?mode=ro&immutable=1", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        return connection

    def verify(self):
        if _read_source(self.source) != self.fingerprint:
            raise ValueError("Source changed during the review; no result was emitted: " + str(self.source))


def _require_columns(connection, table, required):
    # Table names are fixed by this module, never supplied by conversation content.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(" + table + ")")}
    missing = set(required) - columns
    if missing:
        raise ValueError("Unsupported App database schema: %s lacks %s" %
                         (table, ", ".join(sorted(missing))))


def _integer(value, field):
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        number = int(value)
    else:
        raise ValueError("Invalid integer in App index: " + field)
    if number < 0:
        raise ValueError("Negative integer in App index: " + field)
    return number


def _conversation_id(value):
    if not isinstance(value, str):
        raise ValueError("Conversation ID must be a UUID string.")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("Conversation ID must be a UUID.") from exc
    if str(parsed) != value:
        raise ValueError("Conversation ID must be a canonical lowercase UUID.")
    return value


def _metadata(row):
    if row["source"] != "" or row["status"] != IDLE_STATUS:
        raise ValueError("Only native App conversations with recorded idle state are supported.")
    if row["not_fully_idle"] != 0 or row["killed"] != 0:
        raise ValueError("Conversation is not fully idle or was killed.")
    if not isinstance(row["title"], str) or not isinstance(row["last_modified_time"], str):
        raise ValueError("Unsupported conversation metadata types.")
    if len(row["title"]) > 4096 or len(row["last_modified_time"]) > 128:
        raise ValueError("Conversation metadata exceeds the supported size.")
    return {
        "conversation_id": _conversation_id(row["conversation_id"]),
        "title": row["title"],
        "recorded_status": row["status"],
        "recorded_idle": True,
        "task_completion_verified": False,
        "step_count": _integer(row["step_count"], "step_count"),
        "last_modified_time": row["last_modified_time"],
    }


def _base_result(root):
    return {
        "status": "SUCCESS",
        "app_data_dir": str(root),
        "snapshot_time": _now(),
        "coverage": {
            "source": "local_search_index",
            "live_state_verified": False,
            "tool_arguments_and_results": False,
            "hidden_reasoning": False,
        },
        "limitations": list(LIMITATIONS),
    }


def _list_sessions(connection, root, limit):
    query = (
        "SELECT " + ",".join(SUMMARY_COLUMNS) + " FROM conversation_summaries "
        "WHERE source = '' AND status = ? AND not_fully_idle = 0 AND killed = 0 "
        "ORDER BY last_modified_time DESC, conversation_id"
    )
    candidates = []
    checked_paths = []
    for row in connection.execute(query, (IDLE_STATUS,)):
        metadata = _metadata(row)
        path = root / "conversations" / (metadata["conversation_id"] + ".db")
        try:
            identity = _source_info(path)
        except FileNotFoundError:
            continue
        candidates.append(metadata)
        checked_paths.append((path, identity))
        if len(candidates) > limit:
            break
    for path, identity in checked_paths:
        if _source_info(path) != identity:
            raise ValueError("Conversation database changed while listing: " + str(path))
    result = _base_result(root)
    result.update({"conversations": candidates[:limit], "has_more": len(candidates) > limit})
    result["coverage"]["content"] = "metadata_only"
    return result


def _role_texts(user, agent, max_chars):
    if not isinstance(user, str) or not isinstance(agent, str):
        raise ValueError("Unsupported search-index text type.")
    # Share the budget between roles, then reuse a short role's unused allowance.
    user_budget = min(len(user), max_chars // 2)
    agent_budget = min(len(agent), max_chars - user_budget)
    user_budget = min(len(user), max_chars - agent_budget)
    return {
        role: {"text": value[:budget], "total_chars": len(value),
               "returned_chars": min(len(value), budget), "truncated": len(value) > budget}
        for role, value, budget in (("user", user, user_budget), ("agent", agent, agent_budget))
    }


def _conversation_steps(connection, root, conversation_id, temp_dir):
    row = connection.execute(
        "SELECT " + ",".join(SUMMARY_COLUMNS) +
        " FROM conversation_summaries WHERE conversation_id = ?", (conversation_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Conversation was not found in the App summary index.")
    metadata = _metadata(row)
    step_snapshot = Snapshot(root / "conversations" / (conversation_id + ".db"), temp_dir, "steps.db")
    steps = step_snapshot.connect()
    try:
        _require_columns(steps, "steps", ("idx", "step_type", "status"))
        count, first_step, last_step = steps.execute("SELECT COUNT(*),MIN(idx),MAX(idx) FROM steps").fetchone()
        if count == 0 or count != metadata["step_count"] or first_step != 0 or last_step != count - 1:
            raise ValueError("Summary and conversation step range disagree or contain no steps.")
        raw_step_types = [dict(row) for row in steps.execute(
            "SELECT step_type AS value, COUNT(*) AS count FROM steps GROUP BY step_type ORDER BY step_type")]
        raw_statuses = [dict(row) for row in steps.execute(
            "SELECT status AS value, COUNT(*) AS count FROM steps GROUP BY status ORDER BY status")]
        if any(not isinstance(item["value"], int) for item in raw_step_types + raw_statuses):
            raise ValueError("Unsupported step enum storage type.")
    finally:
        steps.close()
    info = {"count": count, "first_index": first_step, "last_index": last_step,
            "raw_step_type_counts": raw_step_types, "raw_status_counts": raw_statuses}
    return metadata, info, step_snapshot


def _read_session(connection, root, conversation_id, chunk_index, max_chars, temp_dir):
    metadata, info, step_snapshot = _conversation_steps(connection, root, conversation_id, temp_dir)
    _require_columns(connection, "conversations_fts", INDEX_COLUMNS)
    last_step = info["last_index"]
    chunks = []
    for row in connection.execute(
        "SELECT chunk_index,chunk_first_step,chunk_last_step FROM conversations_fts "
        "WHERE conversation_id = ?", (conversation_id,)
    ):
        if row["chunk_index"] in (-1, "-1"):
            continue  # The title-only index row is not a conversation text chunk.
        item = {key: _integer(row[key], key) for key in row.keys()}
        if item["chunk_first_step"] > item["chunk_last_step"] or item["chunk_last_step"] > last_step:
            raise ValueError("Invalid search-index step range.")
        chunks.append(item)
    chunks.sort(key=lambda item: item["chunk_index"])
    indices = [item["chunk_index"] for item in chunks]
    if (not chunks or indices != list(range(len(chunks)))
            or min(item["chunk_first_step"] for item in chunks) != 0
            or max(item["chunk_last_step"] for item in chunks) != last_step):
        raise ValueError("Search-index coverage is missing, duplicated, or behind the conversation steps.")
    selected = next((item for item in chunks if item["chunk_index"] == chunk_index), None)
    if selected is None:
        raise ValueError("Requested chunk index is unavailable; available indices: " + ",".join(map(str, indices)))
    row = connection.execute(
        "SELECT user_body,agent_body FROM conversations_fts WHERE conversation_id = ? AND chunk_index = ?",
        (conversation_id, chunk_index)
    ).fetchone()
    if row is None:
        raise ValueError("Selected search-index chunk could not be read.")
    texts = _role_texts(row["user_body"], row["agent_body"], max_chars)
    step_snapshot.verify()
    result = _base_result(root)
    result.update({
        "conversation": metadata,
        "steps": info,
        "chunks": {"total": len(chunks), "ranges": chunks, "selected_index": chunk_index},
        "texts": texts,
        "truncated": any(item["truncated"] for item in texts.values()),
    })
    result["coverage"].update({"content": "one_index_chunk_grouped_by_role", "step_enums": "raw_unmapped"})
    return result, step_snapshot


def _trace_fields(value):
    fields = value.split(",")
    if (not fields or len(set(fields)) != len(fields)
            or any(field not in ("content", "tool_calls", "thinking", "error") for field in fields)):
        raise argparse.ArgumentTypeError("fields must be unique comma-separated content,tool_calls,thinking,error")
    return fields


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key in saved transcript.")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Non-finite JSON number in saved transcript.")


def _trace_row(row, expected_index):
    if not isinstance(row, dict) or type(row.get("step_index")) is not int or row["step_index"] != expected_index:
        raise ValueError("Transcript step indices must be consecutive integers matching the database.")
    for field in ("type", "status", "source", "created_at"):
        if not isinstance(row.get(field), str) or not row[field] or len(row[field]) > 256:
            raise ValueError("Unsupported transcript metadata: " + field)
    for field in ("content", "thinking", "error"):
        if field in row and not isinstance(row[field], str):
            raise ValueError("Unsupported transcript text field: " + field)
    truncated = row.get("truncated_fields", [])
    if (not isinstance(truncated, list) or len(truncated) > 64
            or any(not isinstance(field, str) or len(field) > 256 for field in truncated)):
        raise ValueError("Unsupported transcript truncation metadata.")
    calls = row.get("tool_calls", [])
    if not isinstance(calls, list) or len(calls) > 256:
        raise ValueError("Unsupported transcript tool-call collection.")
    for call in calls:
        if (not isinstance(call, dict) or not isinstance(call.get("name"), str)
                or not call["name"] or len(call["name"]) > 256 or not isinstance(call.get("args"), dict)):
            raise ValueError("Unsupported transcript tool-call fields.")


def _text_piece(text, limit, offset=0):
    value = text[offset:offset + limit]
    return {"text": value, "total_chars": len(text), "returned_chars": len(value),
            "truncated": offset + len(value) < len(text)}


def _saved_result(root, metadata, info, source, content):
    result = _base_result(root)
    result.update({"conversation": metadata, "steps": info, "source_file": str(source)})
    result["coverage"] = {"source": content, "live_state_verified": False, "complete_history": False}
    result["limitations"] = [LIMITATIONS[0], LIMITATIONS[-1],
        "Saved content and saved thinking do not guarantee complete internal reasoning or untruncated original output.",
        "Historical step statuses, including RUNNING, are recorded values rather than live task state."]
    return result


def _read_trace(connection, root, conversation_id, args, temp_dir):
    metadata, info, step_snapshot = _conversation_steps(connection, root, conversation_id, temp_dir)
    if args.start_step >= info["count"]:
        raise ValueError("Requested start step is outside the saved conversation.")
    logs = root / "brain" / conversation_id / ".system_generated" / "logs"
    full = logs / "transcript_full.jsonl"
    fallback = not os.path.lexists(full)
    source = logs / "transcript.jsonl" if fallback else full
    if not os.path.lexists(source):
        raise ValueError("Saved transcript is missing; use the read subcommand explicitly for an index-only review.")
    transcript = Snapshot(source, temp_dir, "transcript.jsonl")
    selected, count, thinking_available, source_truncated = [], 0, False, False
    end = min(info["count"], args.start_step + args.limit)
    try:
        with transcript.copy.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line, object_pairs_hook=_json_object, parse_constant=_invalid_constant)
                except (ValueError, RecursionError) as exc:
                    raise ValueError("Invalid saved transcript JSON on line %d." % line_number) from exc
                _trace_row(row, count)
                thinking_available |= bool(row.get("thinking"))
                if args.start_step <= count < end:
                    selected.append(row)
                    source_truncated |= bool(row.get("truncated_fields"))
                count += 1
                if count > info["count"]:
                    raise ValueError("Transcript contains more steps than the saved database.")
    except UnicodeError as exc:
        raise ValueError("Saved transcript is not valid UTF-8 text.") from exc
    if count != info["count"]:
        raise ValueError("Transcript step count does not match the saved database.")
    if sum(len(row.get("tool_calls", [])) for row in selected) > 1000:
        raise ValueError("Selected page has too many tool calls; reduce --limit.")
    entries, remaining, wrapper_truncated = [], args.max_chars, False
    for row in selected:
        entry = {key: row[key] for key in ("step_index", "type", "status", "source", "created_at")}
        entry["source_truncated_fields"] = row.get("truncated_fields", [])
        for field in args.fields:
            if field not in row:
                continue
            if field == "tool_calls":
                entry[field] = []
                for call in row[field]:
                    text = json.dumps(call["args"], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                    piece = _text_piece(text, remaining)
                    piece["format"] = "json"
                    entry[field].append({"name": call["name"], "args": piece})
                    remaining -= piece["returned_chars"]
                    wrapper_truncated |= piece["truncated"]
            else:
                piece = _text_piece(row[field], remaining)
                entry[field] = piece
                remaining -= piece["returned_chars"]
                wrapper_truncated |= piece["truncated"]
        entries.append(entry)
    result = _saved_result(root, metadata, info, source, "saved_transcript")
    result.update({"source_fallback": fallback,
        "page": {"start_step": args.start_step, "returned_steps": len(entries), "total_steps": count,
                 "next_start_step": end if end < count else None, "fields": args.fields},
        "entries": entries, "source_truncated": source_truncated,
        "wrapper_truncated": wrapper_truncated, "truncated": source_truncated or wrapper_truncated})
    result["coverage"].update({"saved_thinking_available": thinking_available,
        "saved_thinking_included": "thinking" in args.fields, "tool_result_links": "not_inferred"})
    result["limitations"].append("Tool calls and result steps are retained separately; no call/result identity is inferred.")
    # A concurrently created full transcript must not silently leave a stale fallback result.
    if fallback and os.path.lexists(full):
        raise ValueError("A full transcript appeared during the read; retry only after the source is stable.")
    return result, [step_snapshot, transcript], full if fallback else None


def _read_output(connection, root, conversation_id, args, temp_dir):
    metadata, info, step_snapshot = _conversation_steps(connection, root, conversation_id, temp_dir)
    if args.step >= info["count"]:
        raise ValueError("Requested output step is outside the saved conversation.")
    source = root / "brain" / conversation_id / ".system_generated" / "steps" / str(args.step) / "output.txt"
    if not os.path.lexists(source):
        raise ValueError("No independent output.txt was saved for the requested step.")
    output = Snapshot(source, temp_dir, "output.txt")
    try:
        with output.copy.open("r", encoding="utf-8", newline="") as stream:
            text = stream.read()
    except UnicodeError as exc:
        raise ValueError("Saved output is not valid UTF-8 text.") from exc
    if args.offset > len(text):
        raise ValueError("Requested character offset is beyond the saved output.")
    piece = _text_piece(text, args.max_chars, args.offset)
    end = args.offset + piece["returned_chars"]
    result = _saved_result(root, metadata, info, source, "saved_step_output")
    result.update({"page": {"step_index": args.step, "offset": args.offset,
        "next_offset": end if end < len(text) else None}, "output": piece, "truncated": piece["truncated"]})
    return result, [step_snapshot, output]


def _bounded_integer(minimum, maximum):
    def parse(value):
        try:
            number = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("must be an integer") from exc
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError("must be between %d and %d" % (minimum, maximum))
        return number
    return parse


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    result = Parser(description=__doc__)
    result.add_argument("--app-data-dir", default=str(DEFAULT_APP_DATA_DIR))
    subparsers = result.add_subparsers(dest="command", required=True, parser_class=Parser)
    listing = subparsers.add_parser("list", help="List recorded-idle native App sessions; metadata only.")
    listing.add_argument("--limit", type=_bounded_integer(1, 50), default=10)
    reading = subparsers.add_parser("read", help="Read one stable search-index chunk from a named session.")
    reading.add_argument("--conversation", required=True)
    reading.add_argument("--chunk-index", type=_bounded_integer(0, 2147483647), default=0)
    reading.add_argument("--max-chars", type=_bounded_integer(1, 100000), default=24000)
    trace = subparsers.add_parser("trace", help="Read saved step text, tool arguments, results, and optional thinking.")
    trace.add_argument("--conversation", required=True)
    trace.add_argument("--start-step", type=_bounded_integer(0, 2147483647), default=0)
    trace.add_argument("--limit", type=_bounded_integer(1, 100), default=20)
    trace.add_argument("--fields", type=_trace_fields, default="content,tool_calls,error")
    trace.add_argument("--max-chars", type=_bounded_integer(1, 100000), default=24000)
    output = subparsers.add_parser("output", help="Read an existing step output file; never execute its contents.")
    output.add_argument("--conversation", required=True)
    output.add_argument("--step", type=_bounded_integer(0, 2147483647), required=True)
    output.add_argument("--offset", type=_bounded_integer(0, MAX_DB_BYTES), default=0)
    output.add_argument("--max-chars", type=_bounded_integer(1, 100000), default=24000)
    return result


def run(args):
    root = Path(os.path.abspath(os.path.expanduser(args.app_data_dir)))
    _plain_path(root, directory=True)
    conversation_id = _conversation_id(args.conversation) if args.command != "list" else None
    with tempfile.TemporaryDirectory(prefix="agy-app-read-") as temporary_directory:
        os.chmod(temporary_directory, 0o700)
        summary = Snapshot(root / "conversation_summaries.db", temporary_directory, "summary.db")
        connection = summary.connect()
        snapshots, absent_full = [], None
        try:
            _require_columns(connection, "conversation_summaries", SUMMARY_COLUMNS)
            if args.command == "list":
                result = _list_sessions(connection, root, args.limit)
            elif args.command == "read":
                result, step_snapshot = _read_session(
                    connection, root, conversation_id, args.chunk_index, args.max_chars, temporary_directory)
                snapshots.append(step_snapshot)
            elif args.command == "trace":
                result, snapshots, absent_full = _read_trace(connection, root, conversation_id, args, temporary_directory)
            else:
                result, snapshots = _read_output(connection, root, conversation_id, args, temporary_directory)
        finally:
            connection.close()
        summary.verify()
        for snapshot in snapshots:
            snapshot.verify()
        if absent_full is not None and os.path.lexists(absent_full):
            raise ValueError("A full transcript appeared during the read; no fallback result was emitted.")
    return result


def main(argv=None):
    try:
        result = run(parser().parse_args(argv))
        serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        serialized.encode("utf-8")  # Reject lone surrogates before emitting any content.
    except (ValueError, OSError, sqlite3.Error, RecursionError) as exc:
        error = "Saved text cannot be represented as valid UTF-8." if isinstance(exc, UnicodeError) else str(exc)
        print(json.dumps({"status": "ERROR", "error": error}, ensure_ascii=True, separators=(",", ":")))
        return 1
    print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
