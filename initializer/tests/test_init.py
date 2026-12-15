import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import REPO_ROOT, git
from init_project import rename

SETTINGS = [
    "api --silent repos/{owner}/{repo}/rulesets --input .github/required-checks.json",
    "api --silent repos/{owner}/{repo}/actions/policies --input .github/lockfile-policy.json",
    "api --silent -X PUT repos/{owner}/{repo}/vulnerability-alerts",
    "api --silent -X PUT repos/{owner}/{repo}/automated-security-fixes",
]


def task(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([shutil.which("task"), *args], cwd=cwd, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_init_creates_the_application_next_to_the_template_and_pushes_it(template, remote, isolated):
    result = task(template, "init", "APP_NAME=My.App", "VISIBILITY=private")
    assert result.returncode == 0, result.stdout
    log = isolated.read_text().splitlines()
    assert "repo create My.App --template trackness/spa-react-python --private --clone" in log
    assert log[-len(SETTINGS):] == SETTINGS
    assert git(template, "status", "--porcelain") == ""
    app = template.parent / "My.App"
    assert not any((app / path).exists() for path in ("initializer", ".taskrc.yml", "LICENSE", "SECURITY.md"))
    left = re.compile(r"^\s*(#|<!--) (>>>|<<<) template|SPA React Python|ghcr\.io/trackness|(?<!trackness/)spa-react-python", re.MULTILINE)
    assert [path for path in git(app, "ls-files").splitlines() if left.search((app / path).read_text(errors="replace"))] == []
    assert "https://github.com/trackness/spa-react-python" in (app / "README.md").read_text()
    assert (REPO_ROOT / "LICENSE").read_text() in (app / "THIRD-PARTY-NOTICES").read_text()
    assert git(app, "status", "--porcelain") == ""
    assert git(remote, "log", "--format=%s", "main") == "feat: initial application\nInitial commit\n"


def test_a_refused_setting_is_named_and_does_not_stop_the_rest(template, remote, monkeypatch):
    monkeypatch.setenv("FAKE_GH_REFUSES", "api --silent")
    result = task(template, "init", "APP_NAME=app", "VISIBILITY=private")
    assert result.returncode == 0, result.stdout
    assert result.stdout.count("README.md says how") == 3
    assert git(remote, "log", "-1", "--format=%s", "main") == "feat: initial application\n"


def test_a_failed_push_says_how_to_finish(template, remote):
    (remote / "hooks/pre-receive").write_text("#!/bin/sh\nexit 1\n")
    (remote / "hooks/pre-receive").chmod(0o755)
    result = task(template, "init", "APP_NAME=app", "VISIBILITY=private")
    assert result.returncode != 0
    assert 'git add -A; git commit -m "feat: initial application"; git push -u origin HEAD' in result.stdout.split("[remote rejected]")[1]
    assert git(template.parent / "app", "log", "-1", "--format=%s") == "feat: initial application\n"


@pytest.mark.parametrize(("name", "message"), [
    ("", "must be letters and digits"),
    ("my app", "must be letters and digits"),
    ("my-app-", "must be letters and digits"),
    ("my-app.git", "must be letters and digits"),
    ("a'b;touch pwned;$(touch pwned)", "must be letters and digits"),
    ("folder", "run `git add -A`, `git commit"),
    ("clone", "Run `task init:here` in it"),
    ("taken", "already have a GitHub repository taken"),
])
def test_init_refuses_a_name_it_cannot_use(template, isolated, name, message):
    (template.parent / "folder").mkdir()
    (template.parent / "clone/initializer").mkdir(parents=True)
    result = task(template, "init", f"APP_NAME={name}", "VISIBILITY=private")
    assert result.returncode != 0 and message in result.stdout
    assert "repo create" not in isolated.read_text()
    assert sorted(path.name for path in template.parent.iterdir()) == ["clone", "folder", "spa-react-python"]


@pytest.mark.parametrize("name", ["init", "init:here"])
def test_each_task_refuses_without_gh_its_sign_in_or_a_git_identity(template, isolated, monkeypatch, name):
    def refusal() -> str:
        result = subprocess.run([executable, name], cwd=template, check=False, capture_output=True, text=True)
        assert result.returncode != 0
        return result.stderr

    executable = shutil.which("task")
    # git otherwise makes up an identity on a machine with a full host name
    (isolated.parent / "gitconfig").write_text("[user]\n\tuseConfigOnly = true\n")
    assert "git config --global user.name" in refusal()
    monkeypatch.setenv("FAKE_GH_REFUSES", "auth status")
    assert "run `gh auth login`" in refusal()
    monkeypatch.setenv("PATH", "")
    assert "run `gh auth login`" in refusal()
    assert "repo create" not in isolated.read_text()


def test_each_task_points_a_clone_of_the_other_kind_to_the_other(template, remote, isolated):
    git(template.parent, "clone", "-q", str(remote), "app")
    assert "run `task init:here`" in task(template.parent / "app", "init").stdout
    assert "run `task init`" in task(template, "init:here").stdout
    assert "repo create" not in isolated.read_text()
    assert git(template, "status", "--porcelain") == git(template.parent / "app", "status", "--porcelain") == ""


@pytest.mark.parametrize(("folder", "untracked", "message"), [("app", "notes.txt", "uncommitted changes"), ("my-app-", None, "must be letters and digits")])
def test_a_refused_init_here_changes_nothing(template, remote, isolated, folder, untracked, message):
    git(template.parent, "clone", "-q", str(remote), folder)
    app = template.parent / folder
    if untracked:
        (app / untracked).write_text("draft\n")
    before = git(app, "status", "--porcelain")
    result = task(app, "init:here")
    assert result.returncode != 0 and message in result.stdout
    assert git(app, "status", "--porcelain") == before
    assert git(app, "log", "--format=%s") == "Initial commit\n"
    assert SETTINGS[0] not in isolated.read_text()


def test_every_template_block_is_closed():
    for path in git(REPO_ROOT, "ls-files", ":!initializer").splitlines():
        markers = re.findall(r"^\s*(?:#|<!--) (>>>|<<<) template(?: -->)?\s*$", (REPO_ROOT / path).read_text(errors="replace"), re.MULTILINE)
        assert markers == [">>>", "<<<"] * (len(markers) // 2), path


@pytest.mark.parametrize(("repository", "renamed"), [
    ("Example-Owner/Example.App__Name", "Example.App__Name ghcr.io/example-owner/example.app__name example-app-name trackness/spa-react-python"),
    ("trackness/my-spa-react-python", "my-spa-react-python ghcr.io/trackness/my-spa-react-python my-spa-react-python trackness/spa-react-python"),
])
def test_rename(repository, renamed):
    assert rename("SPA React Python ghcr.io/trackness/spa-react-python spa-react-python trackness/spa-react-python", repository) == renamed
