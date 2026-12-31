"""The exclusivity swap: bring an ephemeral release up by suppressing the
permanent peer(s) it conflicts with, and restore them afterwards.

This replaces hand-rolled ``kubectl scale`` choreography (e.g. a burn-in shell
script). The invariant — "this permanent peer is scaled down because that
ephemeral release holds its exclusive claim" — is recorded *in the cluster* as a
label + annotations on the suppressed workload, not only in the orchestrator's
control flow. So restore is **reconcilable**: ``tiller reconcile-exclusions``
(run on a CronJob) brings the peer back when the ephemeral release is gone or its
TTL has expired, even if the ``tiller stage`` process was SIGKILLed mid-run. The
client-side restore in :func:`stage` is the fast path; the reconcile loop is the
guarantee.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tiller.index import IndexedRelease, build_index, index_target
from tiller.loader import _find_workspace_root
from tiller.render import render_pipeline_with_config

# Recorded on a suppressed workload so the reconcile loop can restore it.
SUPPRESSED_BY_LABEL = "tiller.tirefireind.us/suppressed-by"  # selectable: ephemeral release name
REPLICAS_ANNOTATION = "tiller.tirefireind.us/suppressed-replicas"
DEADLINE_ANNOTATION = "tiller.tirefireind.us/suppressed-deadline"  # ISO-8601 UTC, or ""
RELEASE_LABEL = "tiller.tirefireind.us/release"

_WORKLOAD_KINDS = "deployments,statefulsets"
_RELEASE_KINDS = "deployments,statefulsets,services,configmaps"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_duration(text: str) -> timedelta:
    """Parse a compact duration like ``2h``, ``30m``, ``90s``, ``1d``."""
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    text = text.strip()
    if not text or text[-1] not in units:
        raise ValueError(f"bad duration {text!r} (expected e.g. 2h, 30m, 90s, 1d)")
    return timedelta(seconds=int(text[:-1]) * units[text[-1]])


# ── kubectl plumbing ──────────────────────────────────────────────


class KubectlError(RuntimeError):
    pass


def _kubectl(args: list[str], *, input_: str | None = None, capture: bool = True) -> str:
    cmd = ["kubectl", *args]
    result = subprocess.run(
        cmd,
        input=input_,
        text=True,
        capture_output=capture,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() if capture else ""
        raise KubectlError(f"{' '.join(cmd)} exited {result.returncode}: {detail}")
    return result.stdout if capture else ""


def _get_items(args: list[str]) -> list[dict]:
    out = _kubectl([*args, "-o", "json"])
    doc = json.loads(out)
    return doc.get("items", [doc]) if doc.get("kind", "").endswith("List") else doc.get("items", [])


# ── workload introspection ────────────────────────────────────────


@dataclass
class Workload:
    namespace: str
    kind: str
    name: str
    replicas: int
    labels: dict
    annotations: dict

    @property
    def ref(self) -> str:
        return f"{self.kind.lower()}/{self.name}"


def _to_workload(item: dict) -> Workload:
    meta = item.get("metadata", {})
    return Workload(
        namespace=meta.get("namespace", ""),
        kind=item.get("kind", ""),
        name=meta.get("name", ""),
        replicas=int(item.get("spec", {}).get("replicas", 1)),
        labels=meta.get("labels", {}) or {},
        annotations=meta.get("annotations", {}) or {},
    )


def workloads_for_release(namespace: str, release: str) -> list[Workload]:
    items = _get_items(["get", _WORKLOAD_KINDS, "-n", namespace, "-l", f"{RELEASE_LABEL}={release}"])
    return [_to_workload(i) for i in items]


def release_exists(namespace: str, release: str) -> bool:
    out = _kubectl(["get", _RELEASE_KINDS, "-n", namespace, "-l", f"{RELEASE_LABEL}={release}", "-o", "name"])
    return bool(out.strip())


def suppressed_workloads(namespace: str | None) -> list[Workload]:
    scope = ["-n", namespace] if namespace else ["-A"]
    items = _get_items(["get", _WORKLOAD_KINDS, *scope, "-l", SUPPRESSED_BY_LABEL])
    return [_to_workload(i) for i in items]


# ── suppress / restore primitives ─────────────────────────────────


def suppress_workload(w: Workload, *, by: str, deadline: str, dry_run: bool, log) -> None:
    """Record prior replicas + the suppressing release + TTL deadline on a live
    workload, then scale it to 0. The record survives this process dying."""
    ref = w.ref
    log(f"  suppress {w.namespace}/{ref} (was {w.replicas} replica(s)) for {by}")
    if dry_run:
        return
    _kubectl(
        [
            "annotate",
            "--overwrite",
            "-n",
            w.namespace,
            ref,
            f"{REPLICAS_ANNOTATION}={w.replicas}",
            f"{DEADLINE_ANNOTATION}={deadline}",
        ]
    )
    _kubectl(["label", "--overwrite", "-n", w.namespace, ref, f"{SUPPRESSED_BY_LABEL}={by}"])
    _kubectl(["scale", "-n", w.namespace, ref, "--replicas=0"])


def restore_workload(w: Workload, *, dry_run: bool, log) -> None:
    """Scale a suppressed workload back to its recorded replicas and clear the
    suppression record. Idempotent — safe to call from both stage and reconcile.

    The replica count comes from the recorded annotation when present (the
    reconcile path reads a live, already-suppressed workload), else from the
    captured spec replicas (the stage path holds the pre-suppression object,
    whose annotation it set on the cluster but not on this local copy)."""
    replicas = int(w.annotations.get(REPLICAS_ANNOTATION) or w.replicas or 1)
    ref = w.ref
    log(f"  restore {w.namespace}/{ref} -> {replicas} replica(s)")
    if dry_run:
        return
    _kubectl(["scale", "-n", w.namespace, ref, f"--replicas={replicas}"])
    _kubectl(["annotate", "-n", w.namespace, ref, f"{REPLICAS_ANNOTATION}-", f"{DEADLINE_ANNOTATION}-"])
    _kubectl(["label", "-n", w.namespace, ref, f"{SUPPRESSED_BY_LABEL}-"])


def teardown_release(namespace: str, release: str, *, dry_run: bool, log) -> None:
    log(f"  teardown ephemeral release {release} in {namespace}")
    if dry_run:
        return
    _kubectl(
        [
            "delete",
            f"{_RELEASE_KINDS},servicemonitors",
            "-n",
            namespace,
            "-l",
            f"{RELEASE_LABEL}={release}",
            "--ignore-not-found",
            "--wait=true",
        ],
        capture=False,
    )


def apply_release(output: str, applyset_name: str, namespace: str, *, dry_run: bool) -> None:
    cmd = [
        "apply",
        "-n",
        namespace,
        "--prune",
        f"--applyset=secret/{applyset_name}-applyset",
        "-f",
        "-",
    ]
    if dry_run:
        cmd.append("--dry-run=client")
    env_note = {"KUBECTL_APPLYSET": "true"}
    # apply streams its own output; reuse subprocess directly to set env.
    result = subprocess.run(
        ["kubectl", *cmd],
        input=output,
        text=True,
        env={**_os_environ(), **env_note},
    )
    if result.returncode != 0:
        raise KubectlError(f"kubectl apply for {applyset_name} exited {result.returncode}")


def _os_environ() -> dict:
    return dict(os.environ)


# ── the swap ──────────────────────────────────────────────────────


def _permanent_peers(eph: IndexedRelease, candidates: list[IndexedRelease]) -> list[IndexedRelease]:
    return sorted(
        (c for c in candidates if c.lifecycle == "permanent" and c.name != eph.name and (c.keys & eph.keys)),
        key=lambda c: c.name,
    )


def stage(
    ephemeral_target: str,
    *,
    against: list[str] | None = None,
    workspace_root: Path | None = None,
    multi: bool = False,
    dry_run: bool = False,
    command: list[str] | None = None,
    ready_timeout: str = "300s",
    inputs: dict[str, str] | None = None,
    pins: dict[str, str] | None = None,
    log=print,
) -> int:
    """Bring ``ephemeral_target`` up by suppressing its conflicting permanent
    peer(s), optionally run ``command`` (a burn-in), then tear the ephemeral down
    and restore the peers. Returns the command's exit code (0 if none given)."""
    ws = workspace_root or _find_workspace_root(Path.cwd())

    eph_releases, err = index_target(ephemeral_target, workspace_root=ws, inputs=inputs, pins=pins)
    if err:
        log(f"error: {err}")
        return 2
    ephemerals = [r for r in eph_releases if r.lifecycle == "ephemeral"]
    if not ephemerals:
        log(f"error: {ephemeral_target} declares no lifecycle='ephemeral' applyset")
        return 2
    if len(ephemerals) > 1:
        log(f"error: {ephemeral_target} has multiple ephemeral applysets: {[e.name for e in ephemerals]}")
        return 2
    eph = ephemerals[0]

    candidates, errors = build_index(list(against) if against else None, workspace_root=ws)
    for e in errors:
        log(f"  (skipped un-evaluatable target: {e})")
    peers = _permanent_peers(eph, candidates)

    if not eph.keys:
        log(f"warning: ephemeral release {eph.name} declares no exclusive claims — nothing to suppress")
    if len(peers) > 1 and not multi:
        names = ", ".join(p.name for p in peers)
        log(
            f"error: staging {eph.name} would suppress {len(peers)} permanent peers ({names}). "
            f"Re-run with --multi to confirm that blast radius."
        )
        return 2

    deadline = ""
    if eph.ttl:
        deadline = (now_utc() + parse_duration(eph.ttl)).isoformat()

    log(f"staging {eph.name} (keys: {sorted(eph.keys)}); suppressing: {[p.name for p in peers]}")

    suppressed: list[Workload] = []
    try:
        # 1. suppress every conflicting permanent peer
        for peer in peers:
            for w in workloads_for_release(peer.namespace, peer.name):
                suppress_workload(w, by=eph.name, deadline=deadline, dry_run=dry_run, log=log)
                suppressed.append(w)

        # 2. apply the ephemeral release
        output, config = render_pipeline_with_config(
            eph.target, secret_mode="live", workspace_root=ws, inputs=inputs, pins=pins
        )
        log(f"applying ephemeral release {eph.name}")
        apply_release(output, eph.name, eph.namespace, dry_run=dry_run)
        if not dry_run:
            for w in workloads_for_release(eph.namespace, eph.name):
                try:
                    _kubectl(
                        ["rollout", "status", "-n", w.namespace, w.ref, f"--timeout={ready_timeout}"],
                        capture=False,
                    )
                except KubectlError as e:
                    log(f"  (rollout status for {w.ref} skipped/failed: {e})")

        # 3. run the burn-in command, if any
        rc = 0
        if command and dry_run:
            log(f"would run: {' '.join(command)}")
        elif command:
            log(f"running: {' '.join(command)}")
            rc = subprocess.run(command).returncode
            log(f"command exited {rc}")
        return rc
    finally:
        # client-side restore (the reconcile loop is the backstop for crashes)
        log("restoring: tearing down ephemeral + bringing peers back")
        try:
            teardown_release(eph.namespace, eph.name, dry_run=dry_run, log=log)
        except KubectlError as e:
            log(f"  teardown error (reconcile will retry): {e}")
        for w in suppressed:
            try:
                # re-read so we restore the recorded replica count even if w is stale
                restore_workload(w, dry_run=dry_run, log=log)
            except KubectlError as e:
                log(f"  restore error for {w.ref} (reconcile will retry): {e}")


