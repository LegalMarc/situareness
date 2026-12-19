"""CI gate enforcing ECPA / 47 U.S.C. s605 red lines and HA envelope provenance exclusion.

Scans ``appliance/``, ``extension/``, and ``custom_components/`` for:
1. Prohibited pager decoders or radio-decryption logic.
2. Any attempt to admit ``AutoStt`` or ``OsintEst`` into Home Assistant relay envelopes.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("appliance", "extension", "custom_components")
SKIP_DIR_NAMES = frozenset({"target", "__pycache__", "node_modules", ".git", ".venv"})
TEXT_SUFFIXES = frozenset(
    {".rs", ".py", ".js", ".mjs", ".ts", ".toml", ".json", ".yaml", ".yml"}
)

# Split banned tokens across literals so this script never self-matches.
_PAGER_A = "poc" + "sag"
_PAGER_B = "fl" + "ex"
_DECRYPT = "decryp" + "t"

PROHIBITED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("prohibited pager protocol", re.compile(rf"\b{_PAGER_A}\b", re.IGNORECASE)),
    (
        "prohibited pager decoder",
        re.compile(
            rf"\b{_PAGER_B}(?:_?(?:pager|decod\w*|demod\w*|1600|3200|6400))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "radio voice decryption logic",
        re.compile(
            rf"\b(?:p25|dmr|voice|radio|audio|trunk)[_-]?{_DECRYPT}\w*\b"
            rf"|\b{_DECRYPT}[_-]?(?:p25|dmr|voice|radio|audio|frame)\w*\b",
            re.IGNORECASE,
        ),
    ),
)

_AUTO_STT_IMPL_RE = re.compile(
    r"impl\s+(?:PrimaryRole|HaRelayEligible)\s+for\s+(?:AutoStt|OsintEst)\b"
)
_HA_ENVELOPE_PATH_RE = re.compile(r"ha/envelopes|HaRelayEnvelope")
_UNTRUSTED_ROLE_RE = re.compile(r"\b(?:AutoStt|auto_stt|OsintEst|osint_estimate)\b")


def iter_source_files(root: Path) -> list[Path]:
    """Collect scannable source files under ``appliance/``, ``extension/``, ``custom_components/``."""
    files: list[Path] = []
    for rel_dir in SCAN_DIRS:
        base = root / rel_dir
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            if path.is_file() and path.suffix in TEXT_SUFFIXES:
                files.append(path)
    return files


def scan_prohibited_modules(files: list[Path], root: Path) -> list[str]:
    """Return violation descriptions for any prohibited pager or decryption patterns."""
    violations: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(root).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in PROHIBITED_PATTERNS:
                if pattern.search(line):
                    violations.append(f"{rel}:{lineno}: {label}")
    return violations


def verify_ha_envelope_exclusion(files: list[Path], root: Path) -> list[str]:
    """Verify AutoStt and OsintEst cannot be admitted to HA relay envelopes."""
    violations: list[str] = []
    provenance_path = root / "appliance/crates/situareness-core/src/provenance.rs"
    if not provenance_path.exists():
        violations.append("missing appliance/crates/situareness-core/src/provenance.rs")
        return violations

    prov_text = provenance_path.read_text(encoding="utf-8")
    if "pub trait HaRelayEligible: PrimaryRole" not in prov_text:
        violations.append("provenance.rs: missing HaRelayEligible: PrimaryRole bound")

    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(root).as_posix()
        if _AUTO_STT_IMPL_RE.search(text):
            violations.append(
                f"{rel}: untrusted role implements PrimaryRole/HaRelayEligible"
            )

        # Skip provenance.rs doc/test compile_fail examples when checking envelope handlers.
        if path == provenance_path:
            continue
        if _HA_ENVELOPE_PATH_RE.search(text):
            for lineno, line in enumerate(text.splitlines(), start=1):
                if _HA_ENVELOPE_PATH_RE.search(line) and _UNTRUSTED_ROLE_RE.search(
                    line
                ):
                    violations.append(
                        f"{rel}:{lineno}: untrusted role referenced on HA envelope"
                    )
    return violations


def main() -> int:
    files = iter_source_files(ROOT)
    violations = scan_prohibited_modules(files, ROOT)
    violations.extend(verify_ha_envelope_exclusion(files, ROOT))

    if violations:
        print("ECPA compliance gate FAILED:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print(
        f"ECPA compliance gate PASSED: scanned {len(files)} files "
        "(0 prohibited pager/decryption matches; AutoStt/OsintEst excluded from HA envelopes)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
