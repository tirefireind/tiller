"""Render pipeline: Tillerfile evaluation -> transforms -> YAML.

Secrets resolve during Tillerfile evaluation. Callers pick the resolution
mode when they evaluate: ``tiller render`` uses ``redacted`` so rendered
YAML contains the literal string ``redacted`` wherever a secret source
appeared; ``tiller apply`` and ``tiller diff`` use ``live``.
"""

from pathlib import Path
from typing import Any

import yaml

try:
    import starlark
except ImportError:
    starlark = None

from tiller.loader import _find_workspace_root
from tiller.model import ManagedResource, ResourceGraph
from tiller.secrets import SecretMode
from tiller.starlark_loader import evaluate_all_targets, evaluate_tillerfile
from tiller.types import FileRef, ImageRef, ReleaseConfig


def _tillerfile_at(path: Path) -> Path | None:
    """The Tillerfile a path names, directly or as the directory holding it."""
    if path.is_dir():
        path = path / "Tillerfile"
    return path if path.exists() else None


def resolve_target_path(target: str, *, workspace_root: Path | None = None) -> Path:
    """Resolve a target string to a Tillerfile path.

    - If target contains '/' or ends in 'Tillerfile', treat as the path of a
      Tillerfile, or of the directory holding one
    - Otherwise: search workspace_root/{target}/Tillerfile, then
      workspace_root/*/{target}/Tillerfile (e.g. projects/{target}/Tillerfile)

    If workspace_root is provided, use it directly instead of auto-detecting
    via .git/.jj discovery. This is needed for Bazel sandbox execution.
    """
    if "/" in target or target.endswith("Tillerfile"):
        path = Path(target)
        # A relative file-path target resolves against the workspace root when one
        # is provided — `--workspace-root` anchors it. This matters when the cwd
        # isn't the workspace (e.g. `tiller apply --descriptor` under `bazel run`,
        # whose cwd is the runfiles tree). Fall back to cwd-relative, then absolute.
        if not path.is_absolute() and workspace_root is not None:
            anchored = workspace_root / path
            candidate = _tillerfile_at(anchored)
            if candidate:
                return candidate
            if anchored.is_dir():
                # The workspace has this directory, so the cwd's copy isn't what was meant.
                raise FileNotFoundError(f"Tillerfile not found: {anchored / 'Tillerfile'}")
        candidate = _tillerfile_at(path)
        if candidate:
            return candidate
        raise FileNotFoundError(f"Tillerfile not found: {target}")

    # Workspace-relative package name
    workspace = workspace_root or _find_workspace_root(Path.cwd())

    # Direct: workspace_root / target / Tillerfile
    path = workspace / target / "Tillerfile"
    if path.exists():
        return path

    # Search one level deep: workspace_root / * / target / Tillerfile
    matches = sorted(workspace.glob(f"*/{target}/Tillerfile"))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        locations = [str(m.parent.relative_to(workspace)) for m in matches]
        raise FileNotFoundError(
            f"Ambiguous target {target!r}: found Tillerfiles in {locations}. "
            f"Use a path like '{locations[0]}/Tillerfile' to disambiguate."
        )

    raise FileNotFoundError(
        f"Tillerfile not found for target {target!r}. Searched {workspace / target} and {workspace / '*' / target}."
    )


def resolve_file_refs(resources: list[ManagedResource]) -> None:
    """Resolve FileRef values by reading file contents.

    FileRef paths are absolute (resolved at Tillerfile evaluation time).
    """
    for resource in resources:
        _walk_file_refs(resource.manifest)


def _walk_file_refs(obj: Any) -> None:
    if isinstance(obj, dict):
        for key, val in list(obj.items()):
            if isinstance(val, FileRef):
                with open(val.path) as f:
                    obj[key] = f.read()
            else:
                _walk_file_refs(val)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            if isinstance(item, FileRef):
                with open(item.path) as f:
                    obj[i] = f.read()
            else:
                _walk_file_refs(item)


def pin_images(resources: list[ManagedResource], pins: dict[str, str]) -> None:
    """Apply --pin repo=digest to image refs in manifests.

    Handles both raw image strings (from the builder's `image=` kwarg path,
    which collapses ImageRef to str at build time) and ImageRef values
    embedded directly in a manifest dict (the raw ManagedResource path,
    where an `input(type=ImageRef)` lands in `manifest[...]["image"]` as
    a live ImageRef object).
    """
    if not pins:
        return
    for resource in resources:
        _walk_pin_images(resource.manifest, pins)


def _walk_pin_images(obj: Any, pins: dict[str, str]) -> None:
    if isinstance(obj, dict):
        for key, val in list(obj.items()):
            if key == "image" and isinstance(val, str):
                for repo, digest in pins.items():
                    if val == repo or val.startswith(repo + ":") or val.startswith(repo + "@"):
                        obj[key] = f"{repo}@{digest}"
                        break
            elif key == "image" and isinstance(val, ImageRef):
                for repo, digest in pins.items():
                    if val.repository == repo:
                        obj[key] = ImageRef(repository=repo, digest=digest)
                        break
            else:
                _walk_pin_images(val, pins)
    elif isinstance(obj, list):
        for item in obj:
            _walk_pin_images(item, pins)


