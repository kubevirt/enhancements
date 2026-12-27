"""Unit tests for Phase 1 VEP front matter format validator."""
import unittest

from validate_vep import evaluate_file, parse_git_diff_z, validate_file

VALID_FM = """---
title: Example VEP
vep-number: 282
creation-date: "2026-12-27"
status: implementable
authors:
  - "@alice"
owning-sig: sig-compute
participating-sigs: []
reviewers:
  - "@bob"
approvers:
  - "@carol"
feature-gate: ExampleFeature
stage: alpha
latest-milestone: "v1.11"
milestone:
  alpha: "v1.11"
  beta: "v1.12"
  ga: "v1.13"
replaces: []
superseded-by: []
---

# VEP #282: Example VEP
"""

VALID_META_FM = """---
title: Governance Meta-VEP
vep-number: 282
creation-date: "2026-12-27"
status: implementable
authors:
  - "@alice"
owning-sig: meta
participating-sigs: []
reviewers:
  - "@bob"
approvers:
  - "@carol"
feature-gate: ""
replaces: []
superseded-by: []
---

# VEP #282: Governance Meta-VEP
"""

LEGACY_VEP = "# VEP #99: Legacy VEP without front matter\n"


def base_fm(**overrides):
    fm = {
        "title": "Example VEP",
        "vep-number": 282,
        "creation-date": "2026-12-27",
        "status": "implementable",
        "authors": ["@alice"],
        "owning-sig": "sig-compute",
        "participating-sigs": [],
        "reviewers": ["@bob"],
        "approvers": ["@carol"],
        "feature-gate": "ExampleFeature",
        "stage": "alpha",
        "latest-milestone": "v1.11",
        "milestone": {"alpha": "v1.11"},
        "replaces": [],
        "superseded-by": [],
    }
    fm.update(overrides)
    return fm


class TestEvaluateFileMigrationRules(unittest.TestCase):
    def test_valid_new_vep_passes(self):
        status, msgs = evaluate_file(
            "veps/sig-compute/282-example/vep.md", VALID_FM, None
        )
        self.assertEqual(status, "ok")
        self.assertEqual(msgs, [])

    def test_valid_meta_vep_passes(self):
        status, msgs = evaluate_file(
            "veps/meta-VEPs/282-gov/vep.md", VALID_META_FM, None
        )
        self.assertEqual(status, "ok")
        self.assertEqual(msgs, [])

    def test_new_vep_without_front_matter_errors_with_template_link(self):
        status, msgs = evaluate_file(
            "veps/sig-compute/999-new/vep.md", LEGACY_VEP, None
        )
        self.assertEqual(status, "error")
        self.assertTrue(any("veps/NNNN-vep-template/vep.md" in m for m in msgs))

    def test_preexisting_unmigrated_vep_warns_only(self):
        status, msgs = evaluate_file(
            "veps/sig-compute/99-legacy/vep.md", LEGACY_VEP + "\nedit\n", LEGACY_VEP
        )
        self.assertEqual(status, "warn")
        self.assertEqual(len(msgs), 1)

    def test_removing_existing_front_matter_errors(self):
        status, msgs = evaluate_file(
            "veps/sig-compute/282-example/vep.md", LEGACY_VEP, VALID_FM
        )
        self.assertEqual(status, "error")
        self.assertTrue(any("removed" in m.lower() for m in msgs))

    def test_template_file_is_skipped(self):
        template_text = "---\nvep-number: NNNN\nowning-sig: sig-awesome\n---\n"
        status, msgs = evaluate_file(
            "veps/NNNN-vep-template/vep.md", template_text, template_text
        )
        self.assertEqual(status, "ok")
        self.assertEqual(msgs, [])


