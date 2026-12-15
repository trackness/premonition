import os
import subprocess

import pytest

NAME = "Verify.Max__Length--Repository-" + "x" * 69  # GitHub's limit, 100 characters


@pytest.mark.parametrize("check", ["check", "image:check"])
def test_initialized_application_passes_its_checks(template, isolated, check):
    subprocess.run(["task", "init", f"APP_NAME={NAME}", "VISIBILITY=private"], cwd=template, check=True)
    application = template.parent / NAME
    print(f"\nInitialized application: {application}")
    # uv run's VIRTUAL_ENV names this project's environment, and an exported DATABASE_PATH would be migrated by setup
    env = {name: value for name, value in os.environ.items() if name not in {"VIRTUAL_ENV", "DATABASE_PATH"}}
    # the application's own checks run the real gh
    env["PATH"] = env["PATH"].removeprefix(f"{isolated.parent / 'bin'}{os.pathsep}")
    subprocess.run(["task", "setup"], cwd=application, env=env, check=True)
    subprocess.run(["task", check], cwd=application, env=env, check=True)
