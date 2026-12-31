"""Tests for tiller.builders — builder functions return ManagedResource."""

import pytest
import yaml

from tiller.builders import (
    cluster_role,
    cluster_role_binding,
    configmap,
    configmap_mount,
    cronjob,
    daemonset,
    deployment,
    horizontal_pod_autoscaler,
    http_probe,
    ingress,
    job,
    merge_mounts,
    namespace,
    network_policy,
    persistent_volume,
    pod_disruption_budget,
    prometheus_adapter_config,
    pvc,
    pvc_mount,
    role,
    role_binding,
    secret,
    service,
    service_account,
    statefulset,
)
from tiller.model import ManagedResource
from tiller.types import ImageRef, K8sFieldRef, K8sSecretKeyRef


class TestDeployment:
    def test_returns_managed_resource(self):
        r = deployment(name="web", image="nginx:latest", port=80)
        assert isinstance(r, ManagedResource)
        assert r.local_name == "web"
        assert r.kind == "Deployment"

    def test_tiller_dev_selector(self):
        r = deployment(name="web", image="nginx:latest")
        spec = r.manifest["spec"]
        assert spec["selector"]["matchLabels"] == {"tiller.tirefireind.us/component": "web"}
        assert spec["template"]["metadata"]["labels"] == {"tiller.tirefireind.us/component": "web"}

    def test_custom_selector(self):
        r = deployment(name="web", image="nginx:latest", selector={"app": "custom"})
        spec = r.manifest["spec"]
        assert spec["selector"]["matchLabels"] == {"app": "custom"}

    def test_pod_labels_template_only(self):
        # pod_labels land on the template metadata but NOT the selector — the
        # selector is immutable on a live Deployment, so extra attribution
        # labels must stay off it.
        r = deployment(
            name="web",
            image="nginx:latest",
            pod_labels={"app.kubernetes.io/component": "home"},
        )
        spec = r.manifest["spec"]
        assert spec["selector"]["matchLabels"] == {"tiller.tirefireind.us/component": "web"}
        assert spec["template"]["metadata"]["labels"] == {
            "tiller.tirefireind.us/component": "web",
            "app.kubernetes.io/component": "home",
        }

    def test_image_ref(self):
        img = ImageRef("registry.example.com/app", tag="v1")
        r = deployment(name="web", image=img, port=80)
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["image"] == "registry.example.com/app:v1"

    def test_env_with_secret_ref(self):
        r = deployment(
            name="web",
            image="nginx",
            env={
                "PLAIN": "value",
                "SECRET": K8sSecretKeyRef("my-secret", "key"),
            },
        )
        envs = r.manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        plain = next(e for e in envs if e["name"] == "PLAIN")
        assert plain["value"] == "value"
        sec = next(e for e in envs if e["name"] == "SECRET")
        assert sec["valueFrom"]["secretKeyRef"]["name"] == "my-secret"

    def test_probes(self):
        probe = http_probe(path="/healthz", period=10)
        r = deployment(name="web", image="nginx", liveness_probe=probe)
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"

    def test_startup_probe(self):
        r = deployment(
            name="web",
            image="nginx",
            startup_probe={"tcpSocket": {"port": 80}, "failureThreshold": 30},
        )
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["startupProbe"]["failureThreshold"] == 30

    def test_host_network(self):
        r = deployment(name="web", image="nginx", host_network=True)
        assert r.manifest["spec"]["template"]["spec"]["hostNetwork"] is True

    def test_host_network_default_false_omits_field(self):
        r = deployment(name="web", image="nginx")
        assert "hostNetwork" not in r.manifest["spec"]["template"]["spec"]

    def test_image_pull_policy(self):
        r = deployment(name="web", image="nginx", image_pull_policy="Always")
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["imagePullPolicy"] == "Always"

    def test_container_security_context(self):
        r = deployment(name="web", image="nginx", container_security_context={"privileged": True})
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["securityContext"] == {"privileged": True}

    def test_env_from(self):
        r = deployment(
            name="web",
            image="nginx",
            env_from=[{"configMapRef": {"name": "shared-config"}}],
        )
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        assert container["envFrom"][0]["configMapRef"]["name"] == "shared-config"

    def test_strategy(self):
        r = deployment(name="web", image="nginx", strategy={"type": "Recreate"})
        assert r.manifest["spec"]["strategy"] == {"type": "Recreate"}

    def test_revision_history_limit(self):
        r = deployment(name="web", image="nginx", revision_history_limit=5)
        assert r.manifest["spec"]["revisionHistoryLimit"] == 5

    def test_host_aliases(self):
        aliases = [{"ip": "192.0.2.1", "hostnames": ["git.example.com"]}]
        r = deployment(name="web", image="nginx", host_aliases=aliases)
        assert r.manifest["spec"]["template"]["spec"]["hostAliases"] == aliases

    def test_host_aliases_default_omits_field(self):
        r = deployment(name="web", image="nginx")
        assert "hostAliases" not in r.manifest["spec"]["template"]["spec"]