# ── reconcile ─────────────────────────────────────────────────────


def reconcile(namespace: str | None = None, *, dry_run: bool = False, log=print) -> int:
    """Restore any peer whose suppressing ephemeral release is gone or whose TTL
    has expired. Idempotent; intended to run on a CronJob as the crash-safe
    backstop to :func:`stage`'s client-side restore."""
    restored = 0
    for w in suppressed_workloads(namespace):
        by = w.labels.get(SUPPRESSED_BY_LABEL, "")
        deadline_s = w.annotations.get(DEADLINE_ANNOTATION, "")
        alive = release_exists(w.namespace, by) if by else False
        expired = bool(deadline_s) and now_utc() > datetime.fromisoformat(deadline_s)

        if not alive:
            log(f"{w.namespace}/{w.ref}: suppressing release {by!r} is gone — restoring")
            restore_workload(w, dry_run=dry_run, log=log)
            restored += 1
        elif expired:
            log(f"{w.namespace}/{w.ref}: {by!r} overstayed TTL ({deadline_s}) — tearing it down + restoring")
            teardown_release(w.namespace, by, dry_run=dry_run, log=log)
            restore_workload(w, dry_run=dry_run, log=log)
            restored += 1
        else:
            log(f"{w.namespace}/{w.ref}: still suppressed by live {by!r} (deadline {deadline_s or 'none'})")
    if restored == 0:
        log("nothing to reconcile")
    return restored
