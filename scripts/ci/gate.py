#!/usr/bin/env python3
"""Small checks of the CI gate (make ci) that no off-the-shelf tool does. Stdlib only.

    python3 scripts/ci/gate.py pins [--out FILE]   every Python dependency is pinned exactly;
                                                   writes them (markers dropped) for pip-audit
    python3 scripts/ci/gate.py audit-ignores [--pip-audit PATH]
                                                   each --ignore-vuln in make ci-deps is listed in
                                                   AUDIT_IGNORES and its package is still pinned at
                                                   the affected version; with --pip-audit, the
                                                   advisory still names no fixed release
    python3 scripts/ci/gate.py leaks               no machine paths or personal emails in tracked text files
    python3 scripts/ci/gate.py conflicts           no merge conflict markers in any tracked text file
    python3 scripts/ci/gate.py workflows           workflow policy: no pull_request_target, actions
                                                   pinned by commit, read-only token by default,
                                                   a timeout on every job, no continue-on-error

Exit code 0 when the check passes, 1 with one line per problem otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------- pins
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([A-Za-z0-9.+!-]+)$")


def pyproject_pins() -> tuple[list[str], list[str]]:
    """(problems, `name==version` lines) for every requirement in pyproject.toml."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    reqs = list(data["project"].get("dependencies", []))
    for extra in data["project"].get("optional-dependencies", {}).values():
        reqs += extra
    reqs += data.get("build-system", {}).get("requires", [])
    problems, lines = [], []
    for req in reqs:
        spec = req.split(";", 1)[0].strip()
        m = PIN.match(spec.replace(" ", ""))
        if not m:
            problems.append(f"pyproject.toml: not pinned to an exact version: {req}")
            continue
        line = f"{m.group(1)}=={m.group(3)}"
        if line not in lines:
            lines.append(line)
    return problems, lines


def pins(out: Path | None) -> list[str]:
    """Every requirement in pyproject.toml (runtime, build and every extra) must be `name==version`."""
    problems, lines = pyproject_pins()
    if out and not problems:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(line + "\n" for line in sorted(lines, key=str.lower)))
    return problems


# ---------------------------------------------------------------- audit ignores
# Advisories `make ci-deps` lets pip-audit skip, each tied to the one package
# and version it affects. An ignore stands only on a pip-audit call whose file
# pins that package at that version, and only while the advisory names no
# fixed release: the bump that ships the fix fails here until the ignore goes.
AUDIT_IGNORES: dict[str, tuple[str, str]] = {
    # GHSA-rr9w-vmjp-9cg9: ImageMath integer division crash on INT32_MIN / -1
    # (a crafted mode I TIFF). Fixed upstream in python-pillow/Pillow#10641,
    # in no release yet; Freefall never uses ImageMath (public #2860).
    # Remove together with the Pillow bump once a release with the fix ships.
    "CVE-2026-137940": ("pillow", "13.0.0"),
}
GENERATED_PINS = ".scratch/ci/pins.txt"  # what `gate.py pins --out` writes in make ci-deps
PIP_AUDIT_CALL = re.compile(r"/pip-audit\s.*\s-r\s+([^\s;]+)")
IGNORE_VULN = re.compile(r"--ignore-vuln(?:\s+|=)(\S+)")
LOCK_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([A-Za-z0-9.+!-]+)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def file_pins(rel: str) -> dict[str, str]:
    """name -> version in one file pip-audit reads (the generated pins come from pyproject.toml)."""
    if rel == GENERATED_PINS:
        lines = pyproject_pins()[1]
    else:
        path = ROOT / rel
        lines = path.read_text().splitlines() if path.is_file() else []
    found = {}
    for line in lines:
        m = LOCK_PIN.match(line.strip())
        if m:
            found[_norm(m.group(1))] = m.group(2)
    return found


