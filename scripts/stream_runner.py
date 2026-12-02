"""Consume one official agy stream without retaining event logs (stdlib only)."""

import json
import os
import re
import selectors
import signal
import subprocess
import sys
import time


MAX_EVENT_BYTES = 16 * 1024 * 1024


class StreamInterrupted(Exception):
    pass


def _stop(process):
    """Stop this invocation's process group, never unrelated agy sessions."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            continue
    process.wait()


class Events:
    def __init__(self, conversation, on_conversation):
        self.conversation = conversation
        self.on_conversation = on_conversation
        self.initialized = False
        self.result = None
        self.last_step = None
        self.last_progress = 0.0

    def identify(self, value):
        if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError("Stream event has no valid conversation_id.")
        if self.conversation is not None and value != self.conversation:
            raise ValueError("Stream conversation_id changed; refusing to associate different tasks.")
        self.conversation = value

    def consume(self, line):
        if not line.strip():
            return
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid JSON stream event; raw event content was not logged.") from exc
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            raise ValueError("Expected an agy stream event object.")
        kind = event["event"]
        if kind == "init":
            if self.initialized or self.result is not None:
                raise ValueError("Duplicate or late init event in one-task stream.")
            self.identify(event.get("conversation_id"))
            self.initialized = True
            if self.on_conversation:
                self.on_conversation(self.conversation)
            print("run_agy: conversation_id=" + self.conversation, file=sys.stderr, flush=True)
        elif kind in ("step_update", "result"):
            if not self.initialized:
                raise ValueError("Stream did not begin with an init event.")
            if self.result is not None:
                raise ValueError("Unexpected event after the final result in one-task stream.")
            data = event.get(kind)
            if not isinstance(data, dict):
                raise ValueError("Invalid " + kind + " payload.")
            self.identify(data.get("conversation_id"))
            if kind == "result":
                if not isinstance(data.get("status"), str) or not data["status"]:
                    raise ValueError("Final stream result is missing a valid status.")
                self.result = data
                print("run_agy: final result received", file=sys.stderr, flush=True)
            else:
                self.progress(data)
        # Unknown event types are ignored for forward compatibility; they cannot
        # supply a result or replace the task's known conversation ID.

    def progress(self, data):
        category, state = data.get("step_type"), data.get("state")
        if category not in ("tool", "agent_response") or state not in ("ACTIVE", "DONE"):
            return
        index = data.get("step_index")
        if type(index) is not int or index < 0:
            return
        tool = data.get("tool_name", "tool") if category == "tool" else "response"
        tool = re.sub(r"[^A-Za-z0-9_.-]", "_", str(tool))[:80]
        signature = (index, category, state, tool)
        if signature == self.last_step:
            return
        self.last_step = signature
        now = time.monotonic()
        if now - self.last_progress < 2:
            return
        self.last_progress = now
        # Never echo response deltas, tool parameters/results, or reasoning.
        print("run_agy: step {} {} {}".format(index, tool, state), file=sys.stderr, flush=True)


def run_stream(command, workdir, timeout, conversation=None, on_conversation=None):
    """Return (envelope, reason, code); require a terminal result and process exit."""
    events = Events(conversation, on_conversation)
    process = None
    started = time.monotonic()
    deadline = started + timeout if timeout else None
    old_term = signal.getsignal(signal.SIGTERM)

    def interrupted(signum, frame):
        raise StreamInterrupted()

    def remaining():
        value = deadline - time.monotonic() if deadline is not None else None
        if value is not None and value <= 0:
            raise subprocess.TimeoutExpired(command[0], timeout)
        return value

    try:
        signal.signal(signal.SIGTERM, interrupted)
        process = subprocess.Popen(
            command, cwd=str(workdir), shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=None, start_new_session=True, bufsize=0,
        )
        buffer = b""
        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                available = remaining()
                for key, _ in selector.select(min(available, 1) if available is not None else 1):
                    try:
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        if buffer:
                            events.consume(buffer)
                            buffer = b""
                        continue
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if len(line) > MAX_EVENT_BYTES:
                            raise ValueError("Stream event exceeds the 16 MiB limit.")
                        events.consume(line)
                    if len(buffer) > MAX_EVENT_BYTES:
                        raise ValueError("Stream event exceeds the 16 MiB limit.")
        code = process.wait(timeout=remaining())
        if events.result is None:
            raise ValueError("agy stream ended without a final result (process exit code {}). Inspect stderr and task state before resuming.".format(code))
        payload = events.result
        if code != 0 or payload["status"] != "SUCCESS":
            reason = "agy exited with code {} and status {}".format(code, payload["status"])
            if payload.get("error"):
                reason += ": " + json.dumps(payload["error"], ensure_ascii=False)
            else:
                reason += "; inspect response and stderr for details."
            return payload, reason, code if 1 <= code <= 255 else 1
        return payload, None, 0
    except subprocess.TimeoutExpired:
        reason, code, status = "agy exceeded --print-timeout plus the 30s startup grace period; inspect actual task state before resuming.", 124, "ERROR"
    except (KeyboardInterrupt, StreamInterrupted):
        reason, code, status = "Interrupted agy locally; inspect actual task state before resuming. No automatic retry was performed.", 130, "INTERRUPTED"
    except (OSError, ValueError) as exc:
        reason, code, status = "agy stream failed: " + str(exc), 1, "ERROR"
    finally:
        try:
            if process is not None:
                if process.poll() is None or events.result is None:
                    _stop(process)
                process.stdout.close()
        finally:
            signal.signal(signal.SIGTERM, old_term)
    payload = dict(events.result or {})
    payload.update(status=status, conversation_id=events.conversation)
    payload.setdefault("duration_seconds", round(time.monotonic() - started, 3))
    payload["error"] = {"cli_error": payload.get("error"), "wrapper_error": reason}
    return payload, reason, code
