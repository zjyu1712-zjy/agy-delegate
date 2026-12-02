"""Black-box delivery/stream checks, using a local fake agy only."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from stream_runner import run_stream


FAKE = r'''
import json, os, pathlib, sys, time
args = sys.argv[1:]
scenario = os.environ.get('AGY_SCENARIO', 'success')
pathlib.Path(os.environ['AGY_CAPTURE']).write_text(json.dumps(args))
if '--conversation' in args:
    cid = args[args.index('--conversation') + 1]
else:
    cid = 'test-conversation'
payload = {'status':'SUCCESS', 'conversation_id':cid, 'response':'final-response',
           'usage':{'total_tokens':7}, 'duration_seconds':0.1}
if '--json-schema' in args:
    schema = json.loads(args[args.index('--json-schema') + 1])
    profile = schema.get('properties', {}).get('task_type', {}).get('enum', ['review'])[0]
    report = {'task_type':profile, 'outcome':'complete', 'summary':'Static check completed.',
              'scope':'The supplied fixture only.', 'findings':[],
              'checks':[{'name':'Static check','result':'passed','evidence':'Observed fixture contents.'}],
              'artifacts':[], 'limitations':[]}
    if scenario == 'missing-evidence':
        report['checks'][0]['evidence'] = ' '
    elif scenario == 'partial':
        report['outcome'] = 'partial'
    elif scenario == 'artifact':
        pathlib.Path('output.txt').write_text('fixture output')
        report['artifacts'] = [{'path':'output.txt', 'description':'Requested output.'}]
    payload['structured_output'] = report
if args[args.index('--output-format') + 1] == 'json':
    print(json.dumps(payload))
    sys.exit(0)
def emit(value):
    print(json.dumps(value), flush=True)
emit({'event':'init','conversation_id':cid,'init':{}})
print('fake soft-deny: permission diagnostic', file=sys.stderr, flush=True)
if scenario == 'wait':
    pathlib.Path(os.environ['AGY_PID']).write_text(str(os.getpid()))
    time.sleep(60)
if scenario == 'bad-json':
    print('{broken secret-marker', flush=True)
    sys.exit(0)
if scenario == 'no-result':
    sys.exit(0)
if scenario == 'mismatch':
    payload['conversation_id'] = 'another-task'
if scenario == 'write-protected':
    pathlib.Path('protected.txt').write_text('changed')
for _ in range(80):
    emit({'event':'step_update','step_update':{'conversation_id':cid,'step_index':1,
          'state':'ACTIVE','step_type':'agent_response','text_delta':'secret-delta'}})
emit({'event':'future-event','data':'secret-future'})
emit({'event':'step_update','step_update':{'conversation_id':cid,'step_index':2,
      'state':'DONE','step_type':'tool','tool_name':'view_file',
      'tool_info':{'parameters':{'secret':'secret-tool'},'output':'secret-output'}}})
emit({'event':'result','result':payload})
if scenario == 'duplicate':
    emit({'event':'result','result':payload})
sys.exit(7 if scenario == 'nonzero' else 0)
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="agy-runner-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.workdir = self.root / "project"
        self.workdir.mkdir()
        binary = self.root / "bin"
        binary.mkdir()
        self.fake = binary / "agy"
        self.fake.write_text("#!" + sys.executable + "\n" + FAKE)
        self.fake.chmod(0o755)
        self.capture = self.root / "argv.json"
        self.pidfile = self.root / "pid"
        self.records = self.root / "records"
        self.env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ.get("PATH", ""),
                        AGY_CAPTURE=str(self.capture), AGY_PID=str(self.pidfile))

    def command(self, extra=()):
        return [sys.executable, str(SCRIPTS / "run_agy.py"), "--workdir", str(self.workdir),
                "--prompt", "A bounded read-only test; do not modify files.", *extra]

    def invoke(self, extra=(), scenario="success"):
        return subprocess.run(self.command(extra), env=dict(self.env, AGY_SCENARIO=scenario),
                              capture_output=True, text=True, timeout=8)

    def named(self, resume=False):
        return ["--resume-task" if resume else "--task", "test-task", "--records-dir", str(self.records)] + (
            [] if resume else ["--task-summary", "A bounded fixture check"])

    def record(self):
        paths = list(self.records.rglob("*.json"))
        return json.loads(paths[0].read_text()) if len(paths) == 1 else None

    def test_stream_keeps_stdout_contract_and_does_not_echo_event_contents(self):
        result = self.invoke(["--progress"])
        self.assertEqual(0, result.returncode, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual({"status", "conversation_id", "response", "structured_output", "usage", "duration_seconds", "error"}, set(payload))
        self.assertEqual("final-response", payload["response"])
        self.assertIn("soft-deny", result.stderr)
        self.assertNotIn("secret-", result.stderr + result.stdout)
        self.assertLess(len(result.stderr.splitlines()), 10)
        self.assertFalse(self.records.exists())

    def test_stream_requires_final_result_and_preserves_early_id(self):
        for scenario in ("no-result", "bad-json", "duplicate", "mismatch"):
            with self.subTest(scenario=scenario):
                result = self.invoke(["--progress"], scenario)
                self.assertNotEqual(0, result.returncode)
                payload = json.loads(result.stdout)
                self.assertEqual("test-conversation", payload["conversation_id"])
                self.assertNotEqual("SUCCESS", payload["status"])
                self.assertNotIn("secret-marker", result.stderr)

    def test_nonzero_cli_is_failure_even_with_success_result(self):
        result = self.invoke(["--progress"], "nonzero")
        self.assertEqual(7, result.returncode)
        self.assertTrue(json.loads(result.stdout)["error"])

    def test_init_checkpoint_survives_interrupt_and_can_resume(self):
        process = subprocess.Popen(self.command(["--progress", *self.named()]),
                                   env=dict(self.env, AGY_SCENARIO="wait"),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            saved = self.record()
            if saved and saved["conversation_id"] and self.pidfile.exists():
                break
            time.sleep(.02)
        self.assertIsNone(process.poll())
        self.assertEqual("test-conversation", saved["conversation_id"])
        self.assertEqual("RUNNING", saved["cli_status"])
        self.assertNotIn("response", saved)
        self.assertEqual("pending", saved["review_status"])
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(130, process.returncode, stderr)
        self.assertEqual("test-conversation", json.loads(stdout)["conversation_id"])
        self.assertEqual("INTERRUPTED", self.record()["cli_status"])
        with self.assertRaises(ProcessLookupError):
            os.kill(int(self.pidfile.read_text()), 0)
        result = self.invoke(["--progress", *self.named(resume=True)])
        self.assertEqual(0, result.returncode, result.stderr)
        argv = json.loads(self.capture.read_text())
        self.assertEqual("test-conversation", argv[argv.index("--conversation") + 1])
        self.assertEqual("pending", self.record()["review_status"])
        self.assertEqual(2, len(list(self.records.rglob("*.*"))))

    def test_timeout_is_bounded_and_keeps_known_id(self):
        # Exercise the runner deadline directly without waiting the CLI's 30s grace.
        old_env = dict(os.environ)
        try:
            os.environ.update(self.env, AGY_SCENARIO="wait")
            ids = []
            payload, reason, code = run_stream([str(self.fake), "--output-format", "stream-json"],
                                              self.workdir, 2, on_conversation=ids.append)
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        self.assertEqual(124, code)
        self.assertEqual(["test-conversation"], ids)
        self.assertEqual("test-conversation", payload["conversation_id"])
        self.assertIn("timeout", reason)

    def test_sigint_returns_known_id_and_releases_task_lock(self):
        process = subprocess.Popen(self.command(["--progress", *self.named()]),
                                   env=dict(self.env, AGY_SCENARIO="wait"),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            saved = self.record()
            if saved and saved["conversation_id"] and self.pidfile.exists():
                break
            time.sleep(.02)
        self.assertTrue(saved and saved["conversation_id"])
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(130, process.returncode, stderr)
        self.assertEqual("test-conversation", json.loads(stdout)["conversation_id"])
        result = self.invoke(["--progress", *self.named(resume=True)])
        self.assertEqual(0, result.returncode, result.stderr)

    def test_delivery_passes_both_transports_and_keeps_review_pending(self):
        for progress in ([], ["--progress"]):
            result = self.invoke([*progress, "--deliverable", "review"])
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("review", json.loads(result.stdout)["structured_output"]["task_type"])
            self.assertIn("substantive review pending", result.stderr)
        result = self.invoke(["--progress", "--deliverable", "model-check", *self.named()])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("pending", self.record()["review_status"])

    def test_delivery_failures_are_nonzero_despite_cli_success(self):
        for scenario in ("missing-evidence", "partial"):
            result = self.invoke(["--progress", "--deliverable", "review"], scenario)
            self.assertNotEqual(0, result.returncode)
            payload = json.loads(result.stdout)
            self.assertEqual("SUCCESS", payload["status"])
            self.assertIn("Delivery", json.dumps(payload["error"]))

    def test_expected_artifact_is_checked_and_missing_output_is_failure(self):
        extra = ["--deliverable", "code", "--expect-artifact", "output.txt"]
        result = self.invoke(extra, "artifact")
        self.assertEqual(0, result.returncode, result.stderr)
        result = self.invoke(extra)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("not listed", result.stderr)

    def test_bad_options_fail_before_invoking_agy(self):
        cases = [["--artifact-root", str(self.workdir)],
                 ["--deliverable", "review", "--json-schema", "{}"],
                 ["--deliverable", "review", "--expect-artifact", "../outside.txt"],
                 ["--deliverable", "review", "--artifact-root", "missing-dir"]]
        for extra in cases:
            with self.subTest(extra=extra):
                result = self.invoke(extra)
                self.assertEqual(2, result.returncode)
                self.assertFalse(self.capture.exists())

    def test_stream_does_not_bypass_protected_file_detection(self):
        (self.workdir / "protected.txt").write_text("original")
        result = self.invoke(["--progress", "--protect-file", "protected.txt"], "write-protected")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Protected file changed", result.stderr)
        self.assertEqual("changed", (self.workdir / "protected.txt").read_text())


if __name__ == "__main__":
    unittest.main()
