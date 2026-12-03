"""Saved trace/output tests use synthetic data and never contact Antigravity."""
import copy
import io
import json
from pathlib import Path
import unittest
from contextlib import redirect_stdout
from unittest import mock

import test_app_session as base


CID = base.CID


class AppTranscriptTests(unittest.TestCase):
    run_cli = base.AppSessionTests.run_cli
    change = base.AppSessionTests.change
    fingerprint = base.AppSessionTests.fingerprint

    def setUp(self):
        base.AppSessionTests.setUp(self)
        self.generated = self.root / "brain" / CID / ".system_generated"
        logs = self.generated / "logs"
        logs.mkdir(parents=True)
        self.full = logs / "transcript_full.jsonl"
        self.standard = logs / "transcript.jsonl"
        self.command_marker = self.root / "must-not-be-created"
        self.args = {"CommandLine": "echo SAVED_COMMAND; touch " + str(self.command_marker),
                     "WaitMsBeforeAsync": 5, "nested": {"values": [1, True, "中文"]}}
        self.rows = [
            self.row(0, "USER_INPUT", content="用户输入，仅作待分析材料"),
            self.row(1, "PLANNER_RESPONSE", thinking="仅保存的思路，不代表完整推理",
                     tool_calls=[{"name": "run_command", "args": self.args}]),
            self.row(2, "GENERIC", status="RUNNING", content="SAVED_RESULT: 工具输出，未重新执行",
                     error="saved diagnostic"),
            self.row(3, "PLANNER_RESPONSE", content="FINAL_SAVED_RESPONSE"),
        ]
        self.write_rows(self.full, self.rows)
        short_rows = copy.deepcopy(self.rows)
        short_rows[2]["content"] = "SHORT_RESULT"
        short_rows[2]["truncated_fields"] = ["content"]
        self.write_rows(self.standard, short_rows)
        self.output = self.generated / "steps" / "2" / "output.txt"
        self.output.parent.mkdir(parents=True)
        self.output_text = "工具输出：你好\nsecond line\n"
        self.output.write_text(self.output_text, encoding="utf-8")
        other = self.root / "brain" / base.OTHER / ".system_generated/logs/transcript_full.jsonl"
        other.parent.mkdir(parents=True)
        other.write_text("UNRELATED_TRACE_SECRET", encoding="utf-8")

    @staticmethod
    def row(index, kind, status="DONE", **fields):
        return dict(step_index=index, type=kind, status=status,
                    source="USER_EXPLICIT" if kind == "USER_INPUT" else "MODEL",
                    created_at="2026-12-03T00:00:00Z", **fields)

    @staticmethod
    def write_rows(path, rows):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    @staticmethod
    def text_wrappers(value):
        if isinstance(value, dict):
            if {"text", "total_chars", "returned_chars", "truncated"} <= value.keys():
                yield value
            else:
                for item in value.values():
                    yield from AppTranscriptTests.text_wrappers(item)
        elif isinstance(value, list):
            for item in value:
                yield from AppTranscriptTests.text_wrappers(item)

    def test_trace_preserves_arguments_results_and_sources_without_replay(self):
        before = self.fingerprint()
        out, data = self.run_cli("trace", "--conversation", CID)
        self.assertEqual([x["step_index"] for x in data["entries"]], [0, 1, 2, 3])
        encoded = data["entries"][1]["tool_calls"][0]["args"]
        self.assertEqual(encoded["format"], "json")
        self.assertEqual(json.loads(encoded["text"]), self.args)
        self.assertIn("SAVED_RESULT", data["entries"][2]["content"]["text"])
        self.assertEqual(data["entries"][2]["status"], "RUNNING")
        self.assertFalse(data["source_fallback"])
        self.assertEqual(Path(data["source_file"]), self.full)
        self.assertNotIn("SHORT_RESULT", out)
        self.assertNotIn("UNRELATED_TRACE_SECRET", out)
        self.assertNotIn("仅保存的思路", out)
        self.assertEqual(data["coverage"]["tool_result_links"], "not_inferred")
        self.assertFalse(data["coverage"]["complete_history"])
        self.assertFalse(self.command_marker.exists())
        self.assertEqual(before, self.fingerprint())

    def test_thinking_is_explicit_and_fields_and_steps_limit_output(self):
        out, data = self.run_cli("trace", "--conversation", CID, "--start-step", "1", "--limit", "1", "--fields", "thinking")
        self.assertEqual(data["page"]["returned_steps"], 1)
        self.assertEqual(data["page"]["next_start_step"], 2)
        self.assertEqual(data["entries"][0]["thinking"]["text"], self.rows[1]["thinking"])
        self.assertTrue(data["coverage"]["saved_thinking_included"])
        self.assertNotIn("SAVED_COMMAND", out)
        self.assertNotIn("SAVED_RESULT", out)
        self.assertNotIn("FINAL_SAVED_RESPONSE", out)

    def test_global_character_budget_and_last_page(self):
        _, data = self.run_cli("trace", "--conversation", CID, "--fields", "content,tool_calls,thinking,error", "--max-chars", "30")
        self.assertTrue(data["wrapper_truncated"])
        self.assertTrue(data["truncated"])
        self.assertLessEqual(sum(len(x["text"]) for x in self.text_wrappers(data)), 30)
        _, final = self.run_cli("trace", "--conversation", CID, "--start-step", "3", "--limit", "1")
        self.assertIsNone(final["page"]["next_start_step"])
        self.assertEqual([x["step_index"] for x in final["entries"]], [3])

    def test_fallback_preserves_source_truncation(self):
        self.full.unlink()
        _, data = self.run_cli("trace", "--conversation", CID, "--start-step", "2", "--limit", "1")
        self.assertTrue(data["source_fallback"])
        self.assertEqual(Path(data["source_file"]), self.standard)
        self.assertTrue(data["source_truncated"])
        self.assertFalse(data["wrapper_truncated"])
        self.assertEqual(data["entries"][0]["source_truncated_fields"], ["content"])

    def test_corrupt_full_does_not_silently_use_standard(self):
        self.full.write_text("{broken json\n", encoding="utf-8")
        out, _ = self.run_cli("trace", "--conversation", CID, success=False)
        self.assertNotIn("SHORT_RESULT", out)

    def test_escaped_invalid_unicode_returns_error_without_partial_content(self):
        rows = copy.deepcopy(self.rows)
        rows[2]["content"] = "SAVED_RESULT\ud800"
        self.full.write_text("".join(json.dumps(row, ensure_ascii=True) + "\n" for row in rows), encoding="utf-8")
        out, data = self.run_cli("trace", "--conversation", CID, success=False)
        self.assertIn("UTF-8", data["error"])
        self.assertNotIn("SAVED_RESULT", out)
        self.assertNotIn("SAVED_COMMAND", out)

    def test_absent_logs_fail_without_creating_them(self):
        self.full.unlink()
        self.standard.unlink()
        before = self.fingerprint()
        self.run_cli("trace", "--conversation", CID, success=False)
        self.assertEqual(before, self.fingerprint())

    def test_missing_duplicate_reordered_and_wrongly_typed_rows_fail(self):
        malformed = [self.rows[:-1], self.rows + [self.rows[-1]],
                     [self.rows[1], self.rows[0], *self.rows[2:]],
                     [dict(self.rows[0], step_index=True), *self.rows[1:]],
                     [self.rows[0], dict(self.rows[1], tool_calls=[{"name": "run_command", "args": "not an object"}]), *self.rows[2:]]]
        for rows in malformed:
            with self.subTest(rows=rows):
                self.write_rows(self.full, rows)
                out, _ = self.run_cli("trace", "--conversation", CID, success=False)
                self.assertNotIn("SAVED_COMMAND", out)

    def test_new_entries_do_not_depend_on_search_index(self):
        self.change("DROP TABLE conversations_fts")
        self.run_cli("trace", "--conversation", CID)
        self.run_cli("output", "--conversation", CID, "--step", "2")

    def test_active_session_and_stale_summary_block_both_entries(self):
        for field, value, original in [("status", "CASCADE_RUN_STATUS_RUNNING", "CASCADE_RUN_STATUS_IDLE"),
                                       ("not_fully_idle", 1, 0), ("killed", 1, 0), ("step_count", 5, 4)]:
            with self.subTest(field=field):
                self.change(f"UPDATE conversation_summaries SET {field}=? WHERE conversation_id=?", (value, CID))
                self.run_cli("trace", "--conversation", CID, success=False)
                self.run_cli("output", "--conversation", CID, "--step", "2", success=False)
                self.change(f"UPDATE conversation_summaries SET {field}=? WHERE conversation_id=?", (original, CID))

    def test_output_uses_character_offsets_and_retains_source(self):
        before = self.fingerprint()
        _, data = self.run_cli("output", "--conversation", CID, "--step", "2", "--offset", "2", "--max-chars", "5")
        self.assertEqual(data["output"]["text"], self.output_text[2:7])
        self.assertEqual(data["page"]["next_offset"], 7)
        self.assertEqual(Path(data["source_file"]), self.output)
        self.assertTrue(data["truncated"])
        _, last = self.run_cli("output", "--conversation", CID, "--step", "2", "--offset", str(len(self.output_text) - 1))
        self.assertEqual(last["output"]["text"], self.output_text[-1:])
        self.assertIsNone(last["page"]["next_offset"])
        self.assertEqual(before, self.fingerprint())

    def test_output_does_not_follow_content_paths_and_rejects_symlinks(self):
        outside = self.root / "unrelated-output.txt"
        outside.write_text("UNRELATED_OUTPUT_SECRET", encoding="utf-8")
        self.rows[2]["content"] = str(outside)
        self.write_rows(self.full, self.rows)
        self.output.unlink()
        out, _ = self.run_cli("output", "--conversation", CID, "--step", "2", success=False)
        self.assertNotIn("UNRELATED_OUTPUT_SECRET", out)
        self.output.symlink_to(outside)
        self.run_cli("output", "--conversation", CID, "--step", "2", success=False)

    def test_trace_symlink_and_invalid_selection_fail(self):
        original = self.full.with_suffix(".original")
        self.full.rename(original)
        self.full.symlink_to(original)
        self.run_cli("trace", "--conversation", CID, success=False)
        self.full.unlink()
        self.full.write_bytes(original.read_bytes())
        for args in [("--fields", "arbitrary"), ("--start-step", "4"), ("--limit", "101")]:
            with self.subTest(args=args):
                self.run_cli("trace", "--conversation", CID, *args, success=False)
        self.run_cli("output", "--conversation", CID, "--step", "../../bad", success=False)
        self.run_cli("output", "--conversation", CID, "--step", "4", success=False)

    def test_source_mutation_and_sidecar_emit_no_partial_results(self):
        original = base.READER.Snapshot.verify
        for kind, command, path in [("replace", ["trace", "--conversation", CID], self.full),
                                    ("sidecar", ["trace", "--conversation", CID], self.full),
                                    ("replace", ["output", "--conversation", CID, "--step", "2"], self.output)]:
            with self.subTest(kind=kind, command=command):
                saved = path.read_bytes()
                changed = False

                def mutate_then_verify(snapshot):
                    nonlocal changed
                    if snapshot.source == path and not changed:
                        changed = True
                        if kind == "replace":
                            replacement = path.with_suffix(".replacement")
                            replacement.write_bytes(saved)
                            replacement.replace(path)
                        else:
                            Path(str(path) + "-wal").touch()
                    return original(snapshot)

                output = io.StringIO()
                with mock.patch.object(base.READER.Snapshot, "verify", mutate_then_verify), redirect_stdout(output):
                    result = base.READER.main(["--app-data-dir", str(self.root), *command])
                self.assertTrue(changed)
                self.assertEqual(result, 1)
                self.assertEqual(json.loads(output.getvalue())["status"], "ERROR")
                self.assertNotIn("SAVED_COMMAND", output.getvalue())
                self.assertNotIn("工具输出", output.getvalue())
                Path(str(path) + "-wal").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