class TestService:
    def test_returns_managed_resource(self):
        r = service(name="web", port=80)
        assert isinstance(r, ManagedResource)
        assert r.kind == "Service"

    def test_tiller_dev_selector(self):
        r = service(name="web", port=80)
        assert r.manifest["spec"]["selector"] == {"tiller.tirefireind.us/component": "web"}

    def test_target_port(self):
        r = service(name="web", port=80, target_port=8080)
        assert r.manifest["spec"]["ports"][0]["targetPort"] == 8080


class TestIngress:
    def test_returns_managed_resource(self):
        r = ingress(name="web", host="example.com")
        assert isinstance(r, ManagedResource)
        assert r.kind == "Ingress"

    def test_service_ref(self):
        svc = service(name="web", port=80)
        r = ingress(name="web", host="example.com", service_ref=svc)
        backend = r.manifest["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
        assert backend["name"] == "web"
        assert "spec.rules.0.http.paths.0.backend.service.name" in r.refs

    def test_tls(self):
        r = ingress(name="web", host="example.com", tls=True)
        assert "tls" in r.manifest["spec"]
        assert r.manifest["spec"]["tls"][0]["hosts"] == ["example.com"]

    def test_class_and_issuer_are_opt_in(self):
        """Which controller and issuer serve an Ingress is the site's business."""
        bare = ingress(name="web", host="example.com").manifest
        assert "ingressClassName" not in bare["spec"]
        assert "annotations" not in bare["metadata"]
        named = ingress(name="web", host="example.com", ingress_class="traefik", cluster_issuer="le").manifest
        assert named["spec"]["ingressClassName"] == "traefik"
        assert named["metadata"]["annotations"] == {"cert-manager.io/cluster-issuer": "le"}

    def test_multi_host_shares_one_cert(self):
        # apex + www: one rule per host, one shared TLS secret keyed off the apex.
        r = ingress(name="web", hosts=["example.com", "www.example.com"])
        rules = r.manifest["spec"]["rules"]
        assert [it["host"] for it in rules] == ["example.com", "www.example.com"]
        tls = r.manifest["spec"]["tls"][0]
        assert tls["hosts"] == ["example.com", "www.example.com"]
        assert tls["secretName"] == "example-com-ssl-secret"

    def test_multi_host_service_ref_rewrites_every_rule(self):
        svc = service(name="web", port=80)
        r = ingress(name="web", hosts=["a.com", "www.a.com"], service_ref=svc)
        assert "spec.rules.0.http.paths.0.backend.service.name" in r.refs
        assert "spec.rules.1.http.paths.0.backend.service.name" in r.refs

    def test_tls_secret_override(self):
        r = ingress(name="web", hosts=["a.com", "b.com"], tls_secret="shared-cert")
        assert r.manifest["spec"]["tls"][0]["secretName"] == "shared-cert"

    def test_host_and_hosts_are_mutually_exclusive(self):
        with pytest.raises(ValueError):
            ingress(name="web", host="a.com", hosts=["b.com"])
        with pytest.raises(ValueError):
            ingress(name="web")


class TestPvc:
    def test_returns_managed_resource(self):
        r = pvc(name="data", request="5Gi")
        assert isinstance(r, ManagedResource)
        assert r.kind == "PersistentVolumeClaim"

    def test_storage_class(self):
        r = pvc(name="data", request="10Gi", storage_class="ssd")
        assert r.manifest["spec"]["storageClassName"] == "ssd"

    def test_storage_class_empty_string_renders_explicit_for_static_binding(self):
        # "" MUST render storageClassName: "" (disables default-class injection →
        # static binding to a pre-provisioned PV), NOT be dropped as falsy.
        r = pvc(name="data", request="10Gi", storage_class="", volume_name="pre-bound-pv")
        assert r.manifest["spec"]["storageClassName"] == ""

    def test_storage_class_none_omits_field(self):
        # None (the default) → omit, so k8s uses the cluster-default StorageClass.
        r = pvc(name="data", request="10Gi")
        assert "storageClassName" not in r.manifest["spec"]

    def test_annotations(self):
        r = pvc(name="data", request="1Gi", annotations={"foo": "bar"})
        assert r.manifest["metadata"]["annotations"]["foo"] == "bar"

    def test_volume_name_string(self):
        r = pvc(name="data", request="1Gi", volume_name="pre-bound-pv")
        assert r.manifest["spec"]["volumeName"] == "pre-bound-pv"

    def test_volume_name_ref_registers_edge(self):
        pv = persistent_volume(name="pv", capacity="1Gi")
        r = pvc(name="data", request="1Gi", volume_name_ref=pv)
        assert r.manifest["spec"]["volumeName"] == "pv"
        assert "spec.volumeName" in r.refs


class TestPersistentVolume:
    def test_returns_managed_resource(self):
        r = persistent_volume(name="pv", capacity="10Gi")
        assert isinstance(r, ManagedResource)
        assert r.kind == "PersistentVolume"
        assert r.manifest["spec"]["capacity"]["storage"] == "10Gi"

    def test_pv_storage_class_empty_string_renders_explicit(self):
        # A static NFS/local PV pairs with a "" PVC — both must carry an explicit
        # empty storageClassName so they bind to each other, not the default class.
        r = persistent_volume(name="pv", capacity="10Gi", storage_class="")
        assert r.manifest["spec"]["storageClassName"] == ""

    def test_local_pin_to_node(self):
        r = persistent_volume(
            name="pv",
            capacity="10Gi",
            storage_class="manual",
            local_path="/srv/pvc",
            node_hostname="gpu-1",
        )
        spec = r.manifest["spec"]
        assert spec["local"]["path"] == "/srv/pvc"
        assert spec["storageClassName"] == "manual"
        node_terms = spec["nodeAffinity"]["required"]["nodeSelectorTerms"]
        assert node_terms[0]["matchExpressions"][0]["values"] == ["gpu-1"]

    def test_extra_spec_overlays(self):
        r = persistent_volume(
            name="pv",
            capacity="10Gi",
            extra_spec={"nfs": {"server": "192.0.2.22", "path": "/exports/a"}},
        )
        assert r.manifest["spec"]["nfs"]["server"] == "192.0.2.22"


class TestCronjob:
    def test_returns_managed_resource(self):
        r = cronjob(name="cleanup", schedule="0 * * * *", image="alpine:latest")
        assert isinstance(r, ManagedResource)
        assert r.kind == "CronJob"

    def test_tiller_dev_labels(self):
        r = cronjob(name="cleanup", schedule="0 * * * *", image="alpine:latest")
        pod_labels = r.manifest["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
        assert pod_labels["tiller.tirefireind.us/component"] == "cleanup"

    def test_active_deadline(self):
        r = cronjob(
            name="cleanup",
            schedule="0 * * * *",
            image="alpine:latest",
            active_deadline_seconds=3600,
        )
        assert r.manifest["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"] == 3600

    def test_ttl_seconds_after_finished(self):
        r = cronjob(
            name="cleanup",
            schedule="0 * * * *",
            image="alpine:latest",
            ttl_seconds_after_finished=300,
        )
        assert r.manifest["spec"]["jobTemplate"]["spec"]["ttlSecondsAfterFinished"] == 300

    def test_ttl_seconds_after_finished_omitted_by_default(self):
        # The builder leaves it unset so the policy's default_job_ttl transform
        # can supply the default (and so explicit None means "no opinion").
        r = cronjob(name="cleanup", schedule="0 * * * *", image="alpine:latest")
        assert "ttlSecondsAfterFinished" not in r.manifest["spec"]["jobTemplate"]["spec"]


class TestSecret:
    def test_returns_managed_resource(self):
        r = secret(name="creds", data={"user": "admin"})
        assert isinstance(r, ManagedResource)
        assert r.kind == "Secret"
        assert r.manifest["stringData"]["user"] == "admin"

    def test_values_land_in_stringData(self):
        # Secret resolution happens during Tillerfile evaluation, so by the
        # time secret() runs the callers pass already-resolved strings.
        r = secret(
            name="creds",
            data={"user": "admin", "token": "resolved-token-value"},
        )
        assert r.manifest["stringData"] == {
            "user": "admin",
            "token": "resolved-token-value",
        }
        # No side-channel in tiller_meta for secrets anymore.
        assert "secret_sources" not in r.tiller_meta

    def test_empty_data_omits_stringData(self):
        r = secret(name="creds", data={})
        assert "stringData" not in r.manifest

    def test_annotations(self):
        r = secret(
            name="creds",
            data={"user": "admin"},
            annotations={"reloader.stakater.com/match": "false"},
        )
        assert r.manifest["metadata"]["annotations"] == {"reloader.stakater.com/match": "false"}


class TestFieldRefEnvVar:
    def test_field_ref_in_env(self):
        r = deployment(
            name="web",
            image="nginx:latest",
            env={
                "POD_NAME": K8sFieldRef("metadata.name"),
                "POD_NAMESPACE": K8sFieldRef("metadata.namespace"),
            },
        )
        container = r.manifest["spec"]["template"]["spec"]["containers"][0]
        env_map = {e["name"]: e for e in container["env"]}
        assert env_map["POD_NAME"]["valueFrom"]["fieldRef"] == {"fieldPath": "metadata.name"}
        assert env_map["POD_NAMESPACE"]["valueFrom"]["fieldRef"] == {"fieldPath": "metadata.namespace"}

    def test_field_ref_with_api_version(self):
        r = deployment(
            name="web",
            image="nginx:latest",
            env={"NODE": K8sFieldRef("spec.nodeName", api_version="v1")},
        )
        env_entry = r.manifest["spec"]["template"]["spec"]["containers"][0]["env"][0]
        assert env_entry["valueFrom"]["fieldRef"] == {
            "apiVersion": "v1",
            "fieldPath": "spec.nodeName",
        }


class TestConfigmap:
    def test_returns_managed_resource(self):
        r = configmap(name="config", data={"key": "value"})
        assert isinstance(r, ManagedResource)
        assert r.kind == "ConfigMap"
        assert r.manifest["data"]["key"] == "value"


class TestNamespace:
    def test_returns_managed_resource(self):
        r = namespace(name="prod")
        assert r.kind == "Namespace"
        assert r.manifest["metadata"]["name"] == "prod"
        assert "tiller.tirefireind.us/no-prefix" in r.markers


class TestStatefulset:
    def test_returns_managed_resource(self):
        r = statefulset(name="db", image="postgres:15", port=5432)
        assert r.kind == "StatefulSet"
        assert r.api_version == "apps/v1"

    def test_tiller_dev_selector(self):
        r = statefulset(name="db", image="postgres:15")
        ml = r.manifest["spec"]["selector"]["matchLabels"]
        assert ml == {"tiller.tirefireind.us/component": "db"}

    def test_service_name(self):
        r = statefulset(name="db", image="postgres:15", service_name="db-headless")
        assert r.manifest["spec"]["serviceName"] == "db-headless"

    def test_volume_claim_templates(self):
        vct = [
            {
                "metadata": {"name": "data"},
                "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "10Gi"}}},
            }
        ]
        r = statefulset(name="db", image="postgres:15", volume_claim_templates=vct)
        assert r.manifest["spec"]["volumeClaimTemplates"] == vct

    def test_host_aliases(self):
        aliases = [{"ip": "192.0.2.1", "hostnames": ["git.example.com"]}]
        r = statefulset(name="runner", image="forgejo/runner:12", host_aliases=aliases)
        assert r.manifest["spec"]["template"]["spec"]["hostAliases"] == aliases

    def test_extra_containers(self):
        sidecar = {"name": "dind", "image": "docker:27-dind"}
        r = statefulset(name="runner", image="forgejo/runner:12", extra_containers=[sidecar])
        containers = r.manifest["spec"]["template"]["spec"]["containers"]
        assert len(containers) == 2
        assert containers[1] == sidecar

    def test_affinity(self):
        affinity = {
            "podAntiAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {"topologyKey": "kubernetes.io/hostname"},
                ],
            },
        }
        r = statefulset(name="runner", image="forgejo/runner:12", affinity=affinity)
        assert r.manifest["spec"]["template"]["spec"]["affinity"] == affinity

    def test_affinity_default_omits_field(self):
        r = statefulset(name="runner", image="forgejo/runner:12")
        assert "affinity" not in r.manifest["spec"]["template"]["spec"]

    def test_update_strategy(self):
        strategy = {"type": "OnDelete"}
        r = statefulset(name="db", image="postgres:15", update_strategy=strategy)
        assert r.manifest["spec"]["updateStrategy"] == strategy

    def test_update_strategy_default_omits_field(self):
        r = statefulset(name="db", image="postgres:15")
        assert "updateStrategy" not in r.manifest["spec"]


