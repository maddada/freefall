"""Public #2629: a look-alike repo copied the README and pointed to a Windows
download that was not Freefall. The README and the site's install section name
the only official download sources, say to check SHA256SUMS, and say where to
report a look-alike."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Dev tree: the public README and site sources; the public tree serves them as
# README.md and docs/ with {{REPO_URL}} filled in.
PUBLIC = ROOT / "scripts" / "public"
README = PUBLIC / "README.md" if PUBLIC.is_dir() else ROOT / "README.md"
SITE = PUBLIC / "site" / "index.html" if PUBLIC.is_dir() else ROOT / "docs" / "index.html"
REPO_URL = r"(?:\{\{REPO_URL\}\}|https://github\.com/[\w.-]+/[\w.-]+)"


@pytest.mark.parametrize("page", [README, SITE], ids=["readme", "site"])
def test_the_install_section_names_the_official_downloads(page):
    text = page.read_text(encoding="utf-8")
    install = text[text.index("Install") :]
    note = install[: install.index("SHA256SUMS") + 400]
    assert "Security" in note and "only official downloads" in note
    assert re.search(REPO_URL + r"/releases", note) and "freefall.run" in note
    assert "SHA256SUMS" in note
    # The installer host the page itself prints ({{SITE_URL}}, the Pages site
    # after the export) is named as official, so the note never tells readers
    # to distrust the command under it.
    hosts = set(re.findall(r"curl -fsSL (\S+)/install\.sh", text))
    assert hosts, "the page prints no install.sh command"
    for host in hosts:
        assert host in note, f"the note does not name the installer host {host}"
    assert re.search(r"look-alike .*" + REPO_URL + r"/issues", note, re.S)
    # Near the top: before the first download link of the section.
    assert install.index("only official downloads") < install.index("/releases/latest/download/")
