"""Verify public repository hygiene, secret absence, reproducible packaging, and docs index links."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DIRS = frozenset(
    {
        "ignored-resources",
        "work",
        "dist",
        ".venv",
        "node_modules",
        "__pycache__",
        "playwright-report",
        "test-results",
    }
)
FORBIDDEN_EXACT_PATHS = frozenset({"home-assistant/situareness.json"})

# Split PEM markers across separate literals so this file never matches its own regex.
_PEM_BEGIN = "-----BEGIN "
_PEM_END = "PRIVATE KEY-----"
PRIVATE_KEY_RE = re.compile(_PEM_BEGIN + r"[^\r\n]*" + _PEM_END)
GHP_RE = re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")
GITHUB_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")
AKIA_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
BEARER_RE = re.compile(r"\bBearer\s+(?!<)([A-Za-z0-9._~+/=-]{16,})")

BEARER_PLACEHOLDER_PREFIXES = (
    "your-",
    "your_",
    "example",
    "placeholder",
    "redacted",
)

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
BULLET_LEADING_BACKTICK_RE = re.compile(r"^\s*-\s+`([^`]+)`(?=\s|$)")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")

REQUIRED_IGNORED_PROBES = (
    "ignored-resources/probe.tmp",
    "ignored-resources/private-config/room.json",
    "ignored-resources/private-config/home-assistant.json",
    "home-assistant/situareness.json",
    "work/probe.tmp",
    "dist/probe.zip",
    ".venv/probe",
    "node_modules/probe",
    "__pycache__/probe.tmp",
    "__pycache__/probe.pyc",
    "probe.pyc",
    ".env",
    ".env.local",
    "probe.local.json",
    "probe.sqlite",
    "probe.sqlite3",
    "probe.sqlite-wal",
    "probe.db",
    "probe.db-shm",
    ".DS_Store",
    "playwright-report/probe.html",
    "test-results/probe.json",
)
REQUIRED_UNIGNORED_PROBES = (".env.example",)

_UNSET = object()


def _normalize_posix(rel_path: str) -> str:
    normalized = rel_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _git_staged_blobs(root: Path) -> dict[str, list[tuple[str, bytes]]] | None:
    """Return staged regular-file blobs keyed by repo path, or None outside a Git root."""
    if not (root / ".git").exists():
        return None
    top_result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True,
        check=False,
    )
    if top_result.returncode != 0:
        return None
    toplevel = Path(
        top_result.stdout.decode("utf-8", errors="surrogateescape").strip()
    ).resolve()
    if toplevel != root.resolve():
        return None

    stage_result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--stage"],
        capture_output=True,
        check=False,
    )
    if stage_result.returncode != 0:
        stderr = stage_result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files --stage failed in {root}: {stderr}")

    entries: list[tuple[str, str]] = []
    oids_needed: list[str] = []
    seen_oids: set[str] = set()
    for record in stage_result.stdout.split(b"\x00"):
        if not record or b"\t" not in record:
            continue
        meta, rel_bytes = record.split(b"\t", 1)
        meta_parts = meta.split(b" ")
        if len(meta_parts) < 2:
            continue
        mode = meta_parts[0].decode("ascii", errors="replace")
        if mode in {"160000", "120000"}:
            continue
        oid = meta_parts[1].decode("ascii", errors="replace")
        rel_path = _normalize_posix(rel_bytes.decode("utf-8", errors="surrogateescape"))
        entries.append((rel_path, oid))
        if oid not in seen_oids:
            seen_oids.add(oid)
            oids_needed.append(oid)

    blob_by_oid: dict[str, bytes] = {}
    if oids_needed:
        batch_input = ("\n".join(oids_needed) + "\n").encode("ascii")
        cat_result = subprocess.run(
            ["git", "-C", str(root), "cat-file", "--batch"],
            input=batch_input,
            capture_output=True,
            check=False,
        )
        if cat_result.returncode != 0:
            stderr = cat_result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git cat-file --batch failed in {root}: {stderr}")
        stdout = cat_result.stdout
        pos = 0
        for expected_oid in oids_needed:
            nl = stdout.find(b"\n", pos)
            if nl == -1:
                raise RuntimeError(
                    f"Malformed git cat-file --batch output for {expected_oid}"
                )
            header = stdout[pos:nl].decode("ascii", errors="replace")
            pos = nl + 1
            header_parts = header.split()
            if len(header_parts) >= 2 and header_parts[1] == "missing":
                raise RuntimeError(f"Missing staged Git object {expected_oid}")
            if len(header_parts) < 3:
                raise RuntimeError(f"Unexpected cat-file header: {header!r}")
            size = int(header_parts[2])
            blob_by_oid[header_parts[0]] = stdout[pos : pos + size]
            pos += size
            if pos < len(stdout) and stdout[pos : pos + 1] == b"\n":
                pos += 1

    staged: dict[str, list[tuple[str, bytes]]] = {}
    for rel_path, oid in entries:
        staged.setdefault(rel_path, []).append((oid, blob_by_oid[oid]))
    return staged


def git_tracked_files(root: Path) -> list[str]:
    """Return sorted POSIX-normalized tracked paths from `git ls-files`."""
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {root}: {stderr}")
    entries = [
        _normalize_posix(item.decode("utf-8", errors="surrogateescape"))
        for item in result.stdout.split(b"\x00")
        if item
    ]
    return sorted(entries)


def is_forbidden_path(rel_path: str) -> str | None:
    """Return a reason if `rel_path` matches a private or generated-artifact rule."""
    normalized = _normalize_posix(rel_path)
    pure = PurePosixPath(normalized)
    parts = pure.parts
    if not parts:
        return "empty path"

    for part in parts:
        if part in FORBIDDEN_DIRS:
            return f"forbidden directory component '{part}'"

    if pure.as_posix() in FORBIDDEN_EXACT_PATHS or (
        len(parts) >= 2 and parts[-2:] == ("home-assistant", "situareness.json")
    ):
        return f"forbidden private configuration '{normalized}'"

    name = parts[-1]
    if name == ".DS_Store":
        return "forbidden macOS metadata file '.DS_Store'"
    if name.endswith((".pyc", ".pyo")):
        return f"forbidden Python bytecode file '{name}'"
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return f"forbidden environment file '{name}'"
    if name.endswith(".local.json"):
        return f"forbidden local override file '{name}'"
    if name.endswith((".sqlite", ".sqlite3")) or fnmatch.fnmatch(name, "*.sqlite-*"):
        return f"forbidden SQLite file '{name}'"
    if name.endswith(".db") or fnmatch.fnmatch(name, "*.db-*"):
        return f"forbidden database file '{name}'"
    return None


def check_forbidden_tracked_paths(tracked_paths: Iterable[str]) -> list[str]:
    """Check tracked paths against forbidden private and generated path rules."""
    errors: list[str] = []
    for rel_path in tracked_paths:
        reason = is_forbidden_path(rel_path)
        if reason is not None:
            errors.append(f"Forbidden tracked path '{rel_path}': {reason}")
    return errors


def _is_placeholder_bearer(token: str) -> bool:
    lowered = token.lower()
    return lowered.startswith(BEARER_PLACEHOLDER_PREFIXES)


def scan_text_for_secrets(text: str, rel_path: str) -> list[str]:
    """Scan UTF-8 text lines for credential or private-key patterns."""
    findings: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if PRIVATE_KEY_RE.search(line):
            findings.append(f"Potential private key header in '{rel_path}:{line_no}'")
        if GHP_RE.search(line):
            findings.append(f"Potential GitHub classic token in '{rel_path}:{line_no}'")
        if GITHUB_PAT_RE.search(line):
            findings.append(
                f"Potential GitHub fine-grained token in '{rel_path}:{line_no}'"
            )
        if AKIA_RE.search(line):
            findings.append(f"Potential AWS access key ID in '{rel_path}:{line_no}'")
        for match in BEARER_RE.finditer(line):
            token = match.group(1)
            if not _is_placeholder_bearer(token):
                findings.append(f"Potential Bearer token in '{rel_path}:{line_no}'")
    return findings


def _scan_raw_bytes_for_secrets(raw: bytes, rel_path: str) -> list[str]:
    if b"\x00" in raw:
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return []
    return scan_text_for_secrets(text, rel_path)


def check_tracked_secrets(
    root: Path,
    tracked_paths: Iterable[str],
    staged_blobs: dict[str, list[tuple[str, bytes]]] | None | object = _UNSET,
) -> list[str]:
    """Scan tracked UTF-8 text blobs in Git index and dirty working-tree files for secrets."""
    blobs_map = _git_staged_blobs(root) if staged_blobs is _UNSET else staged_blobs
    findings: list[str] = []
    for rel_path in tracked_paths:
        normalized = _normalize_posix(rel_path)
        target = root / rel_path
        if blobs_map is None:
            if target.is_symlink() or not target.is_file():
                continue
            findings.extend(_scan_raw_bytes_for_secrets(target.read_bytes(), rel_path))
            continue

        staged_entries = blobs_map.get(normalized, [])
        staged_contents = [blob for _oid, blob in staged_entries]
        for blob in staged_contents:
            findings.extend(_scan_raw_bytes_for_secrets(blob, rel_path))

        if not target.is_symlink() and target.is_file():
            wt_raw = target.read_bytes()
            if all(wt_raw != blob for blob in staged_contents):
                findings.extend(_scan_raw_bytes_for_secrets(wt_raw, rel_path))
    return findings


def inspect_zip_archive(zip_path: Path) -> list[str]:
    """Inspect a ZIP archive for integrity, symlinks, path traversal, and forbidden paths."""
    errors: list[str] = []
    try:
        with zipfile.ZipFile(zip_path, "r") as bundle:
            bad_member = bundle.testzip()
            if bad_member is not None:
                errors.append(
                    f"ZIP integrity check failed in '{zip_path.name}' on '{bad_member}'"
                )
            for info in bundle.infolist():
                entry_name = info.filename
                if not entry_name:
                    errors.append(f"Empty ZIP entry name in '{zip_path.name}'")
                    continue
                if (
                    entry_name.startswith("/")
                    or "\\" in entry_name
                    or (len(entry_name) >= 2 and entry_name[1] == ":")
                ):
                    errors.append(
                        f"Unsafe absolute or backslash path '{entry_name}' in '{zip_path.name}'"
                    )
                    continue
                trimmed = entry_name[:-1] if entry_name.endswith("/") else entry_name
                raw_parts = trimmed.split("/")
                if "" in raw_parts or "." in raw_parts:
                    errors.append(
                        f"Unnormalized ZIP entry path '{entry_name}' in '{zip_path.name}'"
                    )
                pure = PurePosixPath(entry_name)
                if ".." in pure.parts:
                    errors.append(
                        f"Path traversal entry '{entry_name}' in '{zip_path.name}'"
                    )
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    errors.append(f"Symlink entry '{entry_name}' in '{zip_path.name}'")
                reason = is_forbidden_path(entry_name)
                if reason is not None:
                    errors.append(
                        f"Forbidden path '{entry_name}' in '{zip_path.name}': {reason}"
                    )
    except (zipfile.BadZipFile, OSError) as exc:
        errors.append(f"Invalid or unreadable ZIP '{zip_path.name}': {exc}")
    return errors


def _run_package(package_script: Path, output_dir: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(package_script), "--output-dir", str(output_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"exit {result.returncode}"
        )
        raise RuntimeError(f"{package_script} failed: {detail}")


def check_reproducible_packaging(
    root: Path, package_script: Path | None = None
) -> list[str]:
    """Run tools/package.py twice and verify deterministic digests, manifest parity, and ZIP safety."""
    script = package_script if package_script is not None else root / "tools/package.py"
    if not script.is_file():
        return [f"Missing packaging script: {script}"]

    errors: list[str] = []
    with (
        tempfile.TemporaryDirectory() as dir_one,
        tempfile.TemporaryDirectory() as dir_two,
    ):
        out_one = Path(dir_one)
        out_two = Path(dir_two)
        try:
            _run_package(script, out_one)
            _run_package(script, out_two)
        except RuntimeError as exc:
            return [str(exc)]

        manifest_one_path = out_one / "manifest.json"
        manifest_two_path = out_two / "manifest.json"
        if not manifest_one_path.is_file() or not manifest_two_path.is_file():
            return ["Packaging output missing manifest.json"]

        manifest_one_bytes = manifest_one_path.read_bytes()
        manifest_two_bytes = manifest_two_path.read_bytes()
        if manifest_one_bytes != manifest_two_bytes:
            errors.append("Non-deterministic manifest.json across two packaging runs")

        try:
            manifest_one = json.loads(manifest_one_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [f"Invalid manifest.json in first packaging run: {exc}"]
        try:
            manifest_two = json.loads(manifest_two_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [f"Invalid manifest.json in second packaging run: {exc}"]

        if manifest_one != manifest_two:
            errors.append("Parsed manifest.json mismatch across two packaging runs")

        if not isinstance(manifest_one, dict):
            errors.append("manifest.json root must be a JSON object")
            return errors
        bundles_raw = manifest_one.get("bundles")
        if not isinstance(bundles_raw, list):
            errors.append("manifest.json 'bundles' must be a JSON list")
            return errors

        bundle_digests: dict[str, str] = {}
        seen_bundle_names: set[str] = set()
        for idx, bundle in enumerate(bundles_raw):
            if not isinstance(bundle, dict):
                errors.append(f"manifest.json bundles[{idx}] must be a JSON object")
                continue
            b_name = bundle.get("name")
            b_sha = bundle.get("sha256")
            if not isinstance(b_name, str) or not b_name.strip():
                errors.append(
                    f"manifest.json bundles[{idx}] missing non-empty string 'name'"
                )
                continue
            if b_name in seen_bundle_names:
                errors.append(f"Duplicate bundle name '{b_name}' in manifest.json")
                continue
            seen_bundle_names.add(b_name)
            if not isinstance(b_sha, str) or not b_sha.strip():
                errors.append(
                    f"manifest.json bundle '{b_name}' missing non-empty string 'sha256'"
                )
                continue
            bundle_digests[b_name] = b_sha

        zips_one = sorted(p.name for p in out_one.glob("*.zip"))
        zips_two = sorted(p.name for p in out_two.glob("*.zip"))
        if not zips_one:
            errors.append("Packaging produced no ZIP archives")
            return errors
        if zips_one != zips_two:
            errors.append(f"Packaging ZIP list mismatch: {zips_one} vs {zips_two}")
            return errors

        missing_in_manifest = sorted(set(zips_one) - set(bundle_digests))
        if missing_in_manifest:
            errors.append(
                f"manifest.json missing bundle entries for: {', '.join(missing_in_manifest)}"
            )
        extra_in_manifest = sorted(set(bundle_digests) - set(zips_one))
        if extra_in_manifest:
            errors.append(
                f"manifest.json lists unexpected bundle entries: {', '.join(extra_in_manifest)}"
            )

        for name in zips_one:
            bytes_one = (out_one / name).read_bytes()
            bytes_two = (out_two / name).read_bytes()
            sha_one = hashlib.sha256(bytes_one).hexdigest()
            sha_two = hashlib.sha256(bytes_two).hexdigest()
            if sha_one != sha_two or bytes_one != bytes_two:
                errors.append(f"Non-deterministic ZIP '{name}': {sha_one} != {sha_two}")
            if bundle_digests.get(name) != sha_one:
                errors.append(
                    f"manifest.json SHA-256 mismatch for '{name}': "
                    f"{bundle_digests.get(name)} != {sha_one}"
                )
            errors.extend(inspect_zip_archive(out_one / name))
            if bytes_one != bytes_two:
                errors.extend(inspect_zip_archive(out_two / name))
    return errors


def _resolve_doc_link(target: str) -> str | None:
    """Resolve a Markdown link target in docs/INDEX.md relative to `docs/`."""
    cleaned = target.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    else:
        cleaned = cleaned.split()[0] if cleaned else ""
    if not cleaned or cleaned.startswith("#"):
        return None
    lowered = cleaned.lower()
    if lowered.startswith(("http://", "https://", "mailto:")):
        return None
    cleaned = cleaned.split("#", 1)[0].strip()
    if not cleaned or cleaned.endswith("/"):
        return None
    if cleaned.startswith("/") or "\\" in cleaned:
        return cleaned
    parts: list[str] = ["docs"]
    for part in cleaned.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if not parts:
                return cleaned
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def extract_index_doc_paths(index_text: str) -> list[str]:
    """Extract leading section-bullet file paths and relative Markdown links from docs/INDEX.md."""
    cleaned = HTML_COMMENT_RE.sub("", index_text)
    in_section = False
    paths: list[str] = []
    seen: set[str] = set()

    for line in cleaned.splitlines():
        if line.startswith("## "):
            in_section = True
            continue
        if not in_section:
            continue
        match = BULLET_LEADING_BACKTICK_RE.match(line)
        if not match:
            continue
        candidate = _normalize_posix(match.group(1).strip())
        if not candidate or any(ch.isspace() for ch in candidate):
            continue
        if candidate.endswith("/"):
            continue
        if any(glob_ch in candidate for glob_ch in "*?["):
            continue
        if candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)

    for raw_target in MARKDOWN_LINK_RE.findall(cleaned):
        resolved = _resolve_doc_link(raw_target)
        if resolved is None:
            continue
        if resolved not in seen:
            seen.add(resolved)
            paths.append(resolved)
    return paths


def _validate_docs_index_bytes(
    raw: bytes, tracked_set: set[str], source_label: str
) -> list[str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"Non-UTF-8 {source_label}: {exc}"]
    referenced = extract_index_doc_paths(text)
    if not referenced:
        return [f"No file references found under section bullets in {source_label}"]
    errors: list[str] = []
    for ref in referenced:
        if ref not in tracked_set:
            errors.append(
                f"{source_label} references '{ref}', which is not tracked in git ls-files"
            )
    return errors


def check_docs_index(
    root: Path,
    tracked_paths: Iterable[str],
    staged_blobs: dict[str, list[tuple[str, bytes]]] | None | object = _UNSET,
) -> list[str]:
    """Verify backticked repo file paths and relative links in docs/INDEX.md exist in git ls-files."""
    tracked_set = {_normalize_posix(p) for p in tracked_paths}
    blobs_map = _git_staged_blobs(root) if staged_blobs is _UNSET else staged_blobs
    index_path = root / "docs/INDEX.md"
    errors: list[str] = []

    if "docs/INDEX.md" not in tracked_set:
        errors.append("Missing tracked 'docs/INDEX.md' in git ls-files")

    if blobs_map is None:
        if index_path.is_symlink() or not index_path.is_file():
            errors.append(f"Missing docs index file: {index_path}")
            return errors
        errors.extend(
            _validate_docs_index_bytes(
                index_path.read_bytes(), tracked_set, "docs/INDEX.md"
            )
        )
        return errors

    staged_entries = blobs_map.get("docs/INDEX.md", [])
    staged_contents = [blob for _oid, blob in staged_entries]
    if not staged_contents:
        errors.append("Missing regular staged 'docs/INDEX.md' in Git index")
    for blob in staged_contents:
        errors.extend(
            _validate_docs_index_bytes(blob, tracked_set, "staged docs/INDEX.md")
        )

    if not index_path.is_symlink() and index_path.is_file():
        wt_raw = index_path.read_bytes()
        if all(wt_raw != blob for blob in staged_contents):
            errors.extend(
                _validate_docs_index_bytes(wt_raw, tracked_set, "docs/INDEX.md")
            )
    return errors


def _collect_working_tree_gitignores(root: Path) -> dict[str, bytes]:
    """Collect regular non-symlink `.gitignore` files under `root`, skipping `.git` and forbidden dirs."""
    ignores: dict[str, bytes] = {}
    skip_dirs = {".git", *FORBIDDEN_DIRS}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in skip_dirs and not (Path(dirpath) / name).is_symlink()
        )
        if ".gitignore" in filenames:
            candidate = Path(dirpath) / ".gitignore"
            if not candidate.is_symlink() and candidate.is_file():
                rel = _normalize_posix(candidate.relative_to(root).as_posix())
                ignores[rel] = candidate.read_bytes()
    return ignores


def _verify_gitignore_files(
    ignore_files: dict[str, bytes], source_label: str
) -> list[str]:
    """Verify `.gitignore` hierarchy ignores private/generated probes and keeps .env.example unignored."""
    all_probes = REQUIRED_IGNORED_PROBES + REQUIRED_UNIGNORED_PROBES
    stdin_payload = ("\0".join(all_probes) + "\0").encode("utf-8")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        init_res = subprocess.run(
            ["git", "-C", str(tmp_path), "init", "--template="],
            capture_output=True,
            check=False,
        )
        if init_res.returncode != 0:
            detail = init_res.stderr.decode("utf-8", errors="replace").strip()
            return [f"Failed to init temp repo for {source_label}: {detail}"]
        for rel_path, raw_bytes in ignore_files.items():
            normalized = _normalize_posix(rel_path)
            pure = PurePosixPath(normalized)
            if (
                normalized.startswith("/")
                or ".." in pure.parts
                or pure.name != ".gitignore"
            ):
                return [f"Unsafe .gitignore path '{rel_path}' in {source_label}"]
            target = tmp_path / pure
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
        check_res = subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "core.excludesFile=/dev/null",
                "check-ignore",
                "--no-index",
                "-z",
                "--stdin",
            ],
            input=stdin_payload,
            capture_output=True,
            check=False,
        )
        if check_res.returncode not in (0, 1):
            detail = check_res.stderr.decode("utf-8", errors="replace").strip()
            return [f"git check-ignore failed for {source_label}: {detail}"]

    ignored = {
        item.decode("utf-8", errors="surrogateescape")
        for item in check_res.stdout.split(b"\x00")
        if item
    }
    errors: list[str] = []
    for probe in REQUIRED_IGNORED_PROBES:
        if probe not in ignored:
            errors.append(
                f"{source_label} fails to ignore required private/generated path '{probe}'"
            )
    for probe in REQUIRED_UNIGNORED_PROBES:
        if probe in ignored:
            errors.append(
                f"{source_label} unexpectedly ignores required example path '{probe}'"
            )
    return errors


def check_gitignore_rules(
    root: Path,
    tracked_paths: Iterable[str],
    staged_blobs: dict[str, list[tuple[str, bytes]]] | None | object = _UNSET,
) -> list[str]:
    """Verify `.gitignore` files are tracked as regular files and enforce required ignore rules."""
    errors: list[str] = []
    tracked_set = {_normalize_posix(p) for p in tracked_paths}
    if ".gitignore" not in tracked_set:
        errors.append("Missing tracked '.gitignore' file in git ls-files")

    blobs_map = _git_staged_blobs(root) if staged_blobs is _UNSET else staged_blobs

    if blobs_map is None:
        wt_ignores = _collect_working_tree_gitignores(root)
        if ".gitignore" not in wt_ignores:
            errors.append(f"Missing .gitignore file: {root / '.gitignore'}")
            return errors
        errors.extend(_verify_gitignore_files(wt_ignores, ".gitignore"))
        return errors

    if not blobs_map.get(".gitignore"):
        errors.append("Missing regular staged '.gitignore' in Git index")
    for tracked_path in sorted(tracked_set):
        if (
            tracked_path != ".gitignore"
            and PurePosixPath(tracked_path).name == ".gitignore"
            and not blobs_map.get(tracked_path)
        ):
            errors.append(
                f"Tracked '.gitignore' path '{tracked_path}' is not a regular staged file in Git index"
            )

    staged_ignores = {
        path: entries[0][1]
        for path, entries in blobs_map.items()
        if PurePosixPath(path).name == ".gitignore" and entries
    }
    wt_ignores = _collect_working_tree_gitignores(root)

    if staged_ignores:
        errors.extend(_verify_gitignore_files(staged_ignores, "staged .gitignore"))
    if wt_ignores and wt_ignores != staged_ignores:
        errors.extend(_verify_gitignore_files(wt_ignores, "working-tree .gitignore"))
    return errors


def _collect_checks(
    root: Path,
) -> tuple[list[str], dict[str, list[tuple[str, bytes]]] | None, list[str]]:
    tracked = git_tracked_files(root)
    staged_blobs = _git_staged_blobs(root)
    errors: list[str] = []
    errors.extend(check_forbidden_tracked_paths(tracked))
    errors.extend(check_tracked_secrets(root, tracked, staged_blobs=staged_blobs))
    errors.extend(check_gitignore_rules(root, tracked, staged_blobs=staged_blobs))
    errors.extend(check_reproducible_packaging(root))
    errors.extend(check_docs_index(root, tracked, staged_blobs=staged_blobs))
    return tracked, staged_blobs, errors


def run_all_checks(root: Path) -> list[str]:
    """Run all public hygiene, secret, gitignore, packaging, and docs-index checks."""
    return _collect_checks(root)[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()

    try:
        tracked, staged_blobs, errors = _collect_checks(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1

    index_path = root / "docs/INDEX.md"
    if not index_path.is_symlink() and index_path.is_file():
        index_text = index_path.read_text(encoding="utf-8")
    elif staged_blobs and staged_blobs.get("docs/INDEX.md"):
        index_text = staged_blobs["docs/INDEX.md"][0][1].decode("utf-8")
    else:
        index_text = ""
    indexed_count = len(extract_index_doc_paths(index_text))
    print(
        f"Public hygiene passed: {len(tracked)} tracked files clean, "
        f".gitignore rules verified, reproducible ZIP packaging verified, "
        f"{indexed_count} docs/INDEX.md file links tracked."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
