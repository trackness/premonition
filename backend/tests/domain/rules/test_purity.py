import ast
from pathlib import Path

import app.domain.rules

ALLOWED = {
    "collections",
    "dataclasses",
    "datetime",
    "enum",
    "math",
    "types",
    "typing",
    "zoneinfo",
}


def test_rules_import_only_the_standard_library():
    rules_dir = Path(app.domain.rules.__file__).parent
    sources = sorted(rules_dir.rglob("*.py"))
    assert sources

    imported: set[str] = set()
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0 and node.module is not None
                imported.add(node.module.split(".")[0])

    assert imported <= ALLOWED
