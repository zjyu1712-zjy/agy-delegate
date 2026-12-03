"""Read-only App review tests use synthetic databases, never personal sessions."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/read_app_session.py"
CID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
SPEC = importlib.util.spec_from_file_location("read_app_session", SCRIPT)
READER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(READER)


class AppSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "conversations").mkdir()
        self.summary = self.root / "conversation_summaries.db"
        self.session = self.root / "conversations" / (CID + ".db")
        with closing(sqlite3.connect(self.summary)) as db, db:
            db.execute("""CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY, title TEXT, status TEXT,
                step_count INTEGER, not_fully_idle INTEGER, killed INTEGER,
                last_modified_time TEXT, source TEXT)""")
            db.execute("""CREATE VIRTUAL TABLE conversations_fts USING fts5 (
                conversation_id UNINDEXED, chunk_index UNINDEXED,
                chunk_first_step UNINDEXED, chunk_last_step UNINDEXED,
                user_body, agent_body)""")
            for cid in (CID, OTHER):
                db.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?)",
                           (cid, "Synthetic example", "CASCADE_RUN_STATUS_IDLE", 4,
                            0, 0, "2026-12-03 00:00:00+00:00", ""))
            for row in [
                (CID, -1, 0, 0, "", ""),
                (CID, 0, 0, 1, "要求：只读核查", "公开进度：已检查输入"),
                (CID, 1, 2, 3, "补充验收", "Final synthetic result"),
                (OTHER, 0, 0, 3, "UNRELATED_PRIVATE_MARKER", "unrelated"),
            ]:
                db.execute("INSERT INTO conversations_fts VALUES (?,?,?,?,?,?)", row)
        with closing(sqlite3.connect(self.session)) as db, db:
            db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER)")
            db.executemany("INSERT INTO steps VALUES (?,?,?)", [(i, 14 if i % 2 == 0 else 15, 3) for i in range(4)])
        (self.root / "conversations" / (OTHER + ".db")).write_bytes(self.session.read_bytes())

    def run_cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT),
                                 "--app-data-dir", str(self.root), *args],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], "SUCCESS" if success else "ERROR")
        return result.stdout, data

    def change(self, sql, params=()):
        with closing(sqlite3.connect(self.summary)) as db, db:
            db.execute(sql, params)

    def fingerprint(self):
        return {str(p.relative_to(self.root)): (p.stat().st_mode, p.stat().st_mtime_ns,
                    hashlib.sha256(p.read_bytes()).hexdigest())
                for p in self.root.rglob("*") if p.is_file()}

    def test_read_selected_chunk_and_source_unchanged(self):
        before = self.fingerprint()
        out, _ = self.run_cli("read", "--conversation", CID)
        self.assertIn("公开进度", out)
        self.assertNotIn("Final synthetic result", out)
        self.assertNotIn("UNRELATED_PRIVATE_MARKER", out)
        self.assertEqual(before, self.fingerprint())

    def test_second_chunk(self):
        out, _ = self.run_cli("read", "--conversation", CID, "--chunk-index", "1")
        self.assertIn("Final synthetic result", out)
        self.assertNotIn("公开进度", out)

    def test_truncation_is_explicit_and_bounded(self):
        _, data = self.run_cli("read", "--conversation", CID, "--max-chars", "3")
        self.assertTrue(data["truncated"])
        self.assertLessEqual(sum(len(v["text"]) for v in data["texts"].values()), 3)
        self.assertFalse(data["conversation"]["task_completion_verified"])
        self.assertFalse(data["coverage"]["hidden_reasoning"])

    def test_list_contains_metadata_only(self):
        out, _ = self.run_cli("list")
        self.assertIn(CID, out)
        self.assertNotIn("公开进度", out)
        self.assertNotIn("UNRELATED_PRIVATE_MARKER", out)

    def test_active_and_abnormal_records_refused(self):
        for field, value in [("status", "CASCADE_RUN_STATUS_RUNNING"),
                             ("status", "unknown"), ("not_fully_idle", 1), ("killed", 1),
                             ("source", "CORTEX_TRAJECTORY_SOURCE_CLI")]:
            with self.subTest(field=field, value=value):
                self.change(f"UPDATE conversation_summaries SET {field}=? WHERE conversation_id=?", (value, CID))
                out, _ = self.run_cli("read", "--conversation", CID, success=False)
                self.assertNotIn("公开进度", out)
                default = "CASCADE_RUN_STATUS_IDLE" if field == "status" else "" if field == "source" else 0
                self.change(f"UPDATE conversation_summaries SET {field}=? WHERE conversation_id=?", (default, CID))

    def test_sidecars_are_refused_even_empty(self):
        for db in (self.summary, self.session):
            for suffix in ("-wal", "-shm", "-journal"):
                with self.subTest(db=db.name, suffix=suffix):
                    sidecar = Path(str(db) + suffix)
                    sidecar.touch()
                    self.run_cli("read", "--conversation", CID, success=False)
                    sidecar.unlink()

    def test_session_symlink_refused(self):
        target = self.root / "real.db"
        self.session.rename(target)
        self.session.symlink_to(target)
        self.run_cli("read", "--conversation", CID, success=False)

    def test_stale_count_and_index_refused(self):
        self.change("UPDATE conversation_summaries SET step_count=5 WHERE conversation_id=?", (CID,))
        self.run_cli("read", "--conversation", CID, success=False)
        self.change("UPDATE conversation_summaries SET step_count=4 WHERE conversation_id=?", (CID,))
        self.change("DELETE FROM conversations_fts WHERE conversation_id=? AND chunk_index=1", (CID,))
        self.run_cli("read", "--conversation", CID, success=False)

    def test_corrupt_database_refused(self):
        self.session.write_bytes(b"not sqlite")
        self.run_cli("read", "--conversation", CID, success=False)

    def test_missing_schema_refused(self):
        self.change("DROP TABLE conversations_fts")
        self.run_cli("read", "--conversation", CID, success=False)

    def test_source_changed_during_review_emits_no_partial_content(self):
        original = READER.Snapshot.verify

        def mutate_then_verify(snapshot):
            if snapshot.source == self.summary:
                self.change("UPDATE conversation_summaries SET title='changed' WHERE conversation_id=?", (CID,))
            return original(snapshot)

        output = io.StringIO()
        with mock.patch.object(READER.Snapshot, "verify", mutate_then_verify), redirect_stdout(output):
            result = READER.main(["--app-data-dir", str(self.root), "read", "--conversation", CID])
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "ERROR")
        self.assertNotIn("公开进度", output.getvalue())

    def test_path_traversal_rejected(self):
        self.run_cli("read", "--conversation", "../../outside", success=False)

    def test_oversized_database_rejected_without_reading_content(self):
        with self.session.open("r+b") as stream:
            stream.truncate(128 * 1024 * 1024 + 1)
        _, data = self.run_cli("read", "--conversation", CID, success=False)
        self.assertIn("128 MiB", data["error"])


if __name__ == "__main__":
    unittest.main()