class TestDaemonset:
    def test_returns_managed_resource(self):
        r = daemonset(name="logs", image="fluentd:latest")
        assert r.kind == "DaemonSet"
        assert "replicas" not in r.manifest["spec"]

    def test_tiller_dev_selector(self):
        r = daemonset(name="logs", image="fluentd:latest")
        ml = r.manifest["spec"]["selector"]["matchLabels"]
        assert ml == {"tiller.tirefireind.us/component": "logs"}

    def test_multi_container_pod(self):
        r = daemonset(
            name="worker",
            image="worker:latest",
            init_containers=[{"name": "init", "image": "busybox:latest"}],
            extra_containers=[{"name": "runner", "image": "runner:latest"}],
            affinity={"nodeAffinity": {"x": 1}},
            node_selector={"role": "build"},
            annotations={"a": "b"},
            update_strategy={"type": "RollingUpdate"},
        )
        spec = r.manifest["spec"]
        pod = spec["template"]["spec"]
        assert [c["name"] for c in pod["containers"]] == ["worker", "runner"]
        assert pod["initContainers"][0]["name"] == "init"
        assert pod["affinity"] == {"nodeAffinity": {"x": 1}}
        assert pod["nodeSelector"] == {"role": "build"}
        assert r.manifest["metadata"]["annotations"] == {"a": "b"}
        assert spec["updateStrategy"] == {"type": "RollingUpdate"}

    def test_tolerations(self):
        # A DaemonSet bypasses the scheduler's spreading but NOT taints, and it
        # carries no implicit toleration for a custom one. So a node tainted to
        # keep general cluster workloads off it -- a workstation opted in as a
        # build node, say -- also refuses the DaemonSet that was the entire
        # reason for adding the node, and does it by leaving the pod Pending
        # rather than by failing anything.
        taint = {
            "key": "example.com/dedicated",
            "operator": "Equal",
            "value": "builds",
            "effect": "NoSchedule",
        }
        r = daemonset(name="worker", image="worker:latest", tolerations=[taint])
        assert r.manifest["spec"]["template"]["spec"]["tolerations"] == [taint]

    def test_tolerations_omitted_when_unset(self):
        r = daemonset(name="logs", image="fluentd:latest")
        assert "tolerations" not in r.manifest["spec"]["template"]["spec"]


