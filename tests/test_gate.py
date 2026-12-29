"""Exercise the gate in an empty checkout without network access or nested pytest."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def clean_gate(tmp_path_factory: pytest.TempPathFactory) -> subprocess.CompletedProcess[str]:
    root = tmp_path_factory.mktemp("gate")
    scripts = root / "scripts"
    scripts.mkdir()
    shutil.copy(Path(__file__).parents[1] / "scripts/test.sh", scripts)
    for tool in ("bash", "dirname", "mkdir", "cp"):
        executable = shutil.which(tool)
        assert executable, f"Missing {tool}"
        (root / tool).symlink_to(executable)

    # Only the new environment can install dependencies and run the suite.
    python = root / "python3"
    python.write_text("""#!/bin/sh
set -eu
case "$0:$*" in
    *python3:"-m venv .venv")
        mkdir -p .venv/bin
        cp "$0" .venv/bin/python ;;
    *.venv/bin/python:*pip*install*requirements-dev.txt)
        echo installed > .venv/ready ;;
    *.venv/bin/python:"-m pytest -q")
        test -f .venv/ready
        exit 42 ;;
    *) exit 1 ;;
esac
""")
    python.chmod(0o755)
    return subprocess.run(
        [scripts / "test.sh"], cwd=root, env={"PATH": str(root)},
        capture_output=True, text=True, timeout=10,
    )


def test_gate_bootstraps_local_dependencies_and_propagates_failure(
    clean_gate: subprocess.CompletedProcess[str],
) -> None:
    assert clean_gate.returncode == 42, clean_gate.stderr
