"""Tests for tiller.transforms — middleware pipeline functions."""

import warnings

from tiller.builders import configmap, cronjob, deployment, ingress, namespace, pvc, secret, service
from tiller.model import ResourceGraph
from tiller.transforms import (
    create_namespace,
    discover_implicit_refs,
    enable_prometheus_scrape,
    enable_reloader,
    ensure_namespace_pull_secret,
    inject_pull_secrets,
    lint_standard_labels,
    prefix_names,
    set_namespace,
    set_recommended_labels,
    set_tiller_labels,
)
from tiller.types import ImageRef, K8sSecretKeyRef, ReleaseConfig


def _graph_with(*resources):
    g = ResourceGraph()
    for r in resources:
        g.add(r)
    return g


def _config(**kwargs):
    return ReleaseConfig(**{"name": "myapp", "namespace": "apps", **kwargs})


class TestDiscoverImplicitRefs:
    def test_pvc_claim_name(self):
        vol = pvc(name="data", request="1Gi")
        dep = deployment(
            name="web",
            image="nginx",
            volumes=[{"name": "d", "persistentVolumeClaim": {"claimName": "data"}}],
        )
        g = _graph_with(vol, dep)
        discover_implicit_refs(g, _config())
        assert any(ref._target is vol for ref in dep.refs.values())

    def test_secret_key_ref(self):
        sec = secret(name="creds", data={"pw": "hunter2"})
        dep = deployment(
            name="web",
            image="nginx",
            env={"PW": K8sSecretKeyRef("creds", "pw")},
        )
        g = _graph_with(sec, dep)
        discover_implicit_refs(g, _config())
        assert any(ref._target is sec for ref in dep.refs.values())

    def test_ingress_service_ref(self):
        svc = service(name="web", port=80)
        ing = ingress(name="web-ingress", host="example.com", service_name="web")
        g = _graph_with(svc, ing)
        discover_implicit_refs(g, _config())
        assert any(ref._target is svc for ref in ing.refs.values())


class TestEnablePrometheusScrape:
    def _graph(self, **svc_kwargs):
        svc = service(name="api", port=80, **svc_kwargs)
        g = _graph_with(svc)
        set_tiller_labels(g, _config())  # populate release/component selector labels
        return g

    def _sms(self, g):
        return [r for r in g.resources if r.kind == "ServiceMonitor"]

    def test_generates_servicemonitor_by_default(self):
        g = self._graph()
        enable_prometheus_scrape()(g, _config())
        sms = self._sms(g)
        assert len(sms) == 1
        sm = sms[0].manifest
        assert sm["apiVersion"] == "monitoring.coreos.com/v1"
        assert sm["metadata"]["name"] == "api-metrics"
        assert sm["metadata"]["namespace"] == _config().namespace
        ep = sm["spec"]["endpoints"][0]
        assert ep["port"] == "http"
        assert ep["path"] == "/metrics"
        # Selector targets the originating Service.
        assert sm["spec"]["selector"]["matchLabels"]["tiller.tirefireind.us/release"] == "myapp"
        assert sm["spec"]["selector"]["matchLabels"]["tiller.tirefireind.us/component"] == "api"

    def test_extra_labels_land_on_the_servicemonitor(self):
        """The operator's serviceMonitorSelector is site-specific, so the caller names it."""
        g = self._graph()
        enable_prometheus_scrape(labels={"release": "prom"})(g, _config())
        assert self._sms(g)[0].manifest["metadata"]["labels"]["release"] == "prom"

    def test_opt_out_skips_generation(self):
        g = self._graph(annotations={"tiller.tirefireind.us/prometheus": "false"})
        enable_prometheus_scrape()(g, _config())
        assert self._sms(g) == []

    def test_marker_annotation_is_consumed(self):
        g = self._graph(annotations={"tiller.tirefireind.us/prometheus": "scrape"})
        enable_prometheus_scrape()(g, _config())
        svc = next(r for r in g.resources if r.kind == "Service")
        assert "tiller.tirefireind.us/prometheus" not in svc.manifest["metadata"].get("annotations", {})

    def test_port_path_interval_overrides(self):
        g = self._graph(
            annotations={"tiller.tirefireind.us/prometheus": "scrape,port=metrics,path=/q/metrics,interval=15s"}
        )
        enable_prometheus_scrape()(g, _config())
        ep = self._sms(g)[0].manifest["spec"]["endpoints"][0]
        assert ep["port"] == "metrics"
        assert ep["path"] == "/q/metrics"
        assert ep["interval"] == "15s"

    def test_no_legacy_prometheus_io_annotations(self):
        g = self._graph()
        enable_prometheus_scrape()(g, _config())
        svc = next(r for r in g.resources if r.kind == "Service")
        ann = svc.manifest["metadata"].get("annotations", {})
        assert not any(k.startswith("prometheus.io/") for k in ann)


