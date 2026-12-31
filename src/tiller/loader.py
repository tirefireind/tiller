"""Tillerfile support utilities.

Provides shared infrastructure used by the Starlark evaluation engine
(starlark_loader.py):
- Python sandbox (SAFE_BUILTINS) for loading .py policy files via load()
- _TillerfileContext, ApplyTarget, InputDecl data structures
- Workspace root discovery (_find_workspace_root)
- Input parsing and coercion
- Symbol table builders (_tiller_types, _tiller_builders_unwrapped)

The main evaluation entry point is starlark_loader.evaluate_tillerfile().
"""

from __future__ import annotations

import io
import tokenize as _tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tiller import BUILDER_NAMES, builders, transforms
from tiller.applyset import prepare_applyset
from tiller.model import ManagedResource, Ref, ResourceGraph
from tiller.secrets import SecretMode
from tiller.transforms import Transform
from tiller.types import (
    ImageRef,
    K8sFieldRef,
    K8sSecretKeyRef,
    ReleaseConfig,
)

_MISSING = object()

SAFE_BUILTINS = {
    "True": True,
    "False": False,
    "None": None,
    "len": len,
    "range": range,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "frozenset": frozenset,
    "sorted": sorted,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "min": min,
    "max": max,
    "abs": abs,
    "sum": sum,
    "isinstance": isinstance,
    "hasattr": hasattr,
    "getattr": getattr,
    "print": print,
    # Exception types needed for try/except
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "KeyError": KeyError,
    "IndexError": IndexError,
    "AttributeError": AttributeError,
    "NameError": NameError,
    "RuntimeError": RuntimeError,
    "StopIteration": StopIteration,
    "FileNotFoundError": FileNotFoundError,
    "OSError": OSError,
}


def _check_implicit_string_concat(source: str, filename: str) -> None:
    """Reject implicit string concatenation (adjacent string literals).

    Scans tokens for two consecutive STRING tokens with no operator between them.
    Explicit concatenation with + is fine.
    """
    try:
        tokens = list(_tokenize.generate_tokens(io.StringIO(source).readline))
    except _tokenize.TokenError:
        return  # Let compile() report syntax errors

    prev_string = None  # (token, row, col)
    for tok in tokens:
        if tok.type in (
            _tokenize.NEWLINE,
            _tokenize.NL,
            _tokenize.COMMENT,
            _tokenize.INDENT,
            _tokenize.DEDENT,
            _tokenize.ENCODING,
        ):
            continue

        if tok.type == _tokenize.STRING:
            if prev_string is not None:
                ptok, prow, pcol = prev_string
                raise SyntaxError(
                    f"Implicit string concatenation is not allowed in Tillerfiles. "
                    f"Use explicit + operator or a single string.\n"
                    f"  {filename}:{prow}: {ptok.string}\n"
                    f"  {filename}:{tok.start[0]}: {tok.string}"
                )
            prev_string = (tok, tok.start[0], tok.start[1])
        else:
            prev_string = None


@dataclass
class InputDecl:
    """Record of a declared input."""

    name: str
    type: type
    default: Any
    resolved_value: Any


@dataclass
class ApplyTarget:
    """A declared apply() target — an ApplySet to deploy."""

    config: ReleaseConfig
    resources: list[ManagedResource]
    pipeline: list[Transform] | None = None
    core_pipeline: list[Transform] | None = None


@dataclass
class _TillerfileContext:
    """Holds state during Tillerfile evaluation."""

    graph: ResourceGraph  # Pool of all auto-registered resources
    file_path: Path
    workspace_root: Path
    input_values: dict[str, str]
    secret_mode: SecretMode = "redacted"
    # repo -> digest from --pin. Resolved at EVAL time (not just as a
    # post-render manifest walk) so an input(type=ImageRef) comes back as
    # a concrete, pinned string the Tillerfile can str()/concat/embed —
    # the same way onepassword() secrets resolve to plain strings. A
    # rendered Tillerfile already computes on resolved secrets, so it was
    # never a hermetic build; pinning images at eval just makes ImageRefs
    # first-class alongside them.
    pins: dict[str, str] = field(default_factory=dict)
    input_declarations: list[InputDecl] = field(default_factory=list)
    # The Tillerfile's deploy bundle: the applyset()s passed to apply([...]).
    # Only the root Tillerfile's apply([...]) populates this; a load()ed file's
    # apply([...]) is inert (the importer composes its own bundle).
    apply_targets: list[ApplyTarget] = field(default_factory=list)