class TestValidateFileFormatRules(unittest.TestCase):
    def test_invalid_yaml_returns_error(self):
        errors = validate_file("veps/sig-compute/1-x/vep.md", "invalid-yaml")
        self.assertEqual(len(errors), 1)
        self.assertIn("YAML", errors[0])

    def test_missing_required_fields_reported(self):
        errors = validate_file("veps/sig-compute/1-x/vep.md", {"feature-gate": "FG"})
        for field in (
            "title",
            "vep-number",
            "creation-date",
            "status",
            "authors",
            "owning-sig",
            "reviewers",
            "approvers",
        ):
            self.assertTrue(
                any(f"`{field}`" in e for e in errors),
                f"Expected error mentioning `{field}`, got {errors}",
            )

    def test_provisional_status_is_rejected_in_baseline(self):
        errors = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(status="provisional")
        )
        self.assertTrue(any("status" in e for e in errors))

    def test_all_six_valid_statuses_pass(self):
        for st in (
            "implementable",
            "implemented",
            "deferred",
            "rejected",
            "withdrawn",
            "replaced",
        ):
            errors = validate_file("veps/sig-compute/1-x/vep.md", base_fm(status=st))
            self.assertEqual(errors, [], f"Expected {st} to pass, got {errors}")

    def test_all_repo_sigs_pass_and_unknown_sig_fails(self):
        for sig in (
            "sig-buildsystem",
            "sig-compute",
            "sig-control-plane",
            "sig-network",
            "sig-observability",
            "sig-release",
            "sig-storage",
        ):
            errors = validate_file(f"veps/{sig}/1-x/vep.md", base_fm(**{"owning-sig": sig}))
            self.assertEqual(errors, [], f"Expected {sig} to pass, got {errors}")

        bad = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(**{"owning-sig": "sig-awesome"})
        )
        self.assertTrue(any("owning-sig" in e for e in bad))

    def test_meta_owning_sig_allowed_only_for_meta_veps(self):
        meta_errors = validate_file(
            "veps/meta-VEPs/282-gov/vep.md",
            base_fm(**{"owning-sig": "meta", "feature-gate": ""}),
        )
        self.assertEqual(meta_errors, [])

        regular_errors = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(**{"owning-sig": "meta"})
        )
        self.assertTrue(any("owning-sig" in e for e in regular_errors))

    def test_vep_number_rejects_placeholder_bool_and_non_positive(self):
        for bad_num in ("NNNN", "123", 0, -5, True):
            errors = validate_file(
                "veps/sig-compute/1-x/vep.md", base_fm(**{"vep-number": bad_num})
            )
            self.assertTrue(
                any("vep-number" in e for e in errors),
                f"Expected vep-number={bad_num!r} to fail, got {errors}",
            )

    def test_creation_date_accepts_iso_string_and_date_rejects_invalid(self):
        import datetime

        self.assertEqual(
            validate_file(
                "veps/sig-compute/1-x/vep.md",
                base_fm(**{"creation-date": datetime.date(2026, 12, 27)}),
            ),
            [],
        )
        for bad_date in ("YYYY-MM-DD", "2026-02-30", "12/27/2026", 20261227):
            errors = validate_file(
                "veps/sig-compute/1-x/vep.md", base_fm(**{"creation-date": bad_date})
            )
            self.assertTrue(
                any("creation-date" in e for e in errors),
                f"Expected creation-date={bad_date!r} to fail, got {errors}",
            )

    def test_feature_gate_key_required_and_empty_string_allowed(self):
        fm = base_fm()
        del fm["feature-gate"]
        errors = validate_file("veps/sig-compute/1-x/vep.md", fm)
        self.assertTrue(any("feature-gate" in e for e in errors))

        self.assertEqual(
            validate_file(
                "veps/sig-compute/1-x/vep.md", base_fm(**{"feature-gate": ""})
            ),
            [],
        )

        none_errors = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(**{"feature-gate": None})
        )
        self.assertTrue(any("feature-gate" in e for e in none_errors))

    def test_stage_accepts_deprecated_and_rejects_unknown(self):
        for st in ("alpha", "beta", "ga", "deprecated"):
            errors = validate_file("veps/sig-compute/1-x/vep.md", base_fm(stage=st))
            self.assertEqual(errors, [])

        bad = validate_file("veps/sig-compute/1-x/vep.md", base_fm(stage="stable"))
        self.assertTrue(any("stage" in e for e in bad))

    def test_latest_milestone_and_milestone_formats(self):
        self.assertEqual(
            validate_file(
                "veps/sig-compute/1-x/vep.md",
                base_fm(
                    **{
                        "latest-milestone": "v1.11",
                        "milestone": {
                            "alpha": "v1.10",
                            "beta": "v1.11",
                            "ga": "v1.12",
                            "deprecated": "v1.15",
                        },
                    }
                ),
            ),
            [],
        )

        bad_latest = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(**{"latest-milestone": "v1.x"})
        )
        self.assertTrue(any("latest-milestone" in e for e in bad_latest))

        bad_stage_key = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(milestone={"stable": "v1.11"})
        )
        self.assertTrue(any("milestone" in e for e in bad_stage_key))

        bad_val = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(milestone={"alpha": "1.11"})
        )
        self.assertTrue(any("milestone.alpha" in e for e in bad_val))

        bad_type = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(milestone="v1.11")
        )
        self.assertTrue(any("milestone" in e for e in bad_type))

    def test_list_fields_reject_scalars(self):
        for field in (
            "authors",
            "reviewers",
            "approvers",
            "participating-sigs",
            "replaces",
            "superseded-by",
        ):
            errors = validate_file(
                "veps/sig-compute/1-x/vep.md", base_fm(**{field: "not-a-list"})
            )
            self.assertTrue(
                any(f"`{field}`" in e for e in errors),
                f"Expected `{field}` scalar to fail, got {errors}",
            )


