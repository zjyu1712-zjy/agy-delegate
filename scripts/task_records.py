#!/usr/bin/env python3
"""Small per-workdir Antigravity task records; never store prompts or responses."""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile


DEFAULT_RECORDS_DIR = Path.home() / ".codex" / "agy-delegate" / "tasks"
REVIEW_STATUSES = ("pending", "complete", "needs-work")
RECORD_FIELDS = {
    "version", "workdir", "task_key", "summary", "conversation_id", "mode",
    "requested_model", "cli_status", "exit_code", "review_status", "updated_at",
    "artifact_paths",
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _workdir(value):
    directory = Path(value).expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("Workdir must be an existing directory.")
    return directory


def _key(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("Task key must be a nonempty string without NUL bytes.")
    return value


def _summary(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 400:
        raise ValueError("A new task requires a nonempty summary of at most 400 characters.")
    return value.strip()


def _paths(workdir, task_key=None, records_dir=None):
    root = Path(records_dir if records_dir is not None else DEFAULT_RECORDS_DIR).expanduser().resolve()
    project = root / _hash(str(workdir))
    record = project / (_hash(_key(task_key)) + ".json") if task_key is not None else None
    return root, project, record


def _acquire(record_path):
    lock_path = record_path.with_suffix(".lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise ValueError("This project task is already in use; wait for that run to finish.") from exc
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _release(descriptor):
    if descriptor is not None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _read(record_path, workdir, task_key=None):
    if record_path.is_symlink():
        raise ValueError("Task record must not be a symbolic link: " + str(record_path))
    try:
        data = json.loads(record_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("Task record is corrupted: " + str(record_path)) from exc
    if not isinstance(data, dict) or set(data) != RECORD_FIELDS or data.get("version") != 1:
        raise ValueError("Task record has an unsupported or incomplete schema: " + str(record_path))
    stored_key = _key(data["task_key"])
    if data["workdir"] != str(workdir) or (task_key is not None and stored_key != task_key):
        raise ValueError("Task record workdir or task key does not match this request.")
    if record_path.name != _hash(stored_key) + ".json":
        raise ValueError("Task record filename does not match its task key.")
    _summary(data["summary"])
    if data["review_status"] not in REVIEW_STATUSES:
        raise ValueError("Task record has an invalid review status.")
    for field in ("conversation_id", "mode", "requested_model"):
        if data[field] is not None and not isinstance(data[field], str):
            raise ValueError("Task record has an invalid " + field + ".")
    if not isinstance(data["cli_status"], str) or not data["cli_status"]:
        raise ValueError("Task record has an invalid CLI status.")
    if data["exit_code"] is not None and type(data["exit_code"]) is not int:
        raise ValueError("Task record has an invalid exit code.")
    if not isinstance(data["updated_at"], str) or not data["updated_at"]:
        raise ValueError("Task record has an invalid update time.")
    artifacts = data["artifact_paths"]
    if not isinstance(artifacts, list) or not all(isinstance(item, str) for item in artifacts):
        raise ValueError("Task record has invalid artifact paths.")
    return data


def _write(record_path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=record_path.parent,
                                         prefix=".record-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, record_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class TaskRecord:
    """Hold one task's nonblocking lock for the complete CLI invocation."""

    def __init__(self, workdir, task_key, records_dir=None, resume=False, summary=None):
        self._lock = None
        self.workdir = _workdir(workdir)
        self.task_key = _key(task_key)
        root, project, self.path = _paths(self.workdir, self.task_key, records_dir)
        try:
            if resume and not self.path.is_file():
                raise ValueError("No record for this project task; start it with --task first.")
            if not resume:
                summary = _summary(summary)
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            project.mkdir(mode=0o700, exist_ok=True)
            project.chmod(0o700)
            self._lock = _acquire(self.path)
            if resume:
                data = _read(self.path, self.workdir, self.task_key)
                if not isinstance(data["conversation_id"], str) or not data["conversation_id"].strip():
                    raise ValueError("This task has no conversation ID to resume; inspect its failed run before starting another task.")
                if summary is not None and _summary(summary) != data["summary"]:
                    raise ValueError("A resumed task keeps its recorded summary; use a new task key for a different objective.")
                data.update(cli_status="RUNNING", exit_code=None, review_status="pending", updated_at=_now())
            else:
                if self.path.exists() or self.path.is_symlink():
                    raise ValueError("This project task already has a record; resume it or use a new task key.")
                data = {
                    "version": 1, "workdir": str(self.workdir), "task_key": self.task_key,
                    "summary": summary, "conversation_id": None, "mode": None,
                    "requested_model": None, "cli_status": "RUNNING", "exit_code": None,
                    "review_status": "pending", "updated_at": _now(), "artifact_paths": [],
                }
            _write(self.path, data)
            self._data = data
        except BaseException:
            self.close()
            raise

    @property
    def conversation_id(self):
        return self._data["conversation_id"]

    def checkpoint(self, conversation_id, mode, requested_model):
        """Persist the stream's ID immediately, without storing event content."""
        if self._lock is None:
            raise ValueError("Cannot checkpoint a closed task record.")
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("Cannot checkpoint an empty conversation ID.")
        if self.conversation_id is not None and conversation_id != self.conversation_id:
            raise ValueError("Cannot replace a task's existing conversation ID.")
        data = dict(self._data)
        data.update(conversation_id=conversation_id, mode=mode,
                    requested_model=requested_model, cli_status="RUNNING",
                    exit_code=None, review_status="pending", updated_at=_now())
        _write(self.path, data)
        self._data = data

    def finish(self, payload, exit_code, mode, requested_model):
        if self._lock is None:
            raise ValueError("Cannot finish a closed task record.")
        data = dict(self._data)
        conversation = payload.get("conversation_id")
        if isinstance(conversation, str) and conversation.strip():
            data["conversation_id"] = conversation
        status = payload.get("status")
        data.update(
            mode=mode, requested_model=requested_model,
            cli_status=status if isinstance(status, str) and status else "ERROR",
            exit_code=exit_code, review_status="pending", updated_at=_now(),
        )
        _write(self.path, data)
        self._data = data

    def close(self):
        descriptor, self._lock = self._lock, None
        _release(descriptor)


def list_records(workdir, records_dir=None):
    workdir = _workdir(workdir)
    _, project, _ = _paths(workdir, records_dir=records_dir)
    if not project.exists():
        return []
    fields = ("task_key", "summary", "cli_status", "exit_code", "review_status", "updated_at")
    records = []
    for path in sorted(project.glob("*.json")):
        data = _read(path, workdir)
        records.append({field: data[field] for field in fields})
    return records


def show_record(workdir, task_key, records_dir=None):
    workdir = _workdir(workdir)
    _, _, path = _paths(workdir, task_key, records_dir)
    return _read(path, workdir, task_key)


def mark_record(workdir, task_key, records_dir, review_status, artifacts=None):
    workdir = _workdir(workdir)
    _, _, path = _paths(workdir, task_key, records_dir)
    if not path.is_file():
        raise ValueError("No record for this project task.")
    if review_status not in REVIEW_STATUSES:
        raise ValueError("Invalid review status.")
    descriptor = _acquire(path)
    try:
        data = _read(path, workdir, task_key)
        if artifacts is not None:
            paths = []
            for value in artifacts:
                artifact = Path(value).expanduser()
                if not artifact.is_absolute():
                    artifact = workdir / artifact
                artifact = artifact.resolve(strict=True)
                if not artifact.is_file() and not artifact.is_dir():
                    raise ValueError("Artifact must be an existing file or directory: " + str(artifact))
                if str(artifact) not in paths:
                    paths.append(str(artifact))
            data["artifact_paths"] = paths
        data.update(review_status=review_status, updated_at=_now())
        _write(path, data)
        return data
    finally:
        _release(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("list", "show", "mark"))
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--task-key")
    parser.add_argument("--records-dir", type=Path)
    parser.add_argument("--review-status", choices=REVIEW_STATUSES)
    parser.add_argument("--artifact", action="append", help="Existing output path; relative paths start at workdir")
    args = parser.parse_args()
    if args.action != "list" and args.task_key is None:
        parser.error("show and mark require --task-key")
    if args.action == "list" and args.task_key is not None:
        parser.error("list is scoped by --workdir; do not pass --task-key")
    if args.action == "mark" and args.review_status is None:
        parser.error("mark requires --review-status")
    if args.action != "mark" and (args.review_status is not None or args.artifact is not None):
        parser.error("--review-status and --artifact apply only to mark")
    try:
        if args.action == "list":
            data = list_records(args.workdir, args.records_dir)
        elif args.action == "show":
            data = show_record(args.workdir, args.task_key, args.records_dir)
        else:
            data = mark_record(args.workdir, args.task_key, args.records_dir, args.review_status, args.artifact)
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, ValueError) as exc:
        print("task_records: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
