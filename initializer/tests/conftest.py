import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# Logs its arguments and fails a call whose arguments contain FAKE_GH_REFUSES. Only the folder spa-react-python is a
# clone of the template, only the repository "taken" exists, and a new one is a clone of FAKE_GH_REMOTE.
FAKE_GH = """#!/bin/sh
echo "$*" >> "$FAKE_GH_LOG"
case "$*" in
  *"$FAKE_GH_REFUSES"*) echo "gh: Upgrade to GitHub Pro (HTTP 403)" >&2; exit 1 ;;
  *full_name*) [ "${PWD##*/}" = spa-react-python ] && echo trackness/spa-react-python || echo "Verify-Owner/${PWD##*/}" ;;
  "repo view "*) [ "$3" = taken ] ;;
  "repo create "*) git clone -q "$FAKE_GH_REMOTE" "$3" ;;
esac
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, text=True).stdout


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path_factory) -> Path:
    """Keep the developer's git configuration out of every result and every git and gh off the network; return the fake gh's log."""
    # a git hook exports GIT_DIR and GIT_INDEX_FILE, which would aim every test's git at the developer's repository
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    home = tmp_path_factory.mktemp("home")
    (home / "gitconfig").write_text("[user]\n\tname = Test User\n\temail = test@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    (home / "bin").mkdir()
    (home / "bin/gh").write_text(FAKE_GH)
    (home / "bin/gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{home / 'bin'}{os.pathsep}{os.environ['PATH']}")
    (home / "gh.log").touch()
    monkeypatch.setenv("FAKE_GH_LOG", str(home / "gh.log"))
    monkeypatch.setenv("FAKE_GH_REFUSES", "nothing")
    return home / "gh.log"


@pytest.fixture
def remote(monkeypatch, tmp_path_factory) -> Path:
    """The repository GitHub makes from the template."""
    path = tmp_path_factory.mktemp("github") / "remote.git"
    git(path.parent, "init", "-q", "--bare", "--initial-branch=main", str(path))
    monkeypatch.setenv("FAKE_GH_REMOTE", str(path))
    return path


@pytest.fixture
def template(tmp_path, remote) -> Path:
    """A clone of the template: the checkout under test, uncommitted changes included."""
    dest = tmp_path / "spa-react-python"
    for relative in git(REPO_ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")[:-1]:
        if (REPO_ROOT / relative).is_file():
            (dest / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / relative, dest / relative)
    git(dest, "init", "-q", "--initial-branch=main")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "Initial commit")
    git(dest, "push", "-q", str(remote), "main")
    return dest
