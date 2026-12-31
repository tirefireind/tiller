"""Tests for tiller.handlers — implicit ref discovery via kind handlers."""

from tiller.builders import (
    cluster_role,
    cluster_role_binding,
    cronjob,
    daemonset,
    deployment,
    horizontal_pod_autoscaler,
    ingress,
    job,
    pvc,
    role,
    role_binding,
    secret,
    service,
    service_account,
    statefulset,
)
from tiller.handlers import get_handler
from tiller.types import K8sSecretKeyRef


def _name_index(*resources):
    return {r.local_name: r for r in resources}


class TestDeploymentHandler:
    def test_discover_pvc_ref(self):
        vol = pvc(name="data", request="1Gi")
        dep = deployment(
            name="web",
            image="nginx",
            volumes=[{"name": "d", "persistentVolumeClaim": {"claimName": "data"}}],
        )
        handler = get_handler("Deployment")
        handler.discover_refs(dep, _name_index(vol, dep))
        assert any(ref._target is vol for ref in dep.refs.values())

    def test_discover_secret_env_ref(self):
        sec = secret(name="creds", data={"pw": "x"})
        dep = deployment(
            name="web",
            image="nginx",
            env={"PW": K8sSecretKeyRef("creds", "pw")},
        )
        handler = get_handler("Deployment")
        handler.discover_refs(dep, _name_index(sec, dep))
        assert any(ref._target is sec for ref in dep.refs.values())

    def test_find_image_refs(self):
        dep = deployment(name="web", image="nginx:1.25")
        handler = get_handler("Deployment")
        locs = handler.find_image_refs(dep)
        assert len(locs) == 1
        assert locs[0].value == "nginx:1.25"

    def test_inject_pull_secret(self):
        dep = deployment(name="web", image="nginx")
        handler = get_handler("Deployment")
        handler.inject_pull_secret(dep, "my-pull-secret")
        ps = dep.manifest["spec"]["template"]["spec"]["imagePullSecrets"]
        assert any(s["name"] == "my-pull-secret" for s in ps)


class TestCronJobHandler:
    def test_discover_pvc_ref(self):
        vol = pvc(name="data", request="1Gi")
        cj = cronjob(
            name="job",
            schedule="* * * * *",
            image="alpine",
            volumes=[{"name": "d", "persistentVolumeClaim": {"claimName": "data"}}],
        )
        handler = get_handler("CronJob")
        handler.discover_refs(cj, _name_index(vol, cj))
        assert any(ref._target is vol for ref in cj.refs.values())

    def test_find_image_refs(self):
        cj = cronjob(name="job", schedule="* * * * *", image="alpine:3.18")
        handler = get_handler("CronJob")
        locs = handler.find_image_refs(cj)
        assert len(locs) == 1
        assert locs[0].value == "alpine:3.18"


class TestIngressHandler:
    def test_discover_service_ref(self):
        svc = service(name="web", port=80)
        ing = ingress(name="web-ingress", host="example.com", service_name="web")
        handler = get_handler("Ingress")
        handler.discover_refs(ing, _name_index(svc, ing))
        assert any(ref._target is svc for ref in ing.refs.values())

    def test_no_image_refs(self):
        ing = ingress(name="web", host="example.com")
        handler = get_handler("Ingress")
        assert handler.find_image_refs(ing) == []


class TestServiceHandler:
    def test_no_refs(self):
        svc = service(name="web", port=80)
        handler = get_handler("Service")
        handler.discover_refs(svc, _name_index(svc))
        assert len(svc.refs) == 0


class TestStatefulSetHandler:
    def test_discover_pvc_ref(self):
        vol = pvc(name="data", request="1Gi")
        ss = statefulset(
            name="db",
            image="postgres:15",
            volumes=[{"name": "d", "persistentVolumeClaim": {"claimName": "data"}}],
        )
        handler = get_handler("StatefulSet")
        handler.discover_refs(ss, _name_index(vol, ss))
        assert any(ref._target is vol for ref in ss.refs.values())

    def test_find_image_refs(self):
        ss = statefulset(name="db", image="postgres:15")
        handler = get_handler("StatefulSet")
        locs = handler.find_image_refs(ss)
        assert len(locs) == 1
        assert locs[0].value == "postgres:15"


class TestDaemonSetHandler:
    def test_find_image_refs(self):
        ds = daemonset(name="logs", image="fluentd:latest")
        handler = get_handler("DaemonSet")
        locs = handler.find_image_refs(ds)
        assert len(locs) == 1


class TestJobHandler:
    def test_find_image_refs(self):
        j = job(name="migrate", image="app:v1", command=["migrate"])
        handler = get_handler("Job")
        locs = handler.find_image_refs(j)
        assert len(locs) == 1
        assert locs[0].value == "app:v1"


class TestServiceAccountDiscovery:
    def test_deployment_discovers_sa_ref(self):
        sa = service_account(name="app-sa")
        dep = deployment(name="web", image="nginx", service_account_name="app-sa")
        handler = get_handler("Deployment")
        handler.discover_refs(dep, _name_index(sa, dep))
        assert any(ref._target is sa for ref in dep.refs.values())

    def test_cronjob_discovers_sa_ref(self):
        sa = service_account(name="job-sa")
        cj = cronjob(
            name="crawl",
            schedule="0 * * * *",
            image="app",
            service_account_name="job-sa",
        )
        handler = get_handler("CronJob")
        handler.discover_refs(cj, _name_index(sa, cj))
        assert any(ref._target is sa for ref in cj.refs.values())


class TestRoleBindingHandler:
    def test_discover_role_ref(self):
        r = role(name="pod-reader", rules=[])
        rb = role_binding(name="binding", role_name="pod-reader")
        handler = get_handler("RoleBinding")
        handler.discover_refs(rb, _name_index(r, rb))
        assert any(ref._target is r for ref in rb.refs.values())

    def test_discover_sa_ref(self):
        sa = service_account(name="app-sa")
        rb = role_binding(
            name="binding",
            role_name="pod-reader",
            subjects=[{"kind": "ServiceAccount", "name": "app-sa"}],
        )
        handler = get_handler("RoleBinding")
        handler.discover_refs(rb, _name_index(sa, rb))
        assert any(ref._target is sa for ref in rb.refs.values())


class TestClusterRoleBindingHandler:
    def test_discover_cluster_role_ref(self):
        cr = cluster_role(name="admin", rules=[])
        crb = cluster_role_binding(name="admin-bind", role_name="admin")
        handler = get_handler("ClusterRoleBinding")
        handler.discover_refs(crb, _name_index(cr, crb))
        assert any(ref._target is cr for ref in crb.refs.values())


class TestHPAHandler:
    def test_discover_target_ref(self):
        dep = deployment(name="web", image="nginx")
        hpa = horizontal_pod_autoscaler(
            name="web-hpa",
            target_name="web",
            target_cpu_utilization=80,
        )
        handler = get_handler("HorizontalPodAutoscaler")
        handler.discover_refs(hpa, _name_index(dep, hpa))
        assert any(ref._target is dep for ref in hpa.refs.values())


class TestDefaultHandler:
    def test_unknown_kind(self):
        handler = get_handler("CustomThing")
        assert handler.kind == "CustomThing"