class TestJob:
    def test_returns_managed_resource(self):
        r = job(name="migrate", image="app:latest", command=["python", "migrate.py"])
        assert r.kind == "Job"
        assert r.api_version == "batch/v1"

    def test_active_deadline(self):
        r = job(name="migrate", image="app:latest", active_deadline_seconds=600)
        assert r.manifest["spec"]["activeDeadlineSeconds"] == 600


class TestServiceAccount:
    def test_returns_managed_resource(self):
        r = service_account(name="app-sa")
        assert r.kind == "ServiceAccount"
        assert r.manifest["metadata"]["name"] == "app-sa"

    def test_annotations(self):
        r = service_account(
            name="app-sa",
            annotations={"eks.amazonaws.com/role-arn": "arn:aws:iam::role/app"},
        )
        assert "eks.amazonaws.com/role-arn" in r.manifest["metadata"]["annotations"]


class TestRole:
    def test_returns_managed_resource(self):
        rules = [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]}]
        r = role(name="pod-reader", rules=rules)
        assert r.kind == "Role"
        assert r.manifest["rules"] == rules


class TestClusterRole:
    def test_returns_managed_resource(self):
        rules = [{"apiGroups": [""], "resources": ["nodes"], "verbs": ["get"]}]
        r = cluster_role(name="node-reader", rules=rules)
        assert r.kind == "ClusterRole"
        assert "tiller.tirefireind.us/no-prefix" in r.markers


