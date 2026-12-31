"""The in-repo exclusivity index.

Evaluates Tillerfile deploy targets and computes each release's exclusive-claim
set, so conflicts can be detected and a ``tiller stage`` swap can find its
permanent peer — entirely from the rendered graphs in the repo. Live-cluster
state is never consulted here; detection is scoped to the in-repo graphs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tiller.exclusivity import ReleaseClaims, release_exclusive_keys
from tiller.loader import _find_workspace_root
from tiller.render import resolve_target_path
from tiller.starlark_loader import evaluate_all_targets

_SKIP_DIRS = {".git", ".jj", ".tmp", ".claude", "bazel-out", "node_modules"}


@dataclass(frozen=True)
class IndexedRelease:
    """One release as seen in the repo, with its derived exclusive claims."""

    name: str
    lifecycle: str
    ttl: str | None
    namespace: str
    target: str
    keys: frozenset[str]

    @property
    def claims(self) -> ReleaseClaims:
        return ReleaseClaims(name=self.name, lifecycle=self.lifecycle, keys=self.keys)


def discover_tillerfiles(workspace_root: Path) -> list[Path]:
    """Every Tillerfile in the repo, skipping scratch / vcs / bazel dirs."""
    result = []
    for tf in workspace_root.rglob("Tillerfile"):
        parts = tf.relative_to(workspace_root).parts
        if set(parts) & _SKIP_DIRS or any(p.startswith("bazel-") for p in parts):
            continue
        result.append(tf)
    return sorted(result)


def index_target(
    target: str | Path,
    *,
    workspace_root: Path,
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
) -> tuple[list[IndexedRelease], str | None]:
    """Evaluate one Tillerfile's whole bundle into IndexedReleases.

    Returns ``(releases, error)``. A Tillerfile that can't be evaluated (e.g. a
    required input with no default) yields ``([], "<target>: <reason>")`` so the
    caller can warn-and-skip rather than abort the whole index.
    """
    try:
        path = target if isinstance(target, Path) else resolve_target_path(str(target), workspace_root=workspace_root)
        results = evaluate_all_targets(
            path,
            input_values=inputs,
            workspace_root=workspace_root,
            secret_mode="redacted",
            pins=pins or {},
        )
    except Exception as e:  # noqa: BLE001 — surfaced to the caller as a skip reason
        return [], f"{target}: {e}"

    out = [
        IndexedRelease(
            name=config.name,
            lifecycle=config.lifecycle,
            ttl=config.ttl,
            namespace=config.namespace,
            target=str(target),
            keys=frozenset(release_exclusive_keys(graph.resources)),
        )
        for graph, config in results
    ]
    return out, None


def build_index(
    targets: list[str] | None = None,
    *,
    workspace_root: Path | None = None,
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
) -> tuple[list[IndexedRelease], list[str]]:
    """Index the given targets, or discover every Tillerfile in the repo.

    Returns ``(releases, errors)`` where errors are human-readable skip reasons.
    """
    ws = workspace_root or _find_workspace_root(Path.cwd())
    paths: list[str | Path] = list(targets) if targets else list(discover_tillerfiles(ws))

    releases: list[IndexedRelease] = []
    errors: list[str] = []
    for t in paths:
        rels, err = index_target(t, workspace_root=ws, inputs=inputs, pins=pins)
        if err:
            errors.append(err)
        releases.extend(rels)
    return releases, errors
