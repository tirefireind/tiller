"""Runs a real `tiller_deliver` script the way `bazel run` does: from the runfiles
tree, with BUILD_WORKSPACE_DIRECTORY naming the checkout."""

import json
import os
import subprocess
from pathlib import Path

import pytest

# Not resolved: in the runfiles tree this file is a symlink, and the script its neighbor.
SCRIPT = Path(__file__).parent / "deliver_testdata.sh"

if "TEST_SRCDIR" not in os.environ:
    pytest.skip("needs the script Bazel builds", allow_module_level=True)


def _deliver(checkout, **env):
    env = {
        "PATH": os.environ["PATH"],
        "RUNFILES_DIR": os.environ["TEST_SRCDIR"],
        "BUILD_WORKSPACE_DIRECTORY": str(checkout),
        **env,
    }
    out = subprocess.run([SCRIPT], env=env, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.fixture
def checkout(tmp_path):
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), *ident, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    return tmp_path


def test_records_the_checkouts_commit(checkout):
    head = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    assert _deliver(checkout)["git_sha"] == head.stdout.strip()


def test_an_explicit_commit_wins(checkout):
    assert _deliver(checkout, DELIVERATOR_GIT_SHA="abc123")["git_sha"] == "abc123"


def test_names_a_tillerfile_other_than_the_packages_own(checkout):
    assert _deliver(checkout)["tillerfile"].endswith("bazel/testdata/Canary.Tillerfile")