class TestRoleBinding:
    def test_explicit_refs(self):
        sa = service_account(name="app-sa")
        r = role(name="pod-reader", rules=[])
        rb = role_binding(name="app-binding", role_ref=r, service_account_ref=sa)
        assert rb.kind == "RoleBinding"
        assert rb.manifest["roleRef"]["name"] == "pod-reader"
        assert any(s["name"] == "app-sa" for s in rb.manifest["subjects"])
        assert "roleRef.name" in rb.refs
        assert "subjects.0.name" in rb.refs

    def test_cluster_role_ref(self):
        cr = cluster_role(name="admin", rules=[])
        rb = role_binding(name="admin-binding", role_ref=cr)
        assert rb.manifest["roleRef"]["kind"] == "ClusterRole"


class TestClusterRoleBinding:
    def test_explicit_refs(self):
        sa = service_account(name="app-sa")
        cr = cluster_role(name="admin", rules=[])
        crb = cluster_role_binding(name="admin-binding", role_ref=cr, service_account_ref=sa)
        assert crb.kind == "ClusterRoleBinding"
        assert "tiller.tirefireind.us/no-prefix" in crb.markers
        assert "roleRef.name" in crb.refs


class TestNetworkPolicy:
    def test_returns_managed_resource(self):
        r = network_policy(
            name="deny-all",
            pod_selector={"tiller.tirefireind.us/component": "web"},
            policy_types=["Ingress", "Egress"],
        )
        assert r.kind == "NetworkPolicy"
        assert r.manifest["spec"]["policyTypes"] == ["Ingress", "Egress"]