def audit_ignore_problems(makefile: str, ignores: dict[str, tuple[str, str]] = AUDIT_IGNORES) -> list[str]:
    """Offline: every --ignore-vuln in the Makefile is listed in `ignores`, sits on a --strict
    pip-audit call whose file pins the affected package at the affected version, and every
    listed advisory is still ignored somewhere."""
    problems, used = [], set()
    for i, line in enumerate(makefile.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        ids = IGNORE_VULN.findall(line)
        call = PIP_AUDIT_CALL.search(line)
        if "--ignore-vuln" in line and (not call or len(ids) != line.count("--ignore-vuln")):
            problems.append(f"Makefile:{i}: --ignore-vuln outside a pip-audit call on one file: {line.strip()}")
            continue
        if not call:
            continue
        if "--strict" not in line.split():
            problems.append(f"Makefile:{i}: pip-audit without --strict: {line.strip()}")
        pinned = file_pins(call.group(1)) if ids else {}
        for vid in ids:
            if vid not in ignores:
                problems.append(f"Makefile:{i}: ignores {vid}, which gate.py AUDIT_IGNORES does not list")
                continue
            used.add(vid)
            pkg, affected = ignores[vid]
            have = pinned.get(_norm(pkg))
            if have is None:
                problems.append(f"Makefile:{i}: ignores {vid} on {call.group(1)}, which does not pin {pkg}")
            elif have != affected:
                problems.append(
                    f"Makefile:{i}: {call.group(1)} pins {pkg}=={have}, but {vid} is ignored for {pkg}=={affected}:"
                    f" remove the ignore (Makefile and AUDIT_IGNORES) together with the {pkg} bump"
                )
    for vid in sorted(set(ignores) - used):
        problems.append(f"gate.py AUDIT_IGNORES lists {vid}, but no pip-audit call ignores it: drop the entry")
    return problems


def advisory_fix_problems(report: dict, ignores: dict[str, tuple[str, str]] = AUDIT_IGNORES) -> list[str]:
    """pip-audit's JSON for each ignored `package==version`, audited without the ignore:
    an ignored advisory that now names a fixed release, or is gone, fails."""
    seen: dict[str, list[str]] = {}
    for dep in report.get("dependencies", []):
        for v in dep.get("vulns", []):
            for vid in [v.get("id"), *v.get("aliases", [])]:
                seen.setdefault(vid, []).extend(v.get("fix_versions") or [])
    problems = []
    for vid, (pkg, affected) in sorted(ignores.items()):
        if vid not in seen:
            problems.append(f"{vid}: pip-audit no longer reports it for {pkg}=={affected}: remove the ignore")
        elif seen[vid]:
            fixed = ", ".join(sorted(set(seen[vid])))
            problems.append(
                f"{vid}: fixed in {pkg} {fixed}: bump {pkg} and remove the ignore (Makefile and AUDIT_IGNORES)"
            )
    return problems


def check_advisories(pip_audit: str) -> list[str]:
    """Ask pip-audit (the network, as in make ci-deps) about each ignored version on its own."""
    if not AUDIT_IGNORES:
        return []
    req = ROOT / ".scratch" / "ci" / "audit-ignores.txt"
    req.parent.mkdir(parents=True, exist_ok=True)
    req.write_text("".join(f"{p}=={v}\n" for p, v in sorted(set(AUDIT_IGNORES.values()))))
    cmd = [pip_audit, "--progress-spinner", "off", "--no-deps", "--disable-pip", "--format", "json", "-r", str(req)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode not in (0, 1):  # 1: vulnerabilities found, which is expected here
        return [f"pip-audit exited {res.returncode}: {res.stderr.strip()[-300:]}"]
    try:
        report = json.loads(res.stdout)
    except ValueError:
        return [f"pip-audit printed no JSON: {res.stdout.strip()[:300]}"]
    return advisory_fix_problems(report)


def audit_ignores(pip_audit: str | None) -> list[str]:
    problems = audit_ignore_problems((ROOT / "Makefile").read_text())
    if pip_audit and not problems:
        problems += check_advisories(pip_audit)
    return problems


# ---------------------------------------------------------------- leaks
# A home folder of a real machine, and an email that is not a placeholder or
# a GitHub noreply address. The same rules the public tree is exported under.
MACHINE_PATH = re.compile(
    r"/Users/(?!Shared\b)[A-Za-z0-9._-]+|/home/[a-z][a-z0-9._-]+|[A-Z]:\\{1,2}Users\\{1,2}(?!runneradmin\b)\w+"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z][\w.-]*")
EMAIL_OK = re.compile(r"@(example\.(com|org|net)|users\.noreply\.github\.com)$")
SKIP_DIRS = ("docs/",)  # the website: generated from a template the export already scanned


def tracked_text_files(skip: tuple[str, ...] = SKIP_DIRS) -> list[Path]:
    res = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True)
    files = []
    for rel in res.stdout.decode().split("\0"):
        if not rel or (skip and rel.startswith(skip)):
            continue
        p = ROOT / rel
        if p.is_file() and not p.is_symlink():
            files.append(p)
    return files


def leaks() -> list[str]:
    problems = []
    for p in tracked_text_files():
        try:
            text = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue  # binary
        rel = p.relative_to(ROOT)
        for i, line in enumerate(text.splitlines(), start=1):
            if MACHINE_PATH.search(line):
                problems.append(f"{rel}:{i}: machine path: {line.strip()[:160]}")
            for m in EMAIL.finditer(line):
                if not EMAIL_OK.search(m.group(0)):
                    problems.append(f"{rel}:{i}: email: {line.strip()[:160]}")
    return problems


# ---------------------------------------------------------------- conflicts
# The lines git writes around a conflict: `<<<<<<< ours`, `||||||| base`
# (diff3) and `>>>>>>> theirs`, at the start of a line. A bare `=======` is
# not flagged on its own: Markdown and reStructuredText underline headings
# with it, and it never appears without the other two.
CONFLICT_MARKER = re.compile(r"^(<{7}|\|{7}|>{7})(?: |$)")


def conflict_problems(text: str, rel: str) -> list[str]:
    return [
        f"{rel}:{i}: merge conflict marker: {line.strip()[:80]}"
        for i, line in enumerate(text.splitlines(), start=1)
        if CONFLICT_MARKER.match(line)
    ]


def conflicts() -> list[str]:
    """Every tracked text file, the website under docs/ included."""
    problems = []
    for p in tracked_text_files(skip=()):
        try:
            text = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue  # binary
        problems += conflict_problems(text, str(p.relative_to(ROOT)))
    return problems


# ---------------------------------------------------------------- workflows
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^'\"\s#]+)")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*):")
JOB_KEY = re.compile(r"^  ([A-Za-z_][\w-]*)\s*:(?:\s*(?:#.*)?)$")
READ_ONLY = re.compile(r"^permissions:\s*(\{\s*\}|read-all)?\s*$")


def workflow_problems(path: Path) -> list[str]:
    rel = path.relative_to(ROOT)
    lines = path.read_text().splitlines()
    problems = []
    top_perms: list[str] | None = None
    jobs: dict[str, list[str]] = {}
    section, job = None, None
    for i, line in enumerate(lines, start=1):
        if line.strip().startswith("#") or not line.strip():
            continue
        if "pull_request_target" in line:
            problems.append(f"{rel}:{i}: pull_request_target is not allowed")
        if re.match(r"^\s*continue-on-error:", line):
            problems.append(f"{rel}:{i}: continue-on-error is not allowed (skip the one test instead)")
        m = USES.match(line)
        if m and not m.group(1).startswith("./") and not PINNED.match(m.group(1)):
            problems.append(f"{rel}:{i}: action not pinned by full commit SHA: {m.group(1)}")
        top = TOP_KEY.match(line)
        if top:
            section, job = top.group(1), None
            if section == "permissions":
                top_perms = [line]
            continue
        if section == "permissions" and top_perms is not None:
            top_perms.append(line)
        if section == "jobs":
            jm = JOB_KEY.match(line)
            if jm:
                job = jm.group(1)
                jobs[job] = []
            elif job:
                jobs[job].append(line)
    if top_perms is None:
        problems.append(f"{rel}: no top-level permissions (want contents: read or {{}})")
    else:
        head = top_perms[0]
        body = [l.strip() for l in top_perms[1:]]
        if not (READ_ONLY.match(head) and (body == [] or all(re.fullmatch(r"[\w-]+:\s*(read|none)", b) for b in body))):
            problems.append(f"{rel}: top-level permissions must be read-only: {' '.join([head.strip(), *body])}")
    for name, body in jobs.items():
        if not any(re.match(r"^    timeout-minutes:\s*\d+", l) for l in body):
            problems.append(f"{rel}: job {name} has no timeout-minutes")
    return problems


def workflows() -> list[str]:
    files = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    if not files:
        return ["no workflows found in .github/workflows"]
    problems = []
    for f in files:
        problems += workflow_problems(f)
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pins")
    p.add_argument("--out", type=Path)
    a = sub.add_parser("audit-ignores")
    a.add_argument("--pip-audit", help="also ask this pip-audit whether an ignored advisory has a fix")
    sub.add_parser("leaks")
    sub.add_parser("conflicts")
    sub.add_parser("workflows")
    args = ap.parse_args(argv)
    if args.cmd == "pins":
        problems = pins(args.out)
    elif args.cmd == "audit-ignores":
        problems = audit_ignores(args.pip_audit)
    elif args.cmd == "leaks":
        problems = leaks()
    elif args.cmd == "conflicts":
        problems = conflicts()
    else:
        problems = workflows()
    for line in problems:
        print(line)
    print(f"{args.cmd}: " + ("ok" if not problems else f"{len(problems)} problem(s)"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