class TestParseGitDiffZ(unittest.TestCase):
    def test_filters_vep_md_and_tracks_renames(self):
        raw = (
            "A\x00veps/sig-compute/100-new/vep.md\x00"
            "M\x00veps/sig-network/21-passt/vep.md\x00"
            "M\x00veps/sig-compute/100-new/notes.md\x00"
            "R095\x00veps/sig-network/decouple-nad.md\x00"
            "veps/sig-network/200-decouple-nad/vep.md\x00"
        )
        self.assertEqual(
            parse_git_diff_z(raw),
            [
                ("veps/sig-compute/100-new/vep.md", None),
                ("veps/sig-network/21-passt/vep.md", "veps/sig-network/21-passt/vep.md"),
                (
                    "veps/sig-network/200-decouple-nad/vep.md",
                    "veps/sig-network/decouple-nad.md",
                ),
            ],
        )

    def test_optional_list_field_with_none_fails(self):
        errors = validate_file(
            "veps/sig-compute/1-x/vep.md", base_fm(replaces=None)
        )
        self.assertTrue(any("`replaces`" in e for e in errors))

    def test_end_to_end_git_rename_of_legacy_vep_warns_only(self):
        import os
        import subprocess
        import tempfile

        from validate_vep import changed_vep_files, read_git_blob

        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.run(
                    ["git", *args], cwd=tmp, check=True, capture_output=True, text=True
                )

            git("init", "-q")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            os.makedirs(os.path.join(tmp, "veps/sig-network"), exist_ok=True)
            old_rel = "veps/sig-network/legacy.md"
            with open(os.path.join(tmp, old_rel), "w", encoding="utf-8") as f:
                f.write(LEGACY_VEP)
            git("add", old_rel)
            git("commit", "-q", "-m", "initial")
            base_sha = git("rev-parse", "HEAD").stdout.strip()

            new_dir = os.path.join(tmp, "veps/sig-network/99-legacy")
            os.makedirs(new_dir, exist_ok=True)
            new_rel = "veps/sig-network/99-legacy/vep.md"
            git("mv", old_rel, new_rel)
            git("commit", "-q", "-m", "move to dir format")
            head_sha = git("rev-parse", "HEAD").stdout.strip()

            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                files = changed_vep_files(base_sha, head_sha)
                self.assertEqual(files, [(new_rel, old_rel)])
                base_text = read_git_blob(base_sha, old_rel)
                with open(new_rel, encoding="utf-8") as f:
                    head_text = f.read()
                status, _ = evaluate_file(new_rel, head_text, base_text)
                self.assertEqual(status, "warn")
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