class TestPodDisruptionBudget:
    def test_returns_managed_resource(self):
        r = pod_disruption_budget(name="web", min_available=1)
        assert r.kind == "PodDisruptionBudget"
        assert r.manifest["spec"]["minAvailable"] == 1

    def test_max_unavailable(self):
        r = pod_disruption_budget(name="web", max_unavailable="25%")
        assert r.manifest["spec"]["maxUnavailable"] == "25%"


class TestHorizontalPodAutoscaler:
    def test_returns_managed_resource(self):
        dep = deployment(name="web", image="nginx")
        r = horizontal_pod_autoscaler(
            name="web",
            target_ref=dep,
            min_replicas=2,
            max_replicas=10,
            target_cpu_utilization=80,
        )
        assert r.kind == "HorizontalPodAutoscaler"
        assert r.manifest["spec"]["scaleTargetRef"]["name"] == "web"
        assert r.manifest["spec"]["scaleTargetRef"]["kind"] == "Deployment"
        assert "spec.scaleTargetRef.name" in r.refs

    def test_cpu_utilization_metric(self):
        r = horizontal_pod_autoscaler(
            name="web",
            target_name="web",
            target_cpu_utilization=80,
        )
        metrics = r.manifest["spec"]["metrics"]
        assert metrics[0]["resource"]["target"]["averageUtilization"] == 80


class TestReplicasOmission:
    def test_deployment_replicas_none_omits_field(self):
        r = deployment(name="web", image="nginx", replicas=None)
        assert "replicas" not in r.manifest["spec"]

    def test_deployment_replicas_default_is_one(self):
        r = deployment(name="web", image="nginx")
        assert r.manifest["spec"]["replicas"] == 1

    def test_statefulset_replicas_none_omits_field(self):
        r = statefulset(name="db", image="postgres:15", replicas=None)
        assert "replicas" not in r.manifest["spec"]