class TestPrefixNames:
    def test_prefix(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        prefix_names(g, _config())
        assert dep.local_name == "myapp-web"
        assert dep.manifest["metadata"]["name"] == "myapp-web"

    def test_skip_no_prefix_marker(self):
        dep = deployment(name="web", image="nginx")
        dep.markers.add("tiller.tirefireind.us/no-prefix")
        g = _graph_with(dep)
        prefix_names(g, _config())
        assert dep.local_name == "web"

    def test_skip_external_names(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        prefix_names(g, _config(external_names={"web"}))
        assert dep.local_name == "web"

    def test_does_not_touch_selectors(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        prefix_names(g, _config())
        ml = dep.manifest["spec"]["selector"]["matchLabels"]
        # prefix_names only touches local_name + metadata.name, not selectors
        assert ml["tiller.tirefireind.us/component"] == "web"
        tl = dep.manifest["spec"]["template"]["metadata"]["labels"]
        assert tl["tiller.tirefireind.us/component"] == "web"

    def test_does_not_touch_service_selector(self):
        svc = service(name="web", port=80)
        g = _graph_with(svc)
        prefix_names(g, _config())
        # prefix_names only touches local_name + metadata.name, not selectors
        assert svc.manifest["spec"]["selector"]["tiller.tirefireind.us/component"] == "web"


class TestSetNamespace:
    def test_sets_namespace(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        set_namespace(g, _config(namespace="prod"))
        assert dep.manifest["metadata"]["namespace"] == "prod"


class TestSetTillerLabels:
    def test_labels(self):
        dep = deployment(name="web", image="nginx")
        dep.tiller_meta["component"] = "web"
        g = _graph_with(dep)
        set_tiller_labels(g, _config())
        labels = dep.manifest["metadata"]["labels"]
        assert labels["tiller.tirefireind.us/release"] == "myapp"
        assert labels["tiller.tirefireind.us/managed-by"] == "tiller"
        assert labels["tiller.tirefireind.us/component"] == "web"

    def test_injects_release_into_deployment_selectors(self):
        dep = deployment(name="web", image="nginx")
        dep.tiller_meta["component"] = "web"
        g = _graph_with(dep)
        set_tiller_labels(g, _config())
        ml = dep.manifest["spec"]["selector"]["matchLabels"]
        assert ml["tiller.tirefireind.us/release"] == "myapp"
        tl = dep.manifest["spec"]["template"]["metadata"]["labels"]
        assert tl["tiller.tirefireind.us/release"] == "myapp"

    def test_injects_release_into_service_selector(self):
        svc = service(name="web", port=80)
        g = _graph_with(svc)
        set_tiller_labels(g, _config())
        sel = svc.manifest["spec"]["selector"]
        assert sel["tiller.tirefireind.us/release"] == "myapp"

    def test_injects_release_into_cronjob_labels(self):
        cj = cronjob(
            name="crawl",
            schedule="0 * * * *",
            image="nginx",
            command=["echo", "hi"],
        )
        g = _graph_with(cj)
        set_tiller_labels(g, _config())
        tl = cj.manifest["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
        assert tl["tiller.tirefireind.us/release"] == "myapp"


class TestSetRecommendedLabels:
    def test_sets_all_labels(self):
        dep = deployment(name="web", image="nginx")
        dep.tiller_meta["component"] = "web"
        g = _graph_with(dep)
        set_recommended_labels(g, _config())
        labels = dep.manifest["metadata"]["labels"]
        assert labels["app.kubernetes.io/name"] == "myapp"
        assert labels["app.kubernetes.io/instance"] == "myapp"
        assert labels["app.kubernetes.io/component"] == "web"
        assert labels["app.kubernetes.io/part-of"] == "myapp"
        assert labels["app.kubernetes.io/managed-by"] == "tiller"

    def test_name_is_release_not_component(self):
        """A multi-component release shares one app.kubernetes.io/name (the
        release) and is distinguished by app.kubernetes.io/component."""
        web = deployment(name="web", image="nginx")
        sec = deployment(name="worker", image="nginx")
        g = _graph_with(web)
        g.add(sec)
        set_recommended_labels(g, _config())
        for r in (web, sec):
            assert r.manifest["metadata"]["labels"]["app.kubernetes.io/name"] == "myapp"
        assert web.manifest["metadata"]["labels"]["app.kubernetes.io/component"] == "web"
        assert sec.manifest["metadata"]["labels"]["app.kubernetes.io/component"] == "worker"

    def test_does_not_overwrite_existing(self):
        dep = deployment(name="web", image="nginx")
        dep.manifest["metadata"].setdefault("labels", {})["app.kubernetes.io/name"] = "custom-name"
        g = _graph_with(dep)
        set_recommended_labels(g, _config())
        assert dep.manifest["metadata"]["labels"]["app.kubernetes.io/name"] == "custom-name"

    def test_lint_passes_after_recommended(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        set_recommended_labels(g, _config())
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            lint_standard_labels(g, _config())
            assert len(w) == 0


class TestLintStandardLabels:
    def test_warns_missing(self):
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            lint_standard_labels(g, _config())
            assert len(w) == 1
            assert "app.kubernetes.io" in str(w[0].message)


class TestInjectPullSecrets:
    def test_injects(self):
        dep = deployment(name="web", image=ImageRef("registry.example.com/app"))
        g = _graph_with(dep)
        transform = inject_pull_secrets({"registry.example.com": "pull-secret"})
        transform(g, _config())
        ps = dep.manifest["spec"]["template"]["spec"].get("imagePullSecrets", [])
        assert any(s["name"] == "pull-secret" for s in ps)

    def test_no_match(self):
        dep = deployment(name="web", image="docker.io/nginx")
        g = _graph_with(dep)
        transform = inject_pull_secrets({"registry.example.com": "pull-secret"})
        transform(g, _config())
        ps = dep.manifest["spec"]["template"]["spec"].get("imagePullSecrets", [])
        assert len(ps) == 0

    def test_imageref_in_extra_container(self):
        """inject_pull_secrets' registry extraction must handle
        ImageRef values in user-composed container dicts (e.g. a
        sidecar in `extra_containers=[{"image": some_ref}]`). The
        render-time YAML representer converts on serialization, but
        transforms run BEFORE render — they see the raw ImageRef.
        """
        dep = deployment(
            name="web",
            image="docker.io/nginx",
            extra_containers=[
                {
                    "name": "sidecar",
                    "image": ImageRef("registry.example.com/side", tag="v1"),
                },
            ],
        )
        g = _graph_with(dep)
        transform = inject_pull_secrets({"registry.example.com": "pull-secret"})
        transform(g, _config())
        ps = dep.manifest["spec"]["template"]["spec"].get("imagePullSecrets", [])
        # The sidecar's ImageRef resolves to the known registry, so the
        # pull-secret gets injected exactly once.
        assert any(s["name"] == "pull-secret" for s in ps), ps

    def test_imageref_with_digest(self):
        dep = deployment(
            name="web",
            image="docker.io/nginx",
            extra_containers=[
                {
                    "name": "sidecar",
                    "image": ImageRef(
                        "registry.example.com/side",
                        digest="sha256:" + "a" * 64,
                    ),
                },
            ],
        )
        g = _graph_with(dep)
        transform = inject_pull_secrets({"registry.example.com": "pull-secret"})
        transform(g, _config())
        ps = dep.manifest["spec"]["template"]["spec"].get("imagePullSecrets", [])
        assert any(s["name"] == "pull-secret" for s in ps), ps


class TestCreateNamespace:
    def test_creates_when_enabled(self):
        g = ResourceGraph()
        create_namespace(g, _config(create_namespace=True, namespace="prod"))
        assert len(g.resources) == 1
        assert g.resources[0].kind == "Namespace"
        assert g.resources[0].manifest["metadata"]["name"] == "prod"

    def test_skips_when_disabled(self):
        g = ResourceGraph()
        create_namespace(g, _config())
        assert len(g.resources) == 0


class TestEnsureNamespacePullSecret:
    def _run(self, *resources):
        g = _graph_with(*resources)
        ensure_namespace_pull_secret("ZG9ja2VyY29uZmln", "registry-pull-secret")(g, _config())
        return g

    def _pull_secrets(self, g):
        return [r for r in g.resources if r.kind == "Secret" and r.local_name == "registry-pull-secret"]

    def test_emits_into_created_namespace(self):
        g = self._run(namespace(name="builds"), deployment(name="web", image="nginx"))
        secrets = self._pull_secrets(g)
        assert len(secrets) == 1
        s = secrets[0]
        assert s.manifest["type"] == "kubernetes.io/dockerconfigjson"
        assert s.manifest["metadata"]["namespace"] == "builds"
        assert s.manifest["data"][".dockerconfigjson"] == "ZG9ja2VyY29uZmln"
        # No-prefix so the name stays the fixed contract inject_pull_secrets references.
        assert "tiller.tirefireind.us/no-prefix" in s.markers

    def test_emits_nothing_without_a_created_namespace(self):
        # The common case: a release deploying into a pre-existing namespace has no
        # Namespace resource, so its hand-managed pull secret is left untouched.
        g = self._run(deployment(name="web", image="nginx"))
        assert self._pull_secrets(g) == []

    def test_skips_namespace_that_already_declares_the_secret(self):
        declared = secret(
            name="registry-pull-secret",
            data={".dockerconfigjson": "override"},
            type="kubernetes.io/dockerconfigjson",
        )
        declared.manifest["metadata"]["namespace"] = "builds"
        g = self._run(namespace(name="builds"), declared)
        secrets = self._pull_secrets(g)
        assert len(secrets) == 1
        # The release's own secret is preserved verbatim; the transform adds nothing
        # (the secret() builder emits stringData, so the override is intact).
        assert secrets[0].manifest["stringData"][".dockerconfigjson"] == "override"

    def test_one_secret_per_created_namespace(self):
        g = self._run(namespace(name="alpha"), namespace(name="beta"))
        namespaces = {s.manifest["metadata"]["namespace"] for s in self._pull_secrets(g)}
        assert namespaces == {"alpha", "beta"}


class TestEnableReloader:
    def test_no_refs_emits_no_annotations(self):
        # With no mounted secrets/configmaps the transform has nothing to
        # opt-in to, so it leaves the deployment untouched. Auto-mode is
        # deliberately not used (it ignores per-resource match=false opt-outs).
        dep = deployment(name="web", image="nginx")
        g = _graph_with(dep)
        enable_reloader(g, _config())
        annotations = dep.manifest.get("metadata", {}).get("annotations", {}) or {}
        assert "reloader.stakater.com/auto" not in annotations
        assert "configmap.reloader.stakater.com/reload" not in annotations
        assert "secret.reloader.stakater.com/reload" not in annotations

    def test_secret_watch_list(self):
        sec = secret(name="creds", data={"key": "val"})
        dep = deployment(
            name="web",
            image="nginx",
            volumes=[{"name": "s", "secret": {"secretName": "creds"}}],
        )
        g = _graph_with(sec, dep)
        discover_implicit_refs(g, _config())
        prefix_names(g, _config())
        enable_reloader(g, _config())
        annotations = dep.manifest["metadata"]["annotations"]
        assert annotations["secret.reloader.stakater.com/reload"] == "myapp-creds"
        assert "configmap.reloader.stakater.com/reload" not in annotations

    def test_configmap_watch_list(self):
        cm = configmap(name="cfg", data={"app.conf": "x=1"})
        dep = deployment(
            name="web",
            image="nginx",
            volumes=[{"name": "c", "configMap": {"name": "cfg"}}],
        )
        g = _graph_with(cm, dep)
        discover_implicit_refs(g, _config())
        prefix_names(g, _config())
        enable_reloader(g, _config())
        annotations = dep.manifest["metadata"]["annotations"]
        assert annotations["configmap.reloader.stakater.com/reload"] == "myapp-cfg"
        assert "secret.reloader.stakater.com/reload" not in annotations

    def test_match_false_excludes_configmap(self):
        # ConfigMap with reloader.stakater.com/match=false is dropped from
        # the explicit reload list (e.g. doorman's runtime-reconciled
        # dynamic-backends configmap).
        cm = configmap(
            name="dynamic",
            data={"backends.json": "[]"},
            annotations={"reloader.stakater.com/match": "false"},
        )
        dep = deployment(
            name="web",
            image="nginx",
            volumes=[{"name": "d", "configMap": {"name": "dynamic"}}],
        )
        g = _graph_with(cm, dep)
        discover_implicit_refs(g, _config())
        prefix_names(g, _config())
        enable_reloader(g, _config())
        annotations = dep.manifest.get("metadata", {}).get("annotations", {}) or {}
        assert "configmap.reloader.stakater.com/reload" not in annotations
        assert "reloader.stakater.com/auto" not in annotations

    def test_skips_service(self):
        svc = service(name="web", port=80)
        g = _graph_with(svc)
        enable_reloader(g, _config())
        annotations = svc.manifest.get("metadata", {}).get("annotations", {})
        assert "configmap.reloader.stakater.com/reload" not in annotations
        assert "secret.reloader.stakater.com/reload" not in annotations

    def test_skips_secret(self):
        sec = secret(name="creds", data={"key": "val"})
        g = _graph_with(sec)
        enable_reloader(g, _config())
        annotations = sec.manifest.get("metadata", {}).get("annotations", {})
        assert "configmap.reloader.stakater.com/reload" not in annotations
        assert "secret.reloader.stakater.com/reload" not in annotations
