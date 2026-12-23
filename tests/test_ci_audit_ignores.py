"""The advisories `make ci-deps` lets pip-audit skip (scripts/ci/gate.py audit-ignores).

Offline: the Makefile, the pins and pip-audit's JSON are read from disk or
written here; nothing asks the network.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE_PATH = ROOT / "scripts" / "ci" / "gate.py"
MAKEFILE = (ROOT / "Makefile").read_text()
PILLOW_CVE = "CVE-2026-137940"

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="gate.py needs tomllib")


@pytest.fixture()
def gate():
    spec = importlib.util.spec_from_file_location("ci_gate_audit", GATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tree(tmp_path, pillow="13.0.0"):
    """A checkout whose pyproject.toml and brain lock pin Pillow at `pillow`."""
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "x"\nversion = "0"\ndependencies = ["pillow=={pillow}", "httpx==0.28.1"]\n'
    )
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "brain-lock.txt").write_text(f"pillow=={pillow} \\\n    --hash=sha256:00\n")
    (tmp_path / "scripts" / "ci").mkdir()
    (tmp_path / "scripts" / "ci" / "requirements-tools.txt").write_text("ruff==0.9.0 \\\n    --hash=sha256:00\n")
    return tmp_path


def test_the_repo_ignores_pass(gate):
    assert gate.audit_ignore_problems(MAKEFILE) == []


def test_only_the_pillow_advisory_is_ignored_and_only_where_pillow_is_audited(gate):
    assert gate.AUDIT_IGNORES == {PILLOW_CVE: ("pillow", "13.0.0")}
    calls = [line for line in MAKEFILE.splitlines() if gate.PIP_AUDIT_CALL.search(line)]
    ignoring = {gate.PIP_AUDIT_CALL.search(line).group(1) for line in calls if "--ignore-vuln" in line}
    assert ignoring == {".scratch/ci/pins.txt", "scripts/brain-lock.txt"}
    assert all("--strict" in line.split() for line in calls)
    assert all(gate.IGNORE_VULN.findall(line) in ([], [PILLOW_CVE]) for line in calls)


def test_moving_the_pillow_pin_with_the_ignore_left_fails(gate, tmp_path):
    gate.ROOT = tree(tmp_path, pillow="13.0.1")
    problems = gate.audit_ignore_problems(MAKEFILE)
    assert len(problems) == 2, problems
    assert all("pillow==13.0.1" in p and "remove the ignore" in p for p in problems)
    assert any(".scratch/ci/pins.txt" in p for p in problems)
    assert any("scripts/brain-lock.txt" in p for p in problems)


def test_the_unchanged_pin_passes_in_a_tree(gate, tmp_path):
    gate.ROOT = tree(tmp_path)
    assert gate.audit_ignore_problems(MAKEFILE) == []


def line(target, flags="--strict --ignore-vuln " + PILLOW_CVE):
    return f"\t$(TPY)/pip-audit {flags} --disable-pip -r {target}\n"


@pytest.mark.parametrize(
    "makefile, expected",
    [
        # An advisory nobody listed, or one for another package.
        (line(".scratch/ci/pins.txt", "--strict --ignore-vuln GHSA-xxxx-yyyy-zzzz"), "does not list"),
        # The ignore on a call whose file does not pin Pillow.
        (line("scripts/ci/requirements-tools.txt"), "does not pin pillow"),
        # The strict flag dropped next to an ignore.
        (line(".scratch/ci/pins.txt", "--ignore-vuln " + PILLOW_CVE), "without --strict"),
        # An ignore smuggled outside a pip-audit call (a variable, another tool).
        ("FLAGS := --ignore-vuln " + PILLOW_CVE + "\n" + line(".scratch/ci/pins.txt"), "outside a pip-audit call"),
        # No call ignores a listed advisory any more: the entry is stale.
        (line(".scratch/ci/pins.txt", "--strict"), "drop the entry"),
    ],
)
def test_each_loosening_is_caught(gate, tmp_path, makefile, expected):
    gate.ROOT = tree(tmp_path)
    problems = gate.audit_ignore_problems(makefile)
    assert any(expected in p for p in problems), problems


def report(fix_versions, vid=PILLOW_CVE, aliases=("GHSA-rr9w-vmjp-9cg9",)):
    vuln = {"id": vid, "fix_versions": fix_versions, "aliases": list(aliases), "description": "x"}
    return {"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": [vuln]}], "fixes": []}


def test_no_fixed_release_yet_passes(gate):
    assert gate.advisory_fix_problems(report([])) == []


def test_a_fixed_release_on_pypi_fails_loudly(gate):
    problems = gate.advisory_fix_problems(report(["13.0.1"]))
    assert problems == [
        f"{PILLOW_CVE}: fixed in pillow 13.0.1: bump pillow and remove the ignore (Makefile and AUDIT_IGNORES)"
    ]


def test_the_advisory_is_matched_by_alias(gate):
    assert gate.advisory_fix_problems(report(["13.0.1"], vid="PYSEC-2026-1", aliases=(PILLOW_CVE,))) != []
    assert gate.advisory_fix_problems(report([], vid="PYSEC-2026-1", aliases=(PILLOW_CVE,))) == []


def test_a_withdrawn_advisory_fails(gate):
    problems = gate.advisory_fix_problems({"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": []}]})
    assert problems and "no longer reports it" in problems[0]


def test_pip_audit_errors_fail(gate, tmp_path, monkeypatch):
    gate.ROOT = tree(tmp_path)

    class Res:
        returncode, stdout, stderr = 2, "", "network down"

    monkeypatch.setattr(gate.subprocess, "run", lambda *a, **k: Res())
    assert gate.check_advisories("pip-audit") == ["pip-audit exited 2: network down"]
