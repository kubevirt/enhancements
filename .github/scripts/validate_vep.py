#!/usr/bin/env python3
"""Validate VEP front matter format (VEP-282 Phase 1).

Reads changed veps/**/vep.md files between BASE_SHA and HEAD_SHA using git,
validates YAML front matter structure and field formats, and exits non-zero
if any file has errors. Pre-existing VEPs without front matter warn only to
support incremental migration (WI-7).
"""
import datetime
import os
import re
import subprocess
import sys

from front_matter import extract_front_matter, is_meta_vep, is_template

VALID_STATUSES = (
    "implementable",
    "implemented",
    "deferred",
    "rejected",
    "withdrawn",
    "replaced",
)
VALID_SIGS = frozenset(
    {
        "sig-buildsystem",
        "sig-compute",
        "sig-control-plane",
        "sig-network",
        "sig-observability",
        "sig-release",
        "sig-storage",
    }
)
META_SIG = "meta"
VALID_STAGES = ("alpha", "beta", "ga", "deprecated")
MILESTONE_RE = re.compile(r"^v[0-9]+\.[0-9]+$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

REQUIRED_FIELDS = (
    "title",
    "vep-number",
    "creation-date",
    "status",
    "authors",
    "owning-sig",
    "reviewers",
    "approvers",
)
LIST_FIELDS = (
    "authors",
    "reviewers",
    "approvers",
    "participating-sigs",
    "replaces",
    "superseded-by",
)


def _is_valid_date(value):
    if isinstance(value, datetime.datetime):
        return False
    if isinstance(value, datetime.date):
        return True
    if not isinstance(value, str) or not DATE_RE.match(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_valid_milestone(value):
    return isinstance(value, str) and bool(MILESTONE_RE.match(value))


def validate_file(path, head_fm):
    """Returns a list of format errors for one file's parsed front matter."""
    errors = []

    if head_fm == "invalid-yaml":
        return ["front matter block must be a valid YAML mapping"]

    for field in REQUIRED_FIELDS:
        if field not in head_fm or head_fm[field] in (None, "", []):
            errors.append(f"missing required field `{field}`")

    for field in LIST_FIELDS:
        if field in head_fm and not isinstance(head_fm[field], list):
            if field in REQUIRED_FIELDS and head_fm[field] in (None, ""):
                continue
            errors.append(f"`{field}` must be a YAML list (use `[]` when empty)")

    if "feature-gate" not in head_fm or not isinstance(head_fm["feature-gate"], str):
        errors.append(
            "missing or invalid `feature-gate` (must be a string; use `\"\"` for "
            "meta-VEPs or documented opt-out)"
        )

    vep_number = head_fm.get("vep-number")
    if vep_number not in (None, ""):
        if isinstance(vep_number, bool) or not isinstance(vep_number, int) or vep_number <= 0:
            errors.append(f"`vep-number: {vep_number}` must be a positive integer")

    creation_date = head_fm.get("creation-date")
    if creation_date not in (None, "") and not _is_valid_date(creation_date):
        errors.append(
            f"`creation-date: {creation_date}` must be a valid YYYY-MM-DD date"
        )

    status = head_fm.get("status")
    if status not in (None, "") and status not in VALID_STATUSES:
        errors.append(f"`status: {status}` is not one of {list(VALID_STATUSES)}")

    owning_sig = head_fm.get("owning-sig")
    if owning_sig not in (None, ""):
        allowed_sigs = VALID_SIGS | {META_SIG} if is_meta_vep(path) else VALID_SIGS
        if owning_sig not in allowed_sigs:
            errors.append(
                f"`owning-sig: {owning_sig}` is not one of {sorted(allowed_sigs)}"
            )

    if "stage" in head_fm and head_fm["stage"] is not None:
        if head_fm["stage"] not in VALID_STAGES:
            errors.append(
                f"`stage: {head_fm['stage']}` is not one of {list(VALID_STAGES)}"
            )

    if "latest-milestone" in head_fm and head_fm["latest-milestone"] is not None:
        if not _is_valid_milestone(head_fm["latest-milestone"]):
            errors.append(
                f"`latest-milestone: {head_fm['latest-milestone']}` must match v<major>.<minor>"
            )

    if "milestone" in head_fm and head_fm["milestone"] is not None:
        milestone = head_fm["milestone"]
        if not isinstance(milestone, dict):
            errors.append("`milestone` must be a YAML mapping of stage to version")
        else:
            for stage_key, ver in milestone.items():
                if stage_key not in VALID_STAGES:
                    errors.append(
                        f"`milestone.{stage_key}` is not a valid stage ({list(VALID_STAGES)})"
                    )
                elif not _is_valid_milestone(ver):
                    errors.append(
                        f"`milestone.{stage_key}: {ver}` must match v<major>.<minor>"
                    )

    return errors


def evaluate_file(path, head_text, base_text):
    """Returns (status, messages) with status in {'ok', 'warn', 'error'}."""
    if is_template(path):
        return "ok", []

    head_fm = extract_front_matter(head_text)
    base_fm = extract_front_matter(base_text)

    if head_fm is None:
        if isinstance(base_fm, dict):
            return "error", ["Front matter block was removed."]
        if base_text is None:
            return "error", [
                "New VEP files must include the front matter block. "
                "See veps/NNNN-vep-template/vep.md."
            ]
        return "warn", [
            "No front matter block found; skipping validation "
            "(pre-existing VEP, not yet migrated)."
        ]

    errors = validate_file(path, head_fm)
    if errors:
        return "error", errors
    return "ok", []


def parse_git_diff_z(raw):
    """Parses `git diff --name-status --diff-filter=ACMR -M -z` output.

    Returns a list of (head_path, base_path_or_none) for changed veps/**/vep.md files.
    """
    tokens = [t for t in raw.split("\x00") if t]
    entries = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if status.startswith(("R", "C")):
            old_path, new_path = tokens[i + 1], tokens[i + 2]
            i += 3
        else:
            new_path = tokens[i + 1]
            old_path = None if status == "A" else new_path
            i += 2
        if new_path.startswith("veps/") and new_path.endswith("/vep.md"):
            entries.append((new_path, old_path))
    return entries


def changed_vep_files(base_sha, head_sha):
    result = subprocess.run(
        [
            "git",
            "diff",
            "--name-status",
            "--diff-filter=ACMR",
            "-M",
            "-z",
            base_sha,
            head_sha,
            "--",
            "veps/",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse_git_diff_z(result.stdout)


def read_head(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_git_blob(sha, path):
    if path is None:
        return None
    result = subprocess.run(
        ["git", "show", f"{sha}:{path}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def main():
    base_sha = os.environ["BASE_SHA"]
    head_sha = os.environ["HEAD_SHA"]
    files = changed_vep_files(base_sha, head_sha)

    if not files:
        print("No veps/**/vep.md files changed; nothing to validate.")
        return

    summary_lines = ["# VEP front matter validation (Phase 1 — format)", ""]
    had_error = False
    icons = {"ok": "✅", "warn": "⚠️", "error": "❌"}

    for head_path, base_path in files:
        head_text = read_head(head_path)
        base_text = read_git_blob(base_sha, base_path)
        status, messages = evaluate_file(head_path, head_text, base_text)

        summary_lines.append(f"## {icons[status]} {head_path}")
        for msg in messages:
            summary_lines.append(f"- {msg}")
            if status == "error":
                print(f"::error file={head_path}::{msg}")
            elif status == "warn":
                print(f"::warning file={head_path}::{msg}")
        if status == "error":
            had_error = True

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write("\n".join(summary_lines) + "\n")

    if had_error:
        sys.exit(1)

    print("VEP front matter format validation passed.")


if __name__ == "__main__":
    main()
