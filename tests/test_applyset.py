"""Tests for tiller.applyset — ApplySet labeling and parent object generation."""

from tiller.applyset import _gk_string, _pluralize, applyset_id, make_parent_secret, prepare_applyset
from tiller.builders import deployment, service
from tiller.model import ResourceGraph
from tiller.types import ReleaseConfig


def _config(**kwargs):
    return ReleaseConfig(**{"name": "myapp", "namespace": "apps", **kwargs})


def _graph_with(*resources):
    g = ResourceGraph()
    for r in resources:
        g.add(r)
    return g


class TestApplySetId:
    def test_deterministic(self):
        a = applyset_id(name="myapp-applyset", namespace="prod")
        b = applyset_id(name="myapp-applyset", namespace="prod")
        assert a == b

    def test_varies_by_name(self):
        a = applyset_id(name="a-applyset", namespace="prod")
        b = applyset_id(name="b-applyset", namespace="prod")
        assert a != b

    def test_varies_by_namespace(self):
        a = applyset_id(name="myapp-applyset", namespace="staging")
        b = applyset_id(name="myapp-applyset", namespace="prod")
        assert a != b


class TestPluralize:
    def test_deployment(self):
        assert _pluralize("Deployment") == "deployments"

    def test_service(self):
        assert _pluralize("Service") == "services"

    def test_ingress(self):
        assert _pluralize("Ingress") == "ingresses"

    def test_network_policy(self):
        assert _pluralize("NetworkPolicy") == "networkpolicies"


class TestGkString:
    def test_core_resource(self):
        assert _gk_string("v1", "Service") == "services"

    def test_apps_group(self):
        assert _gk_string("apps/v1", "Deployment") == "deployments.apps"

    def test_batch_group(self):
        assert _gk_string("batch/v1", "CronJob") == "cronjobs.batch"


class TestMakeParentSecret:
    def test_basic(self):
        dep = deployment(name="web", image="nginx")
        svc = service(name="web", port=80)
        parent = make_parent_secret(_config(), [dep, svc])
        assert parent.kind == "Secret"
        assert parent.manifest["metadata"]["name"] == "myapp-applyset"
        labels = parent.manifest["metadata"]["labels"]
        assert "applyset.kubernetes.io/id" in labels
        assert labels["applyset.kubernetes.io/tooling"].startswith("tiller-")

    def test_contains_group_kinds(self):
        dep = deployment(name="web", image="nginx")
        svc = service(name="web", port=80)
        parent = make_parent_secret(_config(), [dep, svc])
        gks = parent.manifest["metadata"]["annotations"]["applyset.kubernetes.io/contains-group-kinds"]
        assert "deployments.apps" in gks
        assert "services" in gks

    def test_no_prefix_marker(self):
        parent = make_parent_secret(_config(), [])
        assert "tiller.tirefireind.us/no-prefix" in parent.markers


class TestPrepareApplySet:
    def test_is_noop(self):
        """prepare_applyset is a no-op — kubectl manages ApplySet membership."""
        dep = deployment(name="web", image="nginx")
        svc = service(name="web", port=80)
        g = _graph_with(dep, svc)
        original_count = len(g.resources)
        prepare_applyset(g, _config())
        # No resources added or modified
        assert len(g.resources) == original_count
        # No labels injected
        for r in g.resources:
            labels = r.manifest.get("metadata", {}).get("labels", {})
            assert "applyset.kubernetes.io/part-of" not in labels
