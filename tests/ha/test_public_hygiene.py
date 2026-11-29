"""Unit tests for tools/check_public_hygiene.py."""

from __future__ import annotations

import hashlib
import importlib.util
import io
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]


def _load_hygiene_module():
    module_path = ROOT / "tools/check_public_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_public_hygiene", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


hygiene = _load_hygiene_module()


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(
        ["git", "init"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "ci@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CI Fixture"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )


def _git_add_all(repo_dir: Path, force: bool = False) -> None:
    cmd = ["git", "add"]
    if force:
        cmd.append("-f")
    cmd.append(".")
    subprocess.run(cmd, cwd=repo_dir, check=True, capture_output=True, text=True)


def _write_deterministic_package_script(repo_dir: Path, zip_builder_body: str) -> None:
    tools_dir = repo_dir / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    script = tools_dir / "package.py"
    script.write_text(
        zip_builder_body,
        encoding="utf-8",
    )


class PublicHygieneTest(unittest.TestCase):
    def test_repo_passes_all_public_hygiene_checks(self):
        errors = hygiene.run_all_checks(ROOT)
        self.assertEqual(errors, [])

        stdout = io.StringIO()
        stderr = io.StringIO()
        old_stdout, old_stderr = sys.stdout, sys.stderr
        try:
            sys.stdout, sys.stderr = stdout, stderr
            rc = hygiene.main(["--root", str(ROOT)])
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr
        self.assertEqual(rc, 0, stderr.getvalue())
        self.assertIn("Public hygiene passed:", stdout.getvalue())

    def test_forbidden_paths_detected_and_allowed_examples_permitted(self):
        forbidden = [
            "ignored-resources/private-config/room.json",
            "work/tmp.txt",
            "dist/bundle.zip",
            ".venv/lib/python.py",
            "node_modules/pkg/index.js",
            ".env",
            ".env.local",
            "settings.local.json",
            "events.sqlite",
            "events.sqlite3",
            "events.sqlite-wal",
            "cache.db",
            "cache.db-shm",
            "__pycache__/foo.pyc",
            "custom_components/situareness/mod.pyo",
            "home-assistant/situareness.json",
            "home-assistant/./situareness.json",
            "home-assistant//situareness.json",
            "home-assistant/situareness.json/",
            "bundle/home-assistant/situareness.json",
            "nested/.DS_Store",
            "playwright-report/index.html",
            "test-results/trace.zip",
        ]
        errors = hygiene.check_forbidden_tracked_paths(forbidden)
        self.assertEqual(len(errors), len(forbidden), errors)

        allowed = [
            ".env.example",
            "home-assistant/situareness.example.json",
            "config/watch-configuration.json",
            "config/example.db.json",
            "tools/check_public_hygiene.py",
        ]
        self.assertEqual(hygiene.check_forbidden_tracked_paths(allowed), [])

    def test_temp_git_repo_rejects_forbidden_tracked_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            (repo / "ignored-resources").mkdir()
            (repo / "ignored-resources/secret.json").write_text(
                "{}\n", encoding="utf-8"
            )
            (repo / "docs").mkdir()
            (repo / "docs/INDEX.md").write_text(
                "## docs/\n- `docs/INDEX.md` — Index.\n", encoding="utf-8"
            )
            _git_add_all(repo, force=True)
            tracked = hygiene.git_tracked_files(repo)
            errors = hygiene.check_forbidden_tracked_paths(tracked)
            self.assertTrue(
                any("ignored-resources/secret.json" in err for err in errors),
                errors,
            )

    def test_secret_scanner_detects_private_key_tokens_and_skips_binary_and_placeholders(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            pem_prefix = "-----BEGIN "
            pem_suffix = "RSA PRIVATE KEY-----"
            pem_header = pem_prefix + pem_suffix
            ghp_token = "ghp_" + "AbCdEf0123456789GhIjKlMn"
            gh_pat = "github_pat_" + "AbCdEf0123456789_" * 2
            aws_key = "AKIA" + "0123456789ABCDEF"
            bearer_real = "Bearer " + "eyJhbGciOiJIUzI1NiJ9.payloadvalue"

            (repo / "leak.txt").write_text(
                "\n".join([pem_header, ghp_token, gh_pat, aws_key, bearer_real]) + "\n",
                encoding="utf-8",
            )
            (repo / "docs.md").write_text(
                "Authorization: Bearer <token>\n"
                "Authorization: Bearer your-token-placeholder-value\n"
                "Authorization: Bearer example-token-not-secret\n",
                encoding="utf-8",
            )
            (repo / "binary.bin").write_bytes(
                b"\x00\x01" + pem_header.encode("utf-8") + b"\xff\xfe"
            )
            (repo / "nonutf8.dat").write_bytes(b"\xff\xfe\xfd" + ghp_token.encode())

            findings = hygiene.check_tracked_secrets(
                repo, ["leak.txt", "docs.md", "binary.bin", "nonutf8.dat"]
            )
            self.assertEqual(len(findings), 5, findings)
            self.assertTrue(any("private key header" in f for f in findings))
            self.assertTrue(any("GitHub classic token" in f for f in findings))
            self.assertTrue(any("GitHub fine-grained token" in f for f in findings))
            self.assertTrue(any("AWS access key ID" in f for f in findings))
            self.assertTrue(any("Bearer token" in f for f in findings))
            for finding in findings:
                self.assertNotIn(ghp_token, finding)
                self.assertNotIn(aws_key, finding)

    def test_non_deterministic_packaging_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _write_deterministic_package_script(
                repo,
                """
import argparse, hashlib, json, zipfile
from pathlib import Path
import time

parser = argparse.ArgumentParser()
parser.add_argument("--output-dir", type=Path, required=True)
args = parser.parse_args()
args.output_dir.mkdir(parents=True, exist_ok=True)
zip_path = args.output_dir / "bundle.zip"
with zipfile.ZipFile(zip_path, "w") as zf:
    zf.writestr("hello.txt", f"nonce-{time.time_ns()}")
sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
(args.output_dir / "manifest.json").write_text(
    json.dumps({"version": "0.1.0", "bundles": [{"name": "bundle.zip", "sha256": sha}]}),
    encoding="utf-8",
)
""",
            )
            errors = hygiene.check_reproducible_packaging(repo)
            self.assertTrue(
                any("Non-deterministic" in err for err in errors),
                errors,
            )

    def test_unsafe_zip_entries_and_corrupt_zip_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            zip_path = base / "unsafe.zip"
            with zipfile.ZipFile(zip_path, "w") as bundle:
                symlink_info = zipfile.ZipInfo("link.txt", (2026, 1, 1, 0, 0, 0))
                symlink_info.external_attr = (stat.S_IFLNK | 0o777) << 16
                bundle.writestr(symlink_info, "target")
                bundle.writestr("../escape.txt", "bad")
                bundle.writestr("/abs/path.txt", "bad")
                bundle.writestr("ignored-resources/private.json", "{}")
                bundle.writestr("home-assistant/situareness.json", "{}")
                bundle.writestr("home-assistant/./situareness.json", "{}")
                bundle.writestr("home-assistant//situareness.json", "{}")
                bundle.writestr("bundle/home-assistant/situareness.json", "{}")
                bundle.writestr("./dot.txt", "bad")
                bundle.writestr("a//b.txt", "bad")

            errors = hygiene.inspect_zip_archive(zip_path)
            self.assertTrue(any("Symlink entry" in e for e in errors), errors)
            self.assertTrue(any("Path traversal" in e for e in errors), errors)
            self.assertTrue(any("Unsafe absolute" in e for e in errors), errors)
            self.assertTrue(
                any("ignored-resources/private.json" in e for e in errors), errors
            )
            self.assertTrue(
                any("home-assistant/situareness.json" in e for e in errors), errors
            )
            self.assertTrue(
                any("home-assistant/./situareness.json" in e for e in errors), errors
            )
            self.assertTrue(
                any("home-assistant//situareness.json" in e for e in errors), errors
            )
            self.assertTrue(
                any("bundle/home-assistant/situareness.json" in e for e in errors),
                errors,
            )
            self.assertTrue(
                any("Unnormalized ZIP entry path './dot.txt'" in e for e in errors),
                errors,
            )
            self.assertTrue(
                any("Unnormalized ZIP entry path 'a//b.txt'" in e for e in errors),
                errors,
            )

            corrupt_zip = base / "corrupt.zip"
            corrupt_zip.write_bytes(b"not-a-zip-archive")
            corrupt_errors = hygiene.inspect_zip_archive(corrupt_zip)
            self.assertEqual(len(corrupt_errors), 1, corrupt_errors)
            self.assertIn("Invalid or unreadable ZIP", corrupt_errors[0])

            # Also verify check_reproducible_packaging catches unsafe entries even when deterministic.
            repo = base / "repo"
            _write_deterministic_package_script(
                repo,
                f"""
import argparse, hashlib, json, shutil
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--output-dir", type=Path, required=True)
args = parser.parse_args()
args.output_dir.mkdir(parents=True, exist_ok=True)
target = args.output_dir / "bundle.zip"
shutil.copy2({str(zip_path)!r}, target)
sha = {hashlib.sha256(zip_path.read_bytes()).hexdigest()!r}
(args.output_dir / "manifest.json").write_text(
    json.dumps({{"version": "0.1.0", "bundles": [{{"name": "bundle.zip", "sha256": sha}}]}}),
    encoding="utf-8",
)
""",
            )
            pkg_errors = hygiene.check_reproducible_packaging(repo)
            self.assertTrue(any("Symlink entry" in e for e in pkg_errors), pkg_errors)
            self.assertTrue(any("Path traversal" in e for e in pkg_errors), pkg_errors)

    def test_manifest_validation_rejects_missing_extra_duplicate_and_malformed_bundles(
        self,
    ):
        cases = [
            (
                "missing bundle",
                'json.dumps({"version": "0.1.0", "bundles": []})',
                "missing bundle entries",
            ),
            (
                "extra bundle",
                'json.dumps({"version": "0.1.0", "bundles": [{"name": "bundle.zip", "sha256": sha}, {"name": "ghost.zip", "sha256": sha}]})',
                "unexpected bundle entries",
            ),
            (
                "duplicate bundle",
                'json.dumps({"version": "0.1.0", "bundles": [{"name": "bundle.zip", "sha256": sha}, {"name": "bundle.zip", "sha256": sha}]})',
                "Duplicate bundle name",
            ),
            (
                "non-dict bundle entry",
                'json.dumps({"version": "0.1.0", "bundles": ["bundle.zip"]})',
                "must be a JSON object",
            ),
            (
                "invalid json",
                '"{not-valid-json"',
                "Invalid manifest.json",
            ),
            (
                "non-object root",
                'json.dumps(["bundle.zip"])',
                "root must be a JSON object",
            ),
            (
                "non-list bundles",
                'json.dumps({"version": "0.1.0", "bundles": {}})',
                "'bundles' must be a JSON list",
            ),
        ]
        for label, manifest_expr, expected_substr in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmpdir:
                repo = Path(tmpdir)
                _write_deterministic_package_script(
                    repo,
                    f"""
import argparse, hashlib, json, zipfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--output-dir", type=Path, required=True)
args = parser.parse_args()
args.output_dir.mkdir(parents=True, exist_ok=True)
zip_path = args.output_dir / "bundle.zip"
with zipfile.ZipFile(zip_path, "w") as zf:
    zf.writestr(zipfile.ZipInfo("hello.txt", (2026, 1, 1, 0, 0, 0)), "ok")
sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
(args.output_dir / "manifest.json").write_text(
    {manifest_expr},
    encoding="utf-8",
)
""",
                )
                errors = hygiene.check_reproducible_packaging(repo)
                self.assertTrue(
                    any(expected_substr in err for err in errors),
                    f"{label}: {errors}",
                )

    def test_docs_index_validates_leading_bullets_and_relative_links(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "docs").mkdir()
            (repo / "docs/INDEX.md").write_text(
                "<!-- docs-sync\n"
                "code: `not/a/bullet.py`\n"
                "[ignored-comment-link](missing-in-comment.md)\n"
                "-->\n\n"
                "Start with [existing](existing.md#anchor), [readme](../README.md), "
                "[dir](adr/), [ext](https://example.com), [hash](#top), "
                "[broken](missing-link.md), and [escape](../../outside.md).\n\n"
                "## docs/\n"
                "- `docs/existing.md` — Mentions `live_enabled` and `not/a/file.py` inline.\n"
                "- `docs/adr/` — Directory reference ignored.\n"
                "- `docs/adr/*.md` — Glob reference ignored.\n"
                "- `docs/missing.md` — Missing file.\n",
                encoding="utf-8",
            )
            errors = hygiene.check_docs_index(
                repo, ["docs/INDEX.md", "docs/existing.md", "README.md"]
            )
            self.assertEqual(len(errors), 3, errors)
            self.assertTrue(any("docs/missing.md" in e for e in errors), errors)
            self.assertTrue(any("docs/missing-link.md" in e for e in errors), errors)
            self.assertTrue(any("../../outside.md" in e for e in errors), errors)
            self.assertFalse(any("live_enabled" in e for e in errors), errors)
            self.assertFalse(any("not/a/file.py" in e for e in errors), errors)

    def test_staged_secret_detected_even_when_working_tree_sanitized_or_deleted(self):
        ghp_token = "ghp_" + "AbCdEf0123456789GhIjKlMn"
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            secret_file = repo / "config.txt"
            secret_file.write_text(f"token={ghp_token}\n", encoding="utf-8")
            _git_add_all(repo)

            # Staged == working tree: flagged once (no duplicate).
            tracked = hygiene.git_tracked_files(repo)
            same_findings = hygiene.check_tracked_secrets(repo, tracked)
            self.assertEqual(len(same_findings), 1, same_findings)

            # Sanitize working tree without re-staging: staged blob still caught.
            secret_file.write_text("token=<redacted>\n", encoding="utf-8")
            sanitized_findings = hygiene.check_tracked_secrets(repo, tracked)
            self.assertEqual(len(sanitized_findings), 1, sanitized_findings)
            self.assertIn("config.txt:1", sanitized_findings[0])

            # Delete working-tree file without unstaging: staged blob still caught.
            secret_file.unlink()
            deleted_findings = hygiene.check_tracked_secrets(repo, tracked)
            self.assertEqual(len(deleted_findings), 1, deleted_findings)
            self.assertIn("config.txt:1", deleted_findings[0])

            # Stage clean content, then introduce dirty working-tree secret: caught.
            secret_file.write_text("token=<redacted>\n", encoding="utf-8")
            _git_add_all(repo)
            secret_file.write_text(f"token={ghp_token}\n", encoding="utf-8")
            dirty_findings = hygiene.check_tracked_secrets(repo, tracked)
            self.assertEqual(len(dirty_findings), 1, dirty_findings)

    def test_staged_docs_index_checked_even_when_working_tree_fixed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            (repo / "docs").mkdir()
            index_file = repo / "docs/INDEX.md"
            index_file.write_text(
                "## docs/\n- `docs/INDEX.md` — Index.\n- `docs/ghost.md` — Missing.\n",
                encoding="utf-8",
            )
            _git_add_all(repo)
            index_file.write_text(
                "## docs/\n- `docs/INDEX.md` — Index.\n", encoding="utf-8"
            )
            tracked = hygiene.git_tracked_files(repo)
            errors = hygiene.check_docs_index(repo, tracked)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("staged docs/INDEX.md", errors[0])
            self.assertIn("docs/ghost.md", errors[0])

    def test_gitignore_rules_validated_for_staged_and_working_tree_mutations(self):
        base_gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        cases = [
            (
                "missing ignored-resources/",
                base_gitignore.replace("ignored-resources/\n", ""),
                "ignored-resources/private-config/room.json",
            ),
            (
                "missing home-assistant/situareness.json",
                base_gitignore.replace("home-assistant/situareness.json\n", ""),
                "home-assistant/situareness.json",
            ),
            (
                "negation unignores private ha config under ignored-resources",
                base_gitignore
                + "!ignored-resources/\n!ignored-resources/private-config/\n!ignored-resources/private-config/home-assistant.json\n",
                "ignored-resources/private-config/home-assistant.json",
            ),
            (
                "single-line negation unignores home-assistant/situareness.json",
                base_gitignore + "!home-assistant/situareness.json\n",
                "home-assistant/situareness.json",
            ),
            (
                "missing !.env.example",
                base_gitignore.replace("!.env.example\n", ""),
                ".env.example",
            ),
            (
                "missing __pycache__/",
                base_gitignore.replace("__pycache__/\n", ""),
                "__pycache__/probe.tmp",
            ),
            (
                "narrowed ignored-resources/ to ignored-resources/private-config/",
                base_gitignore.replace(
                    "ignored-resources/\n", "ignored-resources/private-config/\n"
                ),
                "ignored-resources/probe.tmp",
            ),
        ]
        for label, mutated_text, expected_probe in cases:
            with (
                self.subTest(case=label, mode="staged"),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                repo = Path(tmpdir)
                _init_git_repo(repo)
                gitignore_path = repo / ".gitignore"
                gitignore_path.write_text(mutated_text, encoding="utf-8")
                _git_add_all(repo)
                # Fix working tree while staged .gitignore remains broken.
                gitignore_path.write_text(base_gitignore, encoding="utf-8")
                tracked = hygiene.git_tracked_files(repo)
                errors = hygiene.check_gitignore_rules(repo, tracked)
                self.assertTrue(
                    any(
                        "staged .gitignore" in err and expected_probe in err
                        for err in errors
                    ),
                    f"{label} (staged): {errors}",
                )

            with (
                self.subTest(case=label, mode="working-tree"),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                repo = Path(tmpdir)
                _init_git_repo(repo)
                gitignore_path = repo / ".gitignore"
                gitignore_path.write_text(base_gitignore, encoding="utf-8")
                _git_add_all(repo)
                # Mutate working-tree .gitignore while staged .gitignore stays valid.
                gitignore_path.write_text(mutated_text, encoding="utf-8")
                tracked = hygiene.git_tracked_files(repo)
                errors = hygiene.check_gitignore_rules(repo, tracked)
                self.assertTrue(
                    any(
                        "working-tree .gitignore" in err and expected_probe in err
                        for err in errors
                    ),
                    f"{label} (working-tree): {errors}",
                )

    def test_nested_gitignore_negation_rejected_in_staged_and_working_tree(self):
        base_gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            (repo / ".gitignore").write_text(base_gitignore, encoding="utf-8")
            (repo / "home-assistant").mkdir()
            nested_ignore = repo / "home-assistant/.gitignore"
            nested_ignore.write_text("!situareness.json\n", encoding="utf-8")
            _git_add_all(repo)
            # Remove working-tree nested .gitignore so only staged nested .gitignore has negation.
            nested_ignore.unlink()
            tracked = hygiene.git_tracked_files(repo)
            staged_errors = hygiene.check_gitignore_rules(repo, tracked)
            self.assertTrue(
                any(
                    "staged .gitignore" in err
                    and "home-assistant/situareness.json" in err
                    for err in staged_errors
                ),
                staged_errors,
            )

            # Commit clean root .gitignore only, then add unstaged nested .gitignore in working tree.
            subprocess.run(
                ["git", "rm", "--cached", "home-assistant/.gitignore"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            nested_ignore.write_text("!situareness.json\n", encoding="utf-8")
            tracked = hygiene.git_tracked_files(repo)
            wt_errors = hygiene.check_gitignore_rules(repo, tracked)
            self.assertTrue(
                any(
                    "working-tree .gitignore" in err
                    and "home-assistant/situareness.json" in err
                    for err in wt_errors
                ),
                wt_errors,
            )

    def test_staged_symlink_gitignore_with_valid_working_tree_rejected(self):
        base_gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            (repo / "target.txt").write_text(base_gitignore, encoding="utf-8")
            gitignore_path = repo / ".gitignore"
            gitignore_path.symlink_to("target.txt")
            _git_add_all(repo)
            # Replace working-tree symlink with a valid regular .gitignore file.
            gitignore_path.unlink()
            gitignore_path.write_text(base_gitignore, encoding="utf-8")
            tracked = hygiene.git_tracked_files(repo)
            errors = hygiene.check_gitignore_rules(repo, tracked)
            self.assertTrue(
                any("Missing regular staged '.gitignore'" in err for err in errors),
                errors,
            )

    def test_staged_symlink_and_untracked_docs_index_rejected(self):
        valid_index = "## docs/\n- `docs/INDEX.md` — Index.\n"
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _init_git_repo(repo)
            (repo / "docs").mkdir()
            (repo / "docs/target.md").write_text(valid_index, encoding="utf-8")
            index_path = repo / "docs/INDEX.md"
            index_path.symlink_to("target.md")
            _git_add_all(repo)
            # Replace working-tree symlink with valid regular docs/INDEX.md.
            index_path.unlink()
            index_path.write_text(valid_index, encoding="utf-8")
            tracked = hygiene.git_tracked_files(repo)
            symlink_errors = hygiene.check_docs_index(repo, tracked)
            self.assertTrue(
                any(
                    "Missing regular staged 'docs/INDEX.md'" in err
                    for err in symlink_errors
                ),
                symlink_errors,
            )

            # Untrack docs/INDEX.md while keeping valid regular working-tree file.
            subprocess.run(
                ["git", "rm", "-f", "--cached", "docs/INDEX.md"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            tracked = hygiene.git_tracked_files(repo)
            untracked_errors = hygiene.check_docs_index(repo, tracked)
            self.assertTrue(
                any(
                    "Missing tracked 'docs/INDEX.md'" in err for err in untracked_errors
                ),
                untracked_errors,
            )
            self.assertTrue(
                any(
                    "Missing regular staged 'docs/INDEX.md'" in err
                    for err in untracked_errors
                ),
                untracked_errors,
            )


if __name__ == "__main__":
    unittest.main()
