#!/usr/bin/env python3
"""Run one bounded Antigravity task; emit a compact JSON result (stdlib only)."""

import argparse
import hashlib
import json
import math
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


sys.dont_write_bytecode = True

FIELDS = (
    "status", "conversation_id", "response", "structured_output",
    "usage", "duration_seconds", "error",
)
DURATION_PART = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")
UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6,
         "ms": 1e-3, "s": 1, "m": 60, "h": 3600}


def duration_seconds(value):
    """Parse nonnegative Go-style durations; zero explicitly disables timeout."""
    if value == "0":
        return 0.0
    position, total = 0, 0.0
    for match in DURATION_PART.finditer(value):
        if match.start() != position:
            break
        total += float(match.group(1)) * UNITS[match.group(2)]
        position = match.end()
    if position != len(value) or not value or not math.isfinite(total):
        raise ValueError("Invalid --print-timeout; use e.g. 30s, 10m, 1h30m, or 0.")
    return total


def emit(payload, reason=None, exit_code=0):
    result = {field: payload.get(field) for field in FIELDS}
    if reason:
        if not result["error"]:
            result["error"] = reason
        print("run_agy: " + reason, file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return exit_code


def fail(reason, exit_code=1):
    return emit({"status": "ERROR"}, reason, exit_code)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--workdir", default=".", help="Child process cwd (default: current directory)")
    prompts = parser.add_mutually_exclusive_group()
    prompts.add_argument("--prompt", help="Literal task text")
    prompts.add_argument("--prompt-file", help="UTF-8 task file, or - for stdin")
    parser.add_argument("--model", help="Exact slug from the current account's agy models")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--mode", choices=("plan", "auto", "accept-edits"), default="plan")
    parser.add_argument("--sandbox", action="store_true")
    parser.add_argument("--add-dir", action="append", default=[], help="Additional workspace directory; repeatable, not inherently read-only")
    parser.add_argument("--conversation", help="Resume this task's conversation ID")
    tasks = parser.add_mutually_exclusive_group()
    tasks.add_argument("--task", help="Create a named task record for this canonical workdir")
    tasks.add_argument("--resume-task", help="Resume a named task in this canonical workdir")
    parser.add_argument("--task-summary", help="Short goal/scope for a new --task (required, at most 400 characters)")
    parser.add_argument("--records-dir", type=Path, help="Optional record location; default ~/.codex/agy-delegate/tasks")
    parser.add_argument("--protect-file", action="append", default=[], help="Detect changes to this file before/after the run; repeatable, relative to workdir")
    parser.add_argument("--print-timeout", default="10m", help="CLI duration; default 10m, 0 disables limit")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json-schema", help="Inline JSON schema or path relative to workdir; passed through without local schema validation")
    output.add_argument("--deliverable", choices=("review", "code", "model-check"), help="Request and validate a structured task report")
    parser.add_argument("--artifact-root", action="append", default=[], help="Allowed root for reported artifacts (repeatable); replaces the workdir default, grants no write permission")
    parser.add_argument("--expect-artifact", action="append", default=[], help="Required output file, relative to workdir; requires --deliverable")
    parser.add_argument("--progress", action="store_true", help="Consume stream-json, show brief stderr progress, checkpoint named tasks early")
    slash = parser.add_mutually_exclusive_group()
    slash.add_argument("--disable-slash-commands", dest="disable_slash", action="store_true", help="Disable slash expansion (default in auto/accept-edits; overrides plan)")
    slash.add_argument("--enable-slash-commands", dest="disable_slash", action="store_false", help="Enable slash expansion (default in plan; overrides auto/accept-edits)")
    parser.set_defaults(disable_slash=None)
    parser.add_argument("--dangerously-skip-permissions", action="store_true", help="Only with explicit user authorization for this task; NEVER enabled by default")
    args = parser.parse_args()
    if args.disable_slash is None:
        args.disable_slash = args.mode != "plan"
    return args


def read_prompt(args):
    if args.prompt is not None:
        prompt = args.prompt
    elif args.prompt_file and args.prompt_file != "-":
        prompt = Path(args.prompt_file).expanduser().read_text(encoding="utf-8")
    else:
        if sys.stdin.isatty():
            raise ValueError("Provide --prompt, --prompt-file, or pipe a task through stdin.")
        prompt = sys.stdin.read()
    if not prompt.strip():
        raise ValueError("The task prompt is empty.")
    if "\0" in prompt:
        raise ValueError("The task prompt contains a NUL byte, which cannot be passed to agy.")
    return prompt


def parse_result(stdout):
    """Expect the single JSON object produced by --output-format json."""
    if not stdout.strip():
        raise ValueError("agy returned empty stdout; inspect stderr for authentication/Keychain or permission errors.")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("agy stdout was not a single valid JSON result: " + str(exc)) from exc
    if not isinstance(payload, dict):
        raise ValueError("agy JSON result must be an object.")
    if not isinstance(payload.get("status"), str) or not payload["status"]:
        raise ValueError("agy JSON result is missing a valid status.")
    return payload


def run_agy(args, workdir, prompt, seconds, extra_dirs, conversation, record=None):
    """Return the CLI envelope, diagnostic reason, and exit code without emitting."""
    executable = shutil.which("agy")
    if not executable:
        return {"status": "ERROR"}, "agy is not installed or not on PATH. Install the official Antigravity CLI and complete login before retrying.", 127
    command = [executable, "-p", prompt, "--output-format", "stream-json" if args.progress else "json",
               "--mode", args.mode, "--print-timeout", args.print_timeout]
    for flag, value in (("--model", args.model), ("--effort", args.effort),
                        ("--conversation", conversation), ("--json-schema", args.json_schema)):
        if value is not None:
            command.extend((flag, value))
    for directory in extra_dirs:
        command.extend(("--add-dir", directory))
    if args.sandbox:
        command.append("--sandbox")
    if args.disable_slash:
        command.append("--disable-slash-commands")
    if args.dangerously_skip_permissions:
        command.append("--dangerously-skip-permissions")

    if args.progress:
        from stream_runner import run_stream
        callback = (lambda cid: record.checkpoint(cid, args.mode, args.model)) if record else None
        return run_stream(command, workdir, seconds + 30 if seconds else None, conversation, callback)

    try:
        # Inherit stderr live: soft-deny and Keychain prompts must remain visible.
        completed = subprocess.run(
            command, cwd=str(workdir), shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=None, text=True, encoding="utf-8",
            errors="replace", timeout=seconds + 30 if seconds else None,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if exc.stdout:
            partial = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
            print("run_agy: partial stdout before timeout:\n" + partial, file=sys.stderr)
        return {"status": "ERROR"}, "agy exceeded --print-timeout " + args.print_timeout + " plus the 30s startup grace period. Inspect stderr; do not automatically repeat a potentially modifying task.", 124
    except (OSError, ValueError) as exc:
        return {"status": "ERROR"}, "Could not execute agy: " + str(exc), 1
    except KeyboardInterrupt:
        return {"status": "INTERRUPTED"}, "Interrupted while waiting for agy; inspect task state before resuming.", 130

    try:
        payload = parse_result(completed.stdout)
    except ValueError as exc:
        if completed.stdout.strip():
            print("run_agy: unparsed stdout:\n" + completed.stdout, file=sys.stderr)
        return {"status": "ERROR"}, str(exc) + " (process exit code " + str(completed.returncode) + ").", 1
    if completed.returncode != 0 or payload["status"] != "SUCCESS":
        reason = "agy exited with code {} and status {}".format(completed.returncode, payload["status"])
        if payload.get("error"):
            reason += ": " + json.dumps(payload["error"], ensure_ascii=False)
        else:
            reason += "; inspect response and stderr for details."
        code = completed.returncode if 1 <= completed.returncode <= 255 else 1
        return payload, reason, code
    return payload, None, 0


def fingerprint(path):
    """Hash one regular file; do not follow a final-component symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ("absent",)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Protected path is not a regular file: " + str(path))
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return ("file", stat.S_IMODE(info.st_mode), digest.hexdigest())


def main():
    args = parse_args()
    task_key = args.task if args.task is not None else args.resume_task
    try:
        workdir = Path(args.workdir).expanduser().resolve(strict=True)
        if not workdir.is_dir():
            raise ValueError("--workdir must be an existing directory.")
        if args.mode in ("auto", "accept-edits") and not args.sandbox:
            raise ValueError("Editing modes require --sandbox; confirm the permitted write scope in the task.")
        if task_key is not None and args.conversation is not None:
            raise ValueError("Named task options cannot be combined with --conversation.")
        if args.task_summary is not None and args.task is None:
            raise ValueError("--task-summary is only for creating a new --task.")
        if args.records_dir is not None and task_key is None:
            raise ValueError("--records-dir requires --task or --resume-task.")
        if (args.artifact_root or args.expect_artifact) and not args.deliverable:
            raise ValueError("--artifact-root and --expect-artifact require --deliverable.")
        prompt = read_prompt(args)
        seconds = duration_seconds(args.print_timeout)
        artifact_roots, expected_artifacts = [], []
        if args.deliverable:
            from deliverables import schema_for, instructions_for, validate_delivery
            for value in args.artifact_root or [str(workdir)]:
                root = Path(value).expanduser()
                root = (root if root.is_absolute() else workdir / root).resolve(strict=True)
                if not root.is_dir():
                    raise ValueError("--artifact-root must be an existing directory: " + str(root))
                artifact_roots.append(root)
            for value in args.expect_artifact:
                path = Path(value).expanduser()
                path = (path if path.is_absolute() else workdir / path).resolve()
                if not any(path == root or root in path.parents for root in artifact_roots):
                    raise ValueError("Expected artifact is outside the allowed roots: " + str(path))
                expected_artifacts.append(path)
            args.json_schema = json.dumps(schema_for(args.deliverable), ensure_ascii=False)
            prompt += "\n\n" + instructions_for(args.deliverable)
            prompt += "\nReported artifact paths must be under: " + json.dumps([str(p) for p in artifact_roots], ensure_ascii=False)
            if expected_artifacts:
                prompt += "\nRequired output files to produce and include in artifacts: " + json.dumps([str(p) for p in expected_artifacts], ensure_ascii=False)
        extra_dirs = []
        for value in args.add_dir:
            directory = Path(value).expanduser()
            if not directory.is_absolute():
                directory = workdir / directory
            directory = directory.resolve(strict=True)
            if not directory.is_dir():
                raise ValueError("--add-dir must be a directory: " + str(directory))
            extra_dirs.append(str(directory))
        protected = {}
        for value in args.protect_file:
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = workdir / path
            path = path.parent.resolve(strict=True) / path.name
            protected[path] = fingerprint(path)
    except (OSError, ValueError, UnicodeError, RuntimeError) as exc:
        return fail(str(exc), 2)

    record = None
    if task_key is not None:
        # Keep the installed Skill free of bytecode caches.
        sys.dont_write_bytecode = True
        from task_records import TaskRecord
        try:
            record = TaskRecord(workdir, task_key, args.records_dir,
                                args.resume_task is not None, args.task_summary)
        except (OSError, ValueError) as exc:
            return fail("Task record: " + str(exc), 2)

    try:
        conversation = record.conversation_id if record else args.conversation
        payload, reason, code = run_agy(args, workdir, prompt, seconds, extra_dirs, conversation, record)
        issues = []
        if args.deliverable and code == 0:
            try:
                issues.extend("Delivery check: " + item for item in validate_delivery(
                    args.deliverable, payload.get("structured_output"), workdir,
                    artifact_roots, expected_artifacts))
            except (OSError, ValueError, RuntimeError) as exc:
                issues.append("Could not validate delivery: " + str(exc))
            if not issues:
                print("run_agy: delivery structure and artifact paths checked; substantive review pending", file=sys.stderr)
        for path, before in protected.items():
            try:
                if fingerprint(path) != before:
                    issues.append("Protected file changed: " + str(path))
            except (OSError, ValueError) as exc:
                issues.append("Could not verify protected file: " + str(exc))
        if record and code == 0 and not (isinstance(payload.get("conversation_id"), str) and payload["conversation_id"].strip()):
            issues.append("agy returned SUCCESS without a conversation_id; this task cannot be resumed.")
        if issues:
            reason = "; ".join(([reason] if reason else []) + issues)
            reason += ". Inspect the actual state; no files were restored and no automatic retry was performed."
            if not code:
                code = 3
            payload["error"] = {"cli_error": payload.get("error"), "wrapper_error": reason}
        if record:
            try:
                record.finish(payload, code, args.mode, args.model)
                print("run_agy: task record saved (review pending): " + str(record.path), file=sys.stderr)
            except (OSError, ValueError) as exc:
                reason = "; ".join(filter(None, (reason, "Could not save task record: " + str(exc))))
                if not code:
                    code = 3
                payload["error"] = {"cli_error": payload.get("error"), "wrapper_error": reason}
        return emit(payload, reason, code)
    finally:
        if record:
            record.close()


if __name__ == "__main__":
    sys.exit(main())