# Custom YAML representer for multiline strings
def _str_representer(dumper: yaml.Dumper, data: str) -> yaml.Node:
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


def _imageref_representer(dumper: yaml.Dumper, data: ImageRef) -> yaml.Node:
    """Render ImageRef as the scalar string `str(imageref)`.

    Lets users store an ImageRef as a value anywhere in a manifest
    (not just the `image=` keyword on `deployment()`/`statefulset()`
    etc. where the builder does the conversion inline). Example:
    an `extra_containers=[{"image": some_ref}]` sidecar list composed
    directly in Starlark — without this representer, yaml.dump would
    emit `!!python/object:tiller.types.ImageRef` because the
    starlark-pyo3 boundary auto-unwraps opaques into their wrapped
    types, and default PyYAML representation of a dataclass is the
    `!!python/object` tag shape.

    This is the blanket fix for the class of bug where downstream
    Tillerfiles were forced to type image refs as plain strings
    (losing tag/digest semantics) whenever they composed container
    specs outside the builder functions.
    """
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data))


def _opaque_representer(dumper: yaml.Dumper, data: Any) -> yaml.Node:
    """Refuse to silently emit `<opaque python object>` strings.

    OpaquePythonObject values appear in a manifest when a Starlark caller
    writes something like ``str(IMG)`` (where ``IMG`` is an
    ``input(type=ImageRef)``) — Starlark's ``str()`` on an opaque returns
    the literal string ``"<opaque python object>"``, which then gets
    yaml-dumped verbatim. The original behavior dropped that into the
    manifest with no warning and the operator only noticed when the
    deployment failed to pull an image. Raise instead so the Tillerfile
    author sees the diagnosis immediately.
    """
    raise TypeError(
        "OpaquePythonObject reached the YAML representer. This usually "
        "means a Starlark expression like `str(IMAGE_INPUT)` was embedded "
        "in a raw ManagedResource manifest. Pass the input directly "
        '(`"image": IMAGE_INPUT`) — the ImageRef representer + pin_images '
        "handle unwrapping. If you genuinely need a string, declare the "
        "input as `type=str`."
    )


def render_yaml(resources: list[ManagedResource]) -> str:
    """Serialize ManagedResource manifests to multi-document YAML."""
    dumper = yaml.Dumper
    dumper.add_representer(str, _str_representer)
    dumper.add_representer(ImageRef, _imageref_representer)
    if starlark is not None:
        dumper.add_representer(starlark.OpaquePythonObject, _opaque_representer)
    docs = []
    for r in resources:
        docs.append(yaml.dump(r.manifest, Dumper=dumper, default_flow_style=False, sort_keys=False))
    return "---\n".join(docs)


def render_pipeline(
    target: str,
    *,
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
    secret_mode: SecretMode = "redacted",
    apply_target: str | None = None,
    workspace_root: Path | None = None,
    override_namespace: str | None = None,
) -> str:
    """Full render pipeline. Returns rendered YAML string."""
    yaml_output, _config = render_pipeline_with_config(
        target,
        inputs=inputs,
        pins=pins,
        secret_mode=secret_mode,
        apply_target=apply_target,
        workspace_root=workspace_root,
        override_namespace=override_namespace,
    )
    return yaml_output


def _render_graph(graph: ResourceGraph, pins: dict[str, str] | None) -> str:
    """Validate, order, resolve FileRefs/pins, and serialize one graph to YAML."""
    errors = graph.validate()
    if errors:
        raise ValueError("Validation errors:\n" + "\n".join(f"  - {e}" for e in errors))

    graph.resolve_refs()
    resources = graph.topo_sort()

    resolve_file_refs(resources)
    pin_images(resources, pins or {})

    return render_yaml(resources)


def render_pipeline_with_config(
    target: str,
    *,
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
    secret_mode: SecretMode = "redacted",
    apply_target: str | None = None,
    workspace_root: Path | None = None,
    override_namespace: str | None = None,
) -> tuple[str, ReleaseConfig]:
    """Full render pipeline. Returns (yaml_output, release_config)."""
    path = resolve_target_path(target, workspace_root=workspace_root)
    graph, config = evaluate_tillerfile(
        path,
        input_values=inputs,
        target=apply_target,
        workspace_root=workspace_root,
        secret_mode=secret_mode,
        pins=pins or {},
        override_namespace=override_namespace,
    )

    return _render_graph(graph, pins), config


def render_all_targets(
    target: str,
    *,
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
    secret_mode: SecretMode = "redacted",
    workspace_root: Path | None = None,
    override_namespace: str | None = None,
) -> list[tuple[str, ReleaseConfig]]:
    """Render *every* applyset in a Tillerfile's apply([...]) bundle.

    Returns [(yaml_output, release_config), ...] in bundle order — including
    any applysets composed in via load(). Each tuple is independent so callers
    can apply them under separate ApplySets. Image pins are keyed by
    repository, so a single shared pins dict covers every applyset's images.
    """
    path = resolve_target_path(target, workspace_root=workspace_root)
    results = evaluate_all_targets(
        path,
        input_values=inputs,
        workspace_root=workspace_root,
        secret_mode=secret_mode,
        pins=pins or {},
        override_namespace=override_namespace,
    )
    return [(_render_graph(graph, pins), config) for graph, config in results]
