"""Observable validation behavior for bounded delivery reports."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from deliverables import PROFILES, instructions_for, schema_for, validate_delivery


def report(profile="review"):
    return {
        "task_type": profile,
        "outcome": "complete",
        "summary": "Reviewed the supplied formula and its implementation.",
        "scope": "Only fixture.py and the approved Eout = eta * Ein formula.",
        "findings": [{"issue": "Implementation divides by eta.",
                      "location": "fixture.py:2", "evidence": "The return expression is Ein / eta.",
                      "recommendation": "Multiply by eta as the approved formula requires."}],
        "checks": [{"name": "Static formula comparison", "result": "passed",
                    "evidence": "Compared the return expression against the supplied formula."}],
        "artifacts": [],
        "limitations": [],
    }


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="agy-delivery-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.workdir = self.base / "project"
        self.workdir.mkdir()
        self.output = self.workdir / "review.txt"
        self.output.write_text("Observed result\n", encoding="utf-8")

    def validate(self, value, profile="review", roots=None, expected=()):
        return validate_delivery(profile, value, self.workdir,
                                 [self.workdir] if roots is None else roots, list(expected))

    def with_artifact(self, path="review.txt"):
        value = report()
        value["artifacts"] = [{"path": path, "description": "The written review."}]
        return value

    def test_valid_presets_are_independent_and_accept_text_only_results(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                self.assertEqual([], self.validate(report(profile), profile))
                schema = schema_for(profile)
                self.assertEqual([profile], schema["properties"]["task_type"]["enum"])
                schema["properties"]["task_type"]["enum"].append("changed")
                self.assertEqual([profile], schema_for(profile)["properties"]["task_type"]["enum"])
                self.assertTrue(instructions_for(profile))

    def test_empty_findings_and_not_run_with_reason_are_valid(self):
        value = report("code")
        value["findings"] = []
        value["summary"] = "No changes needed; implementation matches the requested behavior."
        value["checks"] = [{"name": "Large solver run", "result": "not_run",
                            "evidence": "The task permits static inspection only."}]
        self.assertEqual([], self.validate(value, "code"))

    def test_missing_evidence_is_rejected(self):
        value = report()
        del value["findings"][0]["evidence"]
        self.assertIn("delivery.findings[0] is missing: evidence.", self.validate(value))

    def test_blank_text_and_unsupported_fields_are_rejected(self):
        value = report()
        value["checks"][0]["evidence"] = " \n\t"
        value["arbitrary_commands"] = ["touch injected"]
        issues = self.validate(value)
        self.assertTrue(any("evidence must be a nonempty string" in issue for issue in issues))
        self.assertTrue(any("unsupported fields" in issue for issue in issues))

    def test_malformed_types_do_not_raise(self):
        mutations = [None, [], "report", 1, True]
        for value in mutations:
            with self.subTest(value=value):
                self.assertTrue(self.validate(value))
        for field, bad in [("summary", False), ("scope", {}), ("findings", {}),
                           ("checks", [None]), ("artifacts", "review.txt"),
                           ("limitations", [42]), ("outcome", [])]:
            value = report()
            value[field] = bad
            with self.subTest(field=field):
                self.assertTrue(self.validate(value))

    def test_check_result_and_nonempty_checks_are_required(self):
        value = report()
        value["checks"][0]["result"] = "maybe"
        self.assertTrue(any("result must be" in issue for issue in self.validate(value)))
        value["checks"] = []
        self.assertTrue(any("at least one check" in issue for issue in self.validate(value)))

    def test_incomplete_outcomes_fail_even_with_valid_report(self):
        for outcome in ("partial", "blocked"):
            value = report()
            value["outcome"] = outcome
            self.assertTrue(any("not complete" in issue for issue in self.validate(value)))

    def test_profile_mismatch_is_rejected(self):
        self.assertTrue(any("task_type" in issue for issue in self.validate(report("code"))))

    def test_existing_artifact_and_expected_file_pass(self):
        self.assertEqual([], self.validate(self.with_artifact(), expected=[self.output]))

    def test_expected_artifact_must_be_reported(self):
        issues = self.validate(report(), expected=[self.output])
        self.assertTrue(any("not listed" in issue for issue in issues))

    def test_missing_or_directory_artifacts_are_rejected(self):
        for path in ("missing.txt", "."):
            with self.subTest(path=path):
                self.assertTrue(self.validate(self.with_artifact(path)))
        self.assertTrue(self.validate(report(), expected=[self.workdir / "missing.txt"]))

    def test_traversal_and_prefix_sibling_are_rejected(self):
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        sibling = self.base / "project-extra"
        sibling.mkdir()
        sibling_file = sibling / "output.txt"
        sibling_file.write_text("sibling", encoding="utf-8")
        for path in ("../outside.txt", str(sibling_file)):
            with self.subTest(path=path):
                self.assertTrue(any("outside the allowed" in issue
                                    for issue in self.validate(self.with_artifact(path))))

    def test_symlink_escape_is_rejected_and_internal_link_is_allowed(self):
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (self.workdir / "escape.txt").symlink_to(outside)
        (self.workdir / "alias.txt").symlink_to(self.output)
        self.assertTrue(any("outside the allowed" in issue
                            for issue in self.validate(self.with_artifact("escape.txt"))))
        self.assertEqual([], self.validate(self.with_artifact("alias.txt"), expected=[self.output]))

    def test_explicit_external_root_permits_its_files_only(self):
        external = self.base / "allowed"
        external.mkdir()
        output = external / "result.txt"
        output.write_text("result", encoding="utf-8")
        self.assertEqual([], self.validate(self.with_artifact(str(output)), roots=[external], expected=[output]))
        self.assertTrue(self.validate(self.with_artifact(), roots=[external]))

    def test_replaced_artifact_root_does_not_authorize_symlink_target(self):
        root = self.workdir / "out"
        root.mkdir()
        authorized = root.resolve(strict=True)
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "result.txt").write_text("outside result", encoding="utf-8")
        root.rename(self.workdir / "out-before")
        root.symlink_to(outside, target_is_directory=True)
        issues = self.validate(self.with_artifact("out/result.txt"), roots=[authorized])
        self.assertTrue(any("artifact root no longer resolves" in issue for issue in issues))

    def test_replaced_parent_does_not_reauthorize_nested_artifact_root(self):
        parent = self.workdir / "results"
        root = parent / "out"
        root.mkdir(parents=True)
        authorized = root.resolve(strict=True)
        outside = self.base / "outside"
        (outside / "out").mkdir(parents=True)
        (outside / "out" / "result.txt").write_text("outside result", encoding="utf-8")
        parent.rename(self.workdir / "results-before")
        parent.symlink_to(outside, target_is_directory=True)
        issues = self.validate(self.with_artifact("results/out/result.txt"), roots=[authorized])
        self.assertTrue(any("artifact root no longer resolves" in issue for issue in issues))

    def test_replaced_workdir_does_not_switch_to_new_directory(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "review.txt").write_text("outside review", encoding="utf-8")
        self.workdir.rename(self.base / "project-before")
        self.workdir.symlink_to(outside, target_is_directory=True)
        issues = self.validate(self.with_artifact())
        self.assertTrue(any("workdir no longer resolves" in issue for issue in issues))

    def test_scope_requires_prerun_canonical_absolute_paths(self):
        issues = self.validate(self.with_artifact(), roots=[Path(".")])
        self.assertTrue(any("canonical absolute path" in issue for issue in issues))

    def test_nul_path_and_symlink_loop_are_diagnostics(self):
        self.assertTrue(self.validate(self.with_artifact("bad\0path")))
        (self.workdir / "loop").symlink_to(self.workdir / "loop")
        self.assertTrue(self.validate(self.with_artifact("loop")))

    def test_validation_does_not_execute_check_commands_or_modify_report(self):
        value = report()
        value["checks"][0]["name"] = "touch " + str(self.workdir / "must-not-exist")
        before = copy.deepcopy(value)
        self.assertEqual([], self.validate(value))
        self.assertEqual(before, value)
        self.assertFalse((self.workdir / "must-not-exist").exists())

    def test_unknown_profile_is_rejected(self):
        for function in (schema_for, instructions_for):
            with self.assertRaises(ValueError):
                function("unknown")
        with self.assertRaises(ValueError):
            self.validate(report(), "unknown")


if __name__ == "__main__":
    unittest.main()
