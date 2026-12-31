"""Tests for tiller.model — ResourceGraph, ManagedResource, Ref."""

import tiller
from tiller.model import ManagedResource, Ref, ResourceGraph


def _make_resource(name, kind="Deployment", api_version="apps/v1"):
    return ManagedResource(
        manifest={
            "apiVersion": api_version,
            "kind": kind,
            "metadata": {"name": name},
        },
        local_name=name,
        kind=kind,
        api_version=api_version,
    )


class TestResourceGraph:
    def test_add(self):
        g = ResourceGraph()
        r = _make_resource("foo")
        result = g.add(r)
        assert result is r
        assert len(g.resources) == 1

    def test_validate_ok(self):
        g = ResourceGraph()
        g.add(_make_resource("foo"))
        assert g.validate() == []

    def test_validate_missing_api_version(self):
        g = ResourceGraph()
        r = ManagedResource(
            manifest={"kind": "Deployment", "metadata": {"name": "x"}},
            local_name="x",
            kind="Deployment",
            api_version="",
        )
        g.add(r)
        errors = g.validate()
        assert any("apiVersion" in e for e in errors)

    def test_validate_missing_name(self):
        g = ResourceGraph()
        r = ManagedResource(
            manifest={"apiVersion": "v1", "kind": "Service", "metadata": {}},
            local_name="x",
            kind="Service",
            api_version="v1",
        )
        g.add(r)
        errors = g.validate()
        assert any("metadata.name" in e for e in errors)

    def test_validate_duplicate(self):
        g = ResourceGraph()
        g.add(_make_resource("foo"))
        g.add(_make_resource("foo"))
        errors = g.validate()
        assert any("Duplicate" in e for e in errors)

    def test_edges(self):
        g = ResourceGraph()
        svc = _make_resource("svc", kind="Service", api_version="v1")
        ing = _make_resource("ing", kind="Ingress", api_version="networking.k8s.io/v1")
        ing.refs["spec.rules.0.http.paths.0.backend.service.name"] = Ref(svc)
        g.add(svc)
        g.add(ing)
        edges = list(g.edges())
        assert len(edges) == 1
        assert edges[0] == (ing, svc)

    def test_topo_sort_kind_priority(self):
        g = ResourceGraph()
        dep = _make_resource("app", kind="Deployment")
        secret = _make_resource("creds", kind="Secret", api_version="v1")
        svc = _make_resource("svc", kind="Service", api_version="v1")
        # Add in wrong order
        g.add(dep)
        g.add(svc)
        g.add(secret)
        sorted_resources = g.topo_sort()
        kinds = [r.kind for r in sorted_resources]
        assert kinds.index("Secret") < kinds.index("Service")
        assert kinds.index("Service") < kinds.index("Deployment")

    def test_topo_sort_with_refs(self):
        g = ResourceGraph()
        svc = _make_resource("svc", kind="Service", api_version="v1")
        ing = _make_resource("ing", kind="Ingress", api_version="networking.k8s.io/v1")
        ing.refs["backend"] = Ref(svc)
        g.add(ing)
        g.add(svc)
        sorted_resources = g.topo_sort()
        names = [r.local_name for r in sorted_resources]
        assert names.index("svc") < names.index("ing")

    def test_resolve_refs(self):
        g = ResourceGraph()
        svc = _make_resource("my-svc", kind="Service", api_version="v1")
        ing = ManagedResource(
            manifest={
                "apiVersion": "networking.k8s.io/v1",
                "kind": "Ingress",
                "metadata": {"name": "my-ing"},
                "spec": {"rules": [{"http": {"paths": [{"backend": {"service": {"name": "my-svc"}}}]}}]},
            },
            local_name="my-ing",
            kind="Ingress",
            api_version="networking.k8s.io/v1",
        )
        ing.refs["spec.rules.0.http.paths.0.backend.service.name"] = Ref(svc)
        # Simulate prefix transform
        svc.manifest["metadata"]["name"] = "release-my-svc"
        g.add(svc)
        g.add(ing)
        g.resolve_refs()
        # The ingress backend should now point to the prefixed name
        backend_name = ing.manifest["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"]
        assert backend_name == "release-my-svc"


class TestRef:
    def test_ref_name(self):
        r = _make_resource("foo")
        ref = Ref(r)
        assert ref.name == "foo"

    def test_ref_resource(self):
        r = _make_resource("foo")
        ref = r.ref
        assert ref.resource is r


def test_topo_sort_breaks_ties_by_declaration_order():
    """Dependents of one resource come out as declared, not in memory-address
    order: the same Tillerfile must render the same bytes every time."""
    g = ResourceGraph()
    cm = g.add(ManagedResource(manifest={}, local_name="cfg", kind="ConfigMap", api_version="v1"))
    names = [f"d{i}" for i in range(50)]
    deps = {n: ManagedResource(manifest={}, local_name=n, kind="Deployment", api_version="apps/v1") for n in names}
    # Declared in an order that isn't allocation order.
    declared = names[::-1]
    for n in declared:
        deps[n].refs["cfg"] = cm.ref
        g.add(deps[n])
    assert [r.local_name for r in g.topo_sort()] == ["cfg", *declared]


def test_public_api_exports_resolve():
    assert [n for n in tiller.__all__ if not hasattr(tiller, n)] == []
