"""Tests for resource-level exclusivity detection and conflict finding."""

from tiller.exclusivity import (
    Conflict,
    ReleaseClaims,
    find_conflicts,
    permanent_conflicts,
    release_exclusive_keys,
    resource_exclusive_keys,
    swap_peers,
)
from tiller.model import ManagedResource


def _res(manifest: dict) -> ManagedResource:
    return ManagedResource(
        manifest=manifest,
        local_name=manifest.get("metadata", {}).get("name", "x"),
        kind=manifest.get("kind", "Deployment"),
        api_version=manifest.get("apiVersion", "apps/v1"),
    )


def _deploy(*, node=None, annotations=None, host_port=None):
    pod_spec = {"containers": [{"name": "c"}]}
    if node:
        pod_spec["nodeSelector"] = {"kubernetes.io/hostname": node}
    if host_port:
        pod_spec["containers"][0]["ports"] = [{"hostPort": host_port}]
    template_meta = {}
    if annotations:
        template_meta["annotations"] = dict(annotations)
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "server"},
        "spec": {"template": {"metadata": template_meta, "spec": pod_spec}},
    }


# ── annotation extraction ─────────────────────────────────────────


def test_annotation_on_metadata():
    r = _res(
        {
            "kind": "Deployment",
            "metadata": {
                "name": "server",
                "annotations": {"tiller.tirefireind.us/exclusive": "gpu-vram:gpu-1"},
            },
            "spec": {},
        }
    )
    assert resource_exclusive_keys(r) == {"gpu-vram:gpu-1"}


def test_annotation_on_pod_template():
    r = _res(_deploy(annotations={"tiller.tirefireind.us/exclusive": "gpu-vram:gpu-1"}))
    assert resource_exclusive_keys(r) == {"gpu-vram:gpu-1"}


def test_annotation_comma_separated_multiple_keys():
    r = _res(
        {
            "kind": "Deployment",
            "metadata": {
                "name": "server",
                "annotations": {"tiller.tirefireind.us/exclusive": "gpu-vram:gpu-1, lease:burnin"},
            },
            "spec": {},
        }
    )
    assert resource_exclusive_keys(r) == {"gpu-vram:gpu-1", "lease:burnin"}


def test_no_annotation_no_keys():
    assert resource_exclusive_keys(_res(_deploy())) == set()


# ── intrinsic detection ───────────────────────────────────────────


def test_nodeport_detected():
    r = _res(
        {
            "kind": "Service",
            "metadata": {"name": "svc"},
            "spec": {"type": "NodePort", "ports": [{"port": 80, "nodePort": 30080}]},
        }
    )
    assert resource_exclusive_keys(r) == {"nodeport:30080"}


def test_fixed_cluster_ip_detected():
    r = _res(
        {
            "kind": "Service",
            "metadata": {"name": "svc"},
            "spec": {"clusterIP": "192.0.2.5", "ports": [{"port": 80}]},
        }
    )
    assert resource_exclusive_keys(r) == {"clusterip:192.0.2.5"}


def test_headless_service_clusterip_none_not_a_claim():
    r = _res(
        {
            "kind": "Service",
            "metadata": {"name": "svc"},
            "spec": {"clusterIP": "None", "ports": [{"port": 80}]},
        }
    )
    assert resource_exclusive_keys(r) == set()


def test_host_port_on_pinned_pod_is_node_scoped():
    r = _res(_deploy(node="gpu-1", host_port=8080))
    assert resource_exclusive_keys(r) == {"hostport:gpu-1:8080"}


def test_host_port_without_node_pin_left_to_scheduler():
    # Unpinned hostPort: the scheduler spreads replicas; we don't guess a node.
    r = _res(_deploy(host_port=8080))
    assert resource_exclusive_keys(r) == set()


def test_cronjob_pod_template_host_port():
    r = _res(
        {
            "kind": "CronJob",
            "metadata": {"name": "job"},
            "spec": {
                "jobTemplate": {
                    "spec": {
                        "template": {
                            "spec": {
                                "nodeName": "kihab",
                                "containers": [{"ports": [{"hostPort": 9000}]}],
                            }
                        }
                    }
                }
            },
        }
    )
    assert resource_exclusive_keys(r) == {"hostport:kihab:9000"}


# ── release-level union ───────────────────────────────────────────


def test_release_unions_keys_across_resources():
    resources = [
        _res(_deploy(node="gpu-1", annotations={"tiller.tirefireind.us/exclusive": "gpu-vram:gpu-1"})),
        _res(
            {
                "kind": "Service",
                "metadata": {"name": "svc"},
                "spec": {"ports": [{"port": 80, "nodePort": 30080}]},
            }
        ),
    ]
    assert release_exclusive_keys(resources) == {"gpu-vram:gpu-1", "nodeport:30080"}


# ── conflict finding + classification ─────────────────────────────


def _claims(name, lifecycle, *keys):
    return ReleaseClaims(name=name, lifecycle=lifecycle, keys=frozenset(keys))


def test_no_conflict_when_keys_disjoint():
    claims = [
        _claims("a", "permanent", "gpu-vram:n1"),
        _claims("b", "permanent", "gpu-vram:n2"),
    ]
    assert find_conflicts(claims) == []


def test_two_permanents_sharing_key_is_error():
    claims = [
        _claims("media", "permanent", "gpu-vram:gpu-1"),
        _claims("llm", "permanent", "gpu-vram:gpu-1"),
    ]
    conflicts = find_conflicts(claims)
    assert conflicts == [
        Conflict(
            key="gpu-vram:gpu-1",
            releases=("llm", "media"),
            kind="permanent-permanent",
        )
    ]
    assert conflicts[0].is_error
    assert permanent_conflicts(claims) == conflicts


def test_ephemeral_vs_permanent_is_swap_not_error():
    claims = [
        _claims("llm", "permanent", "gpu-vram:gpu-1"),
        _claims("llm-staging", "ephemeral", "gpu-vram:gpu-1"),
    ]
    conflicts = find_conflicts(claims)
    assert len(conflicts) == 1
    assert conflicts[0].kind == "ephemeral-permanent"
    assert not conflicts[0].is_error
    assert permanent_conflicts(claims) == []


def test_two_ephemerals_classified_distinctly():
    claims = [
        _claims("burnin-a", "ephemeral", "gpu-vram:gpu-1"),
        _claims("burnin-b", "ephemeral", "gpu-vram:gpu-1"),
    ]
    conflicts = find_conflicts(claims)
    assert conflicts[0].kind == "ephemeral-ephemeral"
    assert not conflicts[0].is_error


def test_partial_overlap_only_shared_key_conflicts():
    claims = [
        _claims("prod", "permanent", "gpu-vram:n1", "lease:x"),
        _claims("other", "permanent", "lease:x"),
    ]
    conflicts = permanent_conflicts(claims)
    assert [c.key for c in conflicts] == ["lease:x"]


def test_swap_peers_finds_intersecting_permanents():
    eph = _claims("staging", "ephemeral", "gpu-vram:gpu-1", "lease:burnin")
    candidates = [
        _claims("prod", "permanent", "gpu-vram:gpu-1"),
        _claims("unrelated", "permanent", "gpu-vram:other"),
        _claims("lease-holder", "permanent", "lease:burnin"),
        _claims("another-eph", "ephemeral", "gpu-vram:gpu-1"),
    ]
    peers = swap_peers(eph, candidates)
    assert [p.name for p in peers] == ["lease-holder", "prod"]