def _find_workspace_root(start: Path) -> Path:
    """Walk up from start looking for WORKSPACE file, .git or .jj directory."""
    current = start.resolve()
    while True:
        if (current / ".git").exists():
            return current
        if (current / ".jj").exists():
            return current
        if (current / "WORKSPACE").exists():
            return current
        parent = current.parent
        if parent == current:
            raise FileNotFoundError(f"No .git, .jj, or WORKSPACE found above {start}")
        current = parent


def _coerce(raw: str, target_type: type) -> Any:
    """Coerce a raw string value to the target type."""
    if target_type is str:
        return raw
    if target_type is int:
        return int(raw)
    if target_type is bool:
        return raw.lower() in ("true", "1", "yes")
    if target_type is float:
        return float(raw)
    if target_type is ImageRef:
        return _parse_image_string(raw)
    raise ValueError(f"Unsupported input type: {target_type}")


def _parse_image_string(raw: str, default: ImageRef | None = None) -> ImageRef:
    """Parse an image string into an ImageRef.

    Formats:
    - sha256:abc...  -> uses default's repo + digest
    - repo@sha256:abc... -> full ref with digest
    - repo:tag -> tagged ref
    - repo -> repo:latest
    """
    if raw.startswith("sha256:"):
        if default is not None and isinstance(default, ImageRef):
            return ImageRef(repository=default.repository, digest=raw)
        return ImageRef(repository="", digest=raw)
    if "@sha256:" in raw:
        repo, digest = raw.split("@", 1)
        return ImageRef(repository=repo, digest=digest)
    if ":" in raw and not raw.startswith("sha256:"):
        parts = raw.rsplit(":", 1)
        if "/" in parts[-1]:
            return ImageRef(repository=raw)
        return ImageRef(repository=parts[0], tag=parts[1])
    return ImageRef(repository=raw)


def _tiller_types() -> dict[str, Any]:
    """Symbols that are always available in every scope (types, transforms, helpers).

    Used by starlark_loader._load_python_file() to build the Python sandbox
    for .py policy files loaded via load().
    """
    symbols: dict[str, Any] = {}

    # Types
    symbols["ImageRef"] = ImageRef
    symbols["K8sSecretKeyRef"] = K8sSecretKeyRef
    symbols["K8sFieldRef"] = K8sFieldRef
    symbols["ManagedResource"] = ManagedResource
    symbols["Ref"] = Ref

    # Helpers (not builders — no side effects)
    symbols["http_probe"] = builders.http_probe
    symbols["pvc_mount"] = builders.pvc_mount
    symbols["configmap_mount"] = builders.configmap_mount
    symbols["secret_mount"] = builders.secret_mount
    symbols["merge_mounts"] = builders.merge_mounts

    # Transforms
    for name in (
        "discover_implicit_refs",
        "prefix_names",
        "set_namespace",
        "set_tiller_labels",
        "set_recommended_labels",
        "lint_standard_labels",
        "inject_pull_secrets",
        "ensure_namespace_pull_secret",
        "create_namespace",
        "enable_reloader",
        "share_process_namespace",
        "enable_prometheus_scrape",
    ):
        symbols[name] = getattr(transforms, name)

    # ApplySet
    symbols["prepare_applyset"] = prepare_applyset

    return symbols


def _tiller_builders_unwrapped() -> dict[str, Callable]:
    """Raw builder functions (no graph registration).

    Used by starlark_loader._load_python_file() to build the Python sandbox
    for .py policy files loaded via load().
    """
    return {name: getattr(builders, name) for name in BUILDER_NAMES}
