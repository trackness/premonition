"""Turn a clone of a repository made from this template into a new React + FastAPI application (standard library only)."""

import re
import subprocess
import sys
from pathlib import Path

TEMPLATE = "trackness/spa-react-python"
# What init deletes; every other tracked file is the application's.
TEMPLATE_ONLY = ("initializer", ".taskrc.yml", "LICENSE", "SECURITY.md")
BLOCK = re.compile(r"^[ \t]*(?:#|<!--) >>> template(?: -->)?\n.*?^[ \t]*(?:#|<!--) <<< template(?: -->)?\n", re.MULTILINE | re.DOTALL)


def rename(text: str, repository: str) -> str:
    """Give text the application's image, name and slug, but leave the template's own trackness/spa-react-python."""
    name = repository.split("/")[1]
    # https://packaging.python.org/en/latest/specifications/name-normalization/
    slug = re.sub(r"[-_.]+", "-", name).lower()
    new = {f"ghcr.io/{TEMPLATE}": f"ghcr.io/{repository.lower()}", "SPA React Python": name, "spa-react-python": slug}
    # one pass, so a new identity that contains an old one is never replaced again
    return re.sub(rf"ghcr\.io/{TEMPLATE}|SPA React Python|(?<!trackness/)spa-react-python", lambda match: new[match[0]], text)


def main(repository: str) -> None:
    subprocess.run(["git", "rm", "-r", "-q", "--", *TEMPLATE_ONLY], check=True)
    grep = ["git", "grep", "-lIz", "-e", "spa-react-python", "-e", "SPA React Python", "-e", ">>> template"]
    for path in subprocess.run(grep, check=True, stdout=subprocess.PIPE, text=True).stdout.split("\0")[:-1]:
        file = Path(path)
        file.write_text(rename(BLOCK.sub("", file.read_text()), repository))


if __name__ == "__main__":
    main(sys.argv[1])