class TestPrometheusAdapterConfig:
    def _rule(self) -> dict:
        return {
            "seriesQuery": 'my_metric_total{namespace!="",pod!=""}',
            "resources": {
                "overrides": {
                    "namespace": {"resource": "namespace"},
                    "pod": {"resource": "pod"},
                },
            },
            "name": {"matches": "^(.*)_total$", "as": "${1}_per_second"},
            "metricsQuery": "sum by (<<.GroupBy>>) (rate(<<.Series>>{<<.LabelMatchers>>}[1m]))",
        }

    def test_returns_configmap(self):
        r = prometheus_adapter_config(name="adapter-rules", rules=[self._rule()])
        assert isinstance(r, ManagedResource)
        assert r.kind == "ConfigMap"
        assert r.api_version == "v1"
        assert r.local_name == "adapter-rules"

    def test_default_key_is_config_yaml(self):
        r = prometheus_adapter_config(name="adapter-rules", rules=[self._rule()])
        assert "config.yaml" in r.manifest["data"]

    def test_rules_round_trip_through_yaml(self):
        rule = self._rule()
        r = prometheus_adapter_config(name="adapter-rules", rules=[rule])
        parsed = yaml.safe_load(r.manifest["data"]["config.yaml"])
        assert parsed == {"rules": [rule]}

    def test_external_and_resource_rules(self):
        external = [{"seriesQuery": "x", "metricsQuery": "y", "name": {"as": "x"}}]
        resource_rules = {"cpu": {"containerQuery": "z"}}
        r = prometheus_adapter_config(
            name="adapter-rules",
            rules=[self._rule()],
            external_rules=external,
            resource_rules=resource_rules,
        )
        parsed = yaml.safe_load(r.manifest["data"]["config.yaml"])
        assert parsed["externalRules"] == external
        assert parsed["resourceRules"] == resource_rules

    def test_empty_rules_produces_empty_document(self):
        r = prometheus_adapter_config(name="adapter-rules")
        # Empty config -- yaml dumps an empty dict as "{}\n".
        assert r.manifest["data"]["config.yaml"].strip() in {"{}", ""}

    def test_custom_key(self):
        r = prometheus_adapter_config(name="adapter-rules", rules=[self._rule()], key="rules.yaml")
        assert "rules.yaml" in r.manifest["data"]
        assert "config.yaml" not in r.manifest["data"]


class TestServiceAccountInPod:
    def test_deployment_with_service_account(self):
        r = deployment(name="web", image="nginx", service_account_name="app-sa")
        ps = r.manifest["spec"]["template"]["spec"]
        assert ps["serviceAccountName"] == "app-sa"

    def test_cronjob_with_service_account(self):
        r = cronjob(
            name="crawl",
            schedule="0 * * * *",
            image="app",
            service_account_name="job-sa",
        )
        ps = r.manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        assert ps["serviceAccountName"] == "job-sa"


class TestPvcMount:
    def test_basic(self):
        p = pvc(name="data", request="1Gi")
        vol, mnt = pvc_mount(p, "/data")
        assert vol == {"name": "data", "persistentVolumeClaim": {"claimName": "data"}}
        assert mnt == {"name": "data", "mountPath": "/data"}

    def test_read_only(self):
        p = pvc(name="data", request="1Gi")
        vol, mnt = pvc_mount(p, "/data", read_only=True)
        assert mnt["readOnly"] is True

    def test_custom_name(self):
        p = pvc(name="data", request="1Gi")
        vol, mnt = pvc_mount(p, "/data", name="my-vol")
        assert vol["name"] == "my-vol"
        assert mnt["name"] == "my-vol"


class TestConfigmapMount:
    def test_whole_mount(self):
        cm = configmap(name="cfg", data={"a": "1"})
        vol, mounts = configmap_mount(cm, "/etc/cfg")
        assert vol == {"name": "cfg", "configMap": {"name": "cfg"}}
        assert len(mounts) == 1
        assert mounts[0]["mountPath"] == "/etc/cfg"
        assert mounts[0]["readOnly"] is True

    def test_subpath_keys(self):
        cm = configmap(name="cfg", data={"a.txt": "1", "b.txt": "2"})
        vol, mounts = configmap_mount(cm, "/etc/cfg", keys=["a.txt", "b.txt"])
        assert len(mounts) == 2
        assert mounts[0]["mountPath"] == "/etc/cfg/a.txt"
        assert mounts[0]["subPath"] == "a.txt"
        assert mounts[1]["mountPath"] == "/etc/cfg/b.txt"

    def test_not_read_only(self):
        cm = configmap(name="cfg", data={"a": "1"})
        vol, mounts = configmap_mount(cm, "/etc/cfg", read_only=False)
        assert "readOnly" not in mounts[0]


class TestMergeMounts:
    def test_merge_pvc_and_configmap(self):
        p = pvc(name="data", request="1Gi")
        cm = configmap(name="cfg", data={"f": "v"})
        volumes, mounts = merge_mounts(
            pvc_mount(p, "/data"),
            configmap_mount(cm, "/etc/cfg", keys=["f"]),
        )
        assert len(volumes) == 2
        assert len(mounts) == 2
        assert volumes[0]["name"] == "data"
        assert volumes[1]["name"] == "cfg"
