"""Small, fixed delivery contracts; validate metadata and explicitly listed files."""

from pathlib import Path


PROFILES = ("review", "code", "model-check")
_PROFILE_SCOPE = {
    "review": "Inspect the requested material and report actual findings with locations and evidence, not merely a review plan.",
    "code": "Report the authorized implementation, affected files, and checks actually performed. If no change was necessary, explain why in the summary.",
    "model-check": "Check the supplied model, formulas, constraints, units, and implementation within the approved scope. Do not replace assumptions or run unapproved calculations.",
}
_FIELDS = {
    "task_type", "outcome", "summary", "scope", "findings", "checks",
    "artifacts", "limitations",
}


def _profile(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown delivery profile: " + str(profile))
    return profile


def _string(description):
    return {"type": "string", "minLength": 1, "description": description}


def _object_schema(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def schema_for(profile):
    """Return a fresh JSON schema for one supported delivery profile."""
    _profile(profile)
    finding = _object_schema({
        "issue": _string("The concrete issue or discrepancy found."),
        "location": _string("File and line, section, equation, or another precise source location."),
        "evidence": _string("Observed evidence or reproduction supporting the finding; do not invent it."),
        "recommendation": _string("A correction or a focused next verification step."),
    })
    check = _object_schema({
        "name": _string("The verification actually considered or performed."),
        "result": {"type": "string", "enum": ["passed", "failed", "not_run"]},
        "evidence": _string("Observed result; for not_run, explain the specific limitation or permission boundary."),
    })
    artifact = _object_schema({
        "path": _string("An existing regular output file, absolute or relative to the task workdir."),
        "description": _string("What this output file delivers; do not list unchanged inputs as outputs."),
    })
    schema = _object_schema({
        "task_type": {"type": "string", "enum": [profile]},
        "outcome": {"type": "string", "enum": ["complete", "partial", "blocked"],
                    "description": "Whether the requested task was completed; do not equate producing a response with completion."},
        "summary": _string("Concise result of the task, including why no changes were needed when applicable."),
        "scope": _string(_PROFILE_SCOPE[profile]),
        "findings": {"type": "array", "items": finding,
                     "description": "Actual findings; use an empty array if none were found within the stated scope."},
        "checks": {"type": "array", "items": check, "minItems": 1},
        "artifacts": {"type": "array", "items": artifact,
                      "description": "Actual output files only. An empty array is valid for a text-only review or a justified no-change result."},
        "limitations": {"type": "array", "items": _string("A real unresolved or unverified item."),
                        "description": "Use an empty array when there are no material unresolved items; do not invent caveats."},
    })
    schema["description"] = "Delivery report for a bounded Antigravity task. " + _PROFILE_SCOPE[profile]
    return schema


def instructions_for(profile):
    """Instructions appended to the task when a delivery preset is selected."""
    _profile(profile)
    return (
        "Return the requested delivery report in structured_output using the supplied JSON schema. "
        + _PROFILE_SCOPE[profile]
        + " State the work actually completed, with concrete evidence and precise locations. "
        "Use outcome=partial or blocked if the requested work remains incomplete. "
        "List only actual output files as artifacts. Do not create files just to populate the report. "
        "For a check that was not run, use result=not_run and explain why; never claim an unperformed test passed. "
        "The report does not authorize additional edits, commands, dependencies, or computation."
    )


def _object(value, fields, label, issues):
    if not isinstance(value, dict):
        issues.append(label + " must be an object.")
        return False
    missing = fields - value.keys()
    extra = value.keys() - fields
    if missing:
        issues.append(label + " is missing: " + ", ".join(sorted(missing)) + ".")
    if extra:
        issues.append(label + " has unsupported fields: " + ", ".join(sorted(map(str, extra))) + ".")
    return True


def _text(value, label, issues):
    if not isinstance(value, str) or not value.strip():
        issues.append(label + " must be a nonempty string.")
        return False
    return True


def _within(path, roots):
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            pass
    return False


def _authorized_directory(value, label):
    """Keep the caller's pre-run canonical path; never authorize a new target."""
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(label + " must be a canonical absolute path captured before the run.")
    if path.resolve(strict=True) != path:
        raise ValueError(label + " no longer resolves to its authorized path: " + str(path))
    if not path.is_dir():
        raise ValueError(label + " is not a directory: " + str(path))
    return path


def _file(value, workdir, roots, label, issues):
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = workdir / path
        path = path.resolve(strict=True)
        if not _within(path, roots):
            raise ValueError("resolved path is outside the allowed artifact roots: " + str(path))
        if not path.is_file():
            raise ValueError("not a regular file: " + str(path))
        return path
    except (OSError, ValueError, RuntimeError) as exc:
        issues.append(label + ": " + str(exc))
        return None


def validate_delivery(profile, value, workdir, artifact_roots, expected_artifacts):
    """Return contract violations without executing checks or modifying any file.

    Only the fixed schemas above are validated. File checks establish existence
    and location, not authorship, modification, correctness, or completeness of
    the agent's claimed output. Unlisted workspace changes are not inspected.
    The caller must supply workdir and roots as canonical absolute paths captured
    before execution. Re-resolving them into new authorization targets is unsafe.
    """
    _profile(profile)
    issues = []
    if not _object(value, _FIELDS, "delivery", issues):
        return issues
    if value.get("task_type") != profile:
        issues.append("delivery.task_type must be " + profile + ".")
    outcome = value.get("outcome")
    if outcome not in ("complete", "partial", "blocked"):
        issues.append("delivery.outcome must be complete, partial, or blocked.")
    elif outcome != "complete":
        issues.append("Delivery is " + outcome + "; the delegated task is not complete.")
    for field in ("summary", "scope"):
        if field in value:
            _text(value[field], "delivery." + field, issues)

    item_fields = {
        "findings": {"issue", "location", "evidence", "recommendation"},
        "checks": {"name", "result", "evidence"},
        "artifacts": {"path", "description"},
    }
    for field, fields in item_fields.items():
        if field not in value:
            continue
        items = value[field]
        if not isinstance(items, list):
            issues.append("delivery." + field + " must be an array.")
            continue
        if field == "checks" and not items:
            issues.append("delivery.checks must contain at least one check.")
        for index, item in enumerate(items):
            label = "delivery.{}[{}]".format(field, index)
            if not _object(item, fields, label, issues):
                continue
            for name in sorted(fields):
                if name in item:
                    _text(item[name], label + "." + name, issues)
            if field == "checks" and item.get("result") not in ("passed", "failed", "not_run"):
                issues.append(label + ".result must be passed, failed, or not_run.")
    if "limitations" in value:
        if not isinstance(value["limitations"], list):
            issues.append("delivery.limitations must be an array.")
        else:
            for index, item in enumerate(value["limitations"]):
                _text(item, "delivery.limitations[{}]".format(index), issues)

    try:
        workdir = _authorized_directory(workdir, "workdir")
        roots = [_authorized_directory(root, "artifact root")
                 for root in artifact_roots or [workdir]]
    except (OSError, ValueError, RuntimeError) as exc:
        issues.append("Invalid artifact scope: " + str(exc))
        return issues

    reported = set()
    artifacts = value.get("artifacts")
    if isinstance(artifacts, list):
        for index, item in enumerate(artifacts):
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                path = _file(item["path"], workdir, roots,
                             "delivery.artifacts[{}].path".format(index), issues)
                if path is not None:
                    reported.add(path)
    for expected in expected_artifacts:
        path = _file(expected, workdir, roots, "Expected artifact", issues)
        if path is not None and path not in reported:
            issues.append("Expected artifact was not listed in delivery.artifacts: " + str(path))
    return issues
