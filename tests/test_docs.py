"""The docs describe the code that's here."""

import inspect
import re
import textwrap
from pathlib import Path

import click
import pytest
import yaml

import tiller
from tiller import builders, cli, transforms
from tiller.render import render_pipeline
from tiller.starlark_loader import evaluate_all_targets

ROOT = Path(__file__).resolve().parent.parent
DOCS = {str(p.relative_to(ROOT)): p.read_text() for p in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]}

HELPERS = ["http_probe", "pvc_mount", "configmap_mount", "secret_mount", "merge_mounts"]
TYPES = ["ImageRef", "FileRef", "K8sSecretKeyRef", "K8sFieldRef", "ManagedResource"]
SIGNED = sorted(tiller.BUILDER_NAMES) + HELPERS + TYPES


def signature_block(name: str) -> str:
    """A function's signature, as docs/builtins.md shows it."""
    params = []
    keyword_only = False
    for param in inspect.signature(getattr(tiller, name)).parameters.values():
        if param.kind is param.KEYWORD_ONLY and not keyword_only and name not in tiller.BUILDER_NAMES:
            params.append("*")
        keyword_only = keyword_only or param.kind is param.KEYWORD_ONLY
        if param.kind is param.VAR_POSITIONAL:
            params.append(f"*{param.name}")
        elif param.default is param.empty:
            # ManagedResource's optional fields are built by a default_factory.
            params.append(param.name)
        elif "factory" in repr(param.default):
            params.append(f"{param.name} = None")
        else:
            params.append(f"{param.name} = {param.default!r}".replace("'", '"'))
    line = f"{name}({', '.join(params)})"
    if len(line) > 88:
        line = f"{name}(\n{textwrap.indent(_wrap(params), '    ')}\n)"
    return f"```python\n{line}\n```"


def _wrap(params: list[str]) -> str:
    lines = [""]
    for param in params:
        item = param + ","
        if lines[-1] and len(lines[-1]) + 1 + len(item) > 84:
            lines.append("")
        lines[-1] = f"{lines[-1]} {item}".strip()
    return "\n".join(lines)


@pytest.mark.parametrize("name", SIGNED)
def test_reference_has_the_real_signature(name):
    assert signature_block(name) in DOCS["docs/builtins.md"]


def _transform_names() -> list[str]:
    public = [n for n, f in vars(transforms).items() if inspect.isfunction(f) and f.__module__ == transforms.__name__]
    return [n for n in public if not n.startswith("_")] + ["prepare_applyset"]


def test_every_transform_is_documented():
    assert [n for n in _transform_names() if f"`{n}" not in DOCS["docs/pipeline.md"]] == []


def _options() -> list[tuple[str, str]]:
    return [
        (command.name, max(param.opts, key=len))
        for command in cli.main.commands.values()
        for param in command.params
        if isinstance(param, click.Option)
    ]


@pytest.mark.parametrize("command,option", _options())
def test_every_option_is_documented(command, option):
    text = DOCS["docs/cli.md"]
    section = text.split(f"\n## `tiller {command}", 1)[1].split("\n## ", 1)[0]
    shared = text.split("\n## Shared options", 1)[1].split("\n## ", 1)[0]
    in_shared = any(option in row and f"`{command}`" in row for row in shared.splitlines())
    assert f"`{option}" in section or in_shared


@pytest.mark.parametrize("command,option", _options())
def test_shared_options_name_only_commands_that_have_them(command, option):
    shared = DOCS["docs/cli.md"].split("\n## Shared options", 1)[1].split("\n## ", 1)[0]
    have = {c for c, o in _options() if o == option}
    for row in shared.splitlines():
        if row.startswith(f"| `{option}"):
            assert set(re.findall(r"`([a-z-]+)`", row.rsplit("|", 2)[1])) == have


def _anchors(text: str) -> set[str]:
    headings = re.findall(r"^#+ (.+)$", text, flags=re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


@pytest.mark.parametrize("doc", sorted(DOCS))
def test_links_resolve(doc):
    for target in re.findall(r"\]\((?!https?://)([^)]+)\)", DOCS[doc]):
        path, _, anchor = target.partition("#")
        file = (ROOT / doc).parent / path if path else ROOT / doc
        if file.resolve().is_relative_to(ROOT / "examples" / "bazel"):
            continue  # Another workspace, so Bazel doesn't put it in the sandbox.
        assert file.exists(), target
        if anchor:
            assert anchor in _anchors(file.read_text()), target


def _tillerfiles() -> list[str]:
    """The blocks marked ```python tillerfile, which can be run as they are."""
    return [b for text in DOCS.values() for b in re.findall(r"```python tillerfile\n(.*?)```", text, flags=re.S)]


@pytest.mark.parametrize("source", _tillerfiles(), ids=lambda s: s.split("\n", 1)[0][:40])
def test_whole_tillerfiles_evaluate(source, tmp_path):
    path = tmp_path / "Tillerfile"
    path.write_text(source)
    assert evaluate_all_targets(path, workspace_root=ROOT / "examples")


def test_whole_tillerfiles_were_found():
    assert _tillerfiles()


def test_pipeline_example_scopes_selectors_that_tiller_does_not(tmp_path):
    """docs/pipeline.md: the budget and policy only match the release's own pods."""
    section = DOCS["docs/pipeline.md"].split("\n### Selectors\n", 1)[1]
    source = re.search(r"```python tillerfile\n(.*?)```", section, flags=re.S)[1]
    (tmp_path / "Tillerfile").write_text(source)
    manifests = list(yaml.safe_load_all(render_pipeline(str(tmp_path / "Tillerfile"), workspace_root=tmp_path)))
    by_kind = {m["kind"]: m["spec"] for m in manifests}
    pods = by_kind["Deployment"]["template"]["metadata"]["labels"]
    selectors = [by_kind["PodDisruptionBudget"]["selector"], by_kind["NetworkPolicy"]["podSelector"]]
    for selector in selectors:
        assert selector["matchLabels"]["tiller.tirefireind.us/release"] == "shop-staging"
        assert selector["matchLabels"].items() <= pods.items()


def test_only_the_secret_functions_are_redacted(tmp_path, monkeypatch):
    """docs/tillerfile.md: a secret from anywhere else is printed in full."""
    monkeypatch.setenv("TOKEN", "from-env")
    (tmp_path / "Tillerfile").write_text("""
creds = secret(name = "creds", data = {
    "input": input("password"),
    "env": env_secret("TOKEN"),
    "literal": literal_secret("from-literal"),
})
apply([applyset(name = "app", namespace = "app", resources = [creds])])
""")
    out = render_pipeline(str(tmp_path / "Tillerfile"), workspace_root=tmp_path, inputs={"password": "from-input"})
    assert yaml.safe_load(out)["stringData"] == {"input": "from-input", "env": "redacted", "literal": "redacted"}


def test_builders_and_helpers_are_all_listed():
    public = {
        n
        for n, f in vars(builders).items()
        if inspect.isfunction(f) and f.__module__ == builders.__name__ and not n.startswith("_")
    }
    assert public == tiller.BUILDER_NAMES | set(HELPERS)
