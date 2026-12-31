"""Every example renders exactly what its expected.yaml says.

After an intended change, regenerate one from inside examples/:

    tiller render web --all-targets > web/expected.yaml
"""

from pathlib import Path

import pytest

from tiller.index import build_index
from tiller.render import render_all_targets

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
# examples/bazel is a workspace of its own. Bazel tests it.
TILLERFILES = [tf for tf in sorted(EXAMPLES.rglob("Tillerfile")) if tf.relative_to(EXAMPLES).parts[0] != "bazel"]


def test_examples_are_present():
    """An empty list would make every other test here pass by not running."""
    assert len(TILLERFILES) >= 9


@pytest.mark.parametrize("tillerfile", TILLERFILES, ids=lambda tf: str(tf.parent.relative_to(EXAMPLES)))
def test_example_renders_as_expected(tillerfile):
    rendered = render_all_targets(str(tillerfile), workspace_root=EXAMPLES)
    assert "---\n".join(output for output, _config in rendered) == (tillerfile.parent / "expected.yaml").read_text()


def test_policy_rejects_a_workload_without_limits(tmp_path):
    """The transform infra/policy.py defines does what its docstring says."""
    tillerfile = tmp_path / "Tillerfile"
    tillerfile.write_text("""
load("//infra:policy", "house_pipeline")
web = deployment(name = "web", image = "example.com/web")
apply([applyset(name = "app", namespace = "app", resources = [web], pipeline = house_pipeline())])
""")
    with pytest.raises(ValueError, match="Deployment/app-web has no memory limit"):
        render_all_targets(str(tillerfile), workspace_root=EXAMPLES)


def test_gpu_examples_claim_the_same_gpu():
    releases, errors = build_index(["gpu", "gpu/staging"], workspace_root=EXAMPLES)
    assert not errors
    assert {(r.name, r.lifecycle, tuple(r.keys)) for r in releases} == {
        ("llm", "permanent", ("gpu-vram:gpu-1",)),
        ("llm-staging", "ephemeral", ("gpu-vram:gpu-1",)),
    }
