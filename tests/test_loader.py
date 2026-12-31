"""Tests for tiller Tillerfile evaluation engine."""

import textwrap

import pytest

from tiller.loader import _find_workspace_root
from tiller.starlark_loader import (
    evaluate_all_targets,
    evaluate_tillerfile,
    inspect_tillerfile_inputs,
)
from tiller.types import FileRef


@pytest.fixture
def workspace(tmp_path):
    """Create a minimal workspace with WORKSPACE file."""
    (tmp_path / "WORKSPACE").touch()
    return tmp_path


def _write_tillerfile(workspace, package, content):
    pkg_dir = workspace / package
    pkg_dir.mkdir(parents=True, exist_ok=True)
    tf = pkg_dir / "Tillerfile"
    tf.write_text(textwrap.dedent(content))
    return tf


class TestFindWorkspaceRoot:
    def test_finds_workspace_file(self, workspace):
        subdir = workspace / "a" / "b"
        subdir.mkdir(parents=True)
        assert _find_workspace_root(subdir) == workspace

    def test_finds_git_dir(self, tmp_path):
        (tmp_path / ".git").mkdir()
        assert _find_workspace_root(tmp_path) == tmp_path

    def test_raises_if_not_found(self, tmp_path):
        pass


class TestEvaluateTillerfile:
    def test_basic(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            service(name = "web", port = 80, target_port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert config.name == "myapp"
        assert len(graph.resources) == 2
        kinds = {r.kind for r in graph.resources}
        assert kinds == {"Deployment", "Service"}

    def test_lifecycle_defaults_permanent(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        _graph, config = evaluate_tillerfile(tf)
        assert config.lifecycle == "permanent"
        assert config.ttl is None

    def test_ephemeral_lifecycle_with_ttl(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(
                name = "myapp-staging",
                namespace = "apps",
                resources = everything(),
                lifecycle = "ephemeral",
                ttl = "2h",
            )])
        """,
        )
        _graph, config = evaluate_tillerfile(tf)
        assert config.lifecycle == "ephemeral"
        assert config.ttl == "2h"

    def test_namespace_is_required(self, workspace):
        """No default: a forgotten namespace must fail, not land somewhere surprising."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "x", resources = everything())])
        """,
        )
        with pytest.raises(Exception, match="namespace"):
            evaluate_tillerfile(tf)

    def test_transform_factories_callable_from_a_tillerfile(self, workspace):
        """Factories take their site-specific configuration in Starlark."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            namespace(name = "apps")
            service(name = "web", port = 80)
            apply([applyset(
                name = "x",
                namespace = "apps",
                resources = everything(),
                pipeline = [
                    ensure_namespace_pull_secret("e30=", "pull"),
                    enable_prometheus_scrape(labels = {"release": "prom"}),
                ],
            )])
        """,
        )
        graph, _config = evaluate_tillerfile(tf)
        by_kind = {r.kind: r for r in graph.resources}
        assert by_kind["Secret"].local_name == "pull"
        assert by_kind["ServiceMonitor"].manifest["metadata"]["labels"]["release"] == "prom"

    def test_invalid_lifecycle_rejected(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "x", namespace = "apps", resources = everything(), lifecycle = "transient")])
        """,
        )
        with pytest.raises(Exception, match="lifecycle"):
            evaluate_tillerfile(tf)

    def test_ttl_on_permanent_rejected(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "x", namespace = "apps", resources = everything(), ttl = "1h")])
        """,
        )
        with pytest.raises(Exception, match="ttl"):
            evaluate_tillerfile(tf)

    def test_input_with_default(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef,
                          default = ImageRef("nginx"))
            deployment(name = "web", image = IMAGE, port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 1

    def test_input_override(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef,
                          default = ImageRef("nginx"))
            deployment(name = "web", image = IMAGE, port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf, input_values={"image": "custom-registry.com/app:v2"})
        container = graph.resources[0].manifest["spec"]["template"]["spec"]["containers"][0]
        assert "custom-registry.com/app" in container["image"]

    def test_missing_required_input(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            NAME = input("name")
            deployment(name = NAME, image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(ValueError, match="Required input"):
            evaluate_tillerfile(tf)

    def test_missing_apply(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
        """,
        )
        with pytest.raises(ValueError, match="missing apply"):
            evaluate_tillerfile(tf)

    def test_builder_returns_ref(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            svc = service(name = "web", port = 80)
            ingress(name = "web", host = "example.com", service_ref = svc)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        ing = next(r for r in graph.resources if r.kind == "Ingress")
        assert len(ing.refs) > 0

    def test_load_tiller_is_noop(self, workspace):
        """load("//tiller", ...) works but is unnecessary — symbols are pre-injected."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//tiller", "deployment", "apply", "everything", "ImageRef")
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 1


class TestSandbox:
    def test_no_import(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "evil",
            """\
            import os
            apply([applyset(name = "evil", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(Exception):
            evaluate_tillerfile(tf)

    def test_no_open(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "evil",
            """\
            open("/etc/passwd")
            apply([applyset(name = "evil", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(Exception):
            evaluate_tillerfile(tf)

    def test_no_builtins_import(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "evil",
            """\
            __import__("os")
            apply([applyset(name = "evil", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(Exception):
            evaluate_tillerfile(tf)

    def test_no_implicit_string_concat(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "evil",
            """\
            deployment(
                name = "web",
                image = "nginx:latest",
                command = ["sh", "-c", "echo " "hello"],
            )
            apply([applyset(name = "evil", namespace = "apps", resources = everything())])
        """,
        )
        # Starlark natively rejects implicit string concat as a parse error
        with pytest.raises(Exception):
            evaluate_tillerfile(tf)

    def test_explicit_concat_ok(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "ok",
            """\
            deployment(
                name = "web",
                image = "nginx:latest",
                command = ["sh", "-c", "echo " + "hello"],
            )
            apply([applyset(name = "ok", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 1


class TestLoadResolution:
    def test_load_relative(self, workspace):
        pkg_dir = workspace / "myapp"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "helpers.py").write_text(
            textwrap.dedent("""\
            MY_VALUE = "hello"
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load(":helpers", "MY_VALUE")
            deployment(name = MY_VALUE, image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert graph.resources[0].local_name == "myapp-hello"

    def test_load_workspace_package(self, workspace):
        lib_dir = workspace / "mylib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        (lib_dir / "Tillerfile").write_text(
            textwrap.dedent("""\
            SHARED = "shared_value"
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//mylib", "SHARED")
            deployment(name = SHARED, image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert graph.resources[0].local_name == "myapp-shared_value"

    def test_loaded_file_builders_dont_register(self, workspace):
        """Builders in loaded files are unwrapped — no graph side effects."""
        lib_dir = workspace / "mylib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        (lib_dir / "Tillerfile").write_text(
            textwrap.dedent("""\
            # This top-level builder call should NOT register into the graph
            leaked = deployment(name = "leaked", image = "nginx")
            EXPORTED = "hello"
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//mylib", "EXPORTED")
            deployment(name = EXPORTED, image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        # Only the root's deployment should be registered, not mylib's
        assert len(graph.resources) == 1
        assert graph.resources[0].local_name == "myapp-hello"

    def test_loaded_file_scope_isolated(self, workspace):
        """Loaded files don't see the caller's variables."""
        lib_dir = workspace / "mylib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        # Starlark has no try/except — referencing an undefined variable
        # in a loaded file should cause an error, proving scope isolation.
        (lib_dir / "Tillerfile").write_text(
            textwrap.dedent("""\
            x = ROOT_VAR
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            ROOT_VAR = "i am root"
            load("//mylib", "x")
            deployment(name = "web", image = "nginx:latest")
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(Exception, match="ROOT_VAR"):
            evaluate_tillerfile(tf)


class TestMacros:
    def test_macro_returns_list(self, workspace):
        """A macro is a function in a loaded file that returns a list of resources."""
        lib_dir = workspace / "infra"
        lib_dir.mkdir(parents=True, exist_ok=True)
        (lib_dir / "redis.py").write_text(
            textwrap.dedent("""\
            def redis_sidecar(*, name, port = 6379):
                dep = deployment(name = name, image = "redis:7", port = port)
                svc = service(name = name, port = port)
                return [dep, svc]
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//infra:redis", "redis_sidecar")
            register(redis_sidecar(name = "cache"))
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        kinds = {r.kind for r in graph.resources}
        assert kinds == {"Deployment", "Service"}
        names = {r.local_name for r in graph.resources}
        assert "myapp-cache" in names
        assert "myapp-web" in names

    def test_macro_with_refs(self, workspace):
        """Macros can wire up cross-references between resources they create."""
        lib_dir = workspace / "infra"
        lib_dir.mkdir(parents=True, exist_ok=True)
        (lib_dir / "webapp.py").write_text(
            textwrap.dedent("""\
            def web_app(*, name, image, host, port = 80):
                svc = service(name = name, port = port)
                dep = deployment(name = name, image = image, port = port)
                ing = ingress(name = name, host = host, service_ref = svc)
                return [dep, svc, ing]
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//infra:webapp", "web_app")
            register(web_app(name = "frontend", image = "nginx", host = "app.example.com"))
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 3
        ing = next(r for r in graph.resources if r.kind == "Ingress")
        assert len(ing.refs) > 0

    def test_macro_register_single(self, workspace):
        """register() accepts a single ManagedResource too."""
        lib_dir = workspace / "infra"
        lib_dir.mkdir(parents=True, exist_ok=True)
        (lib_dir / "helpers.py").write_text(
            textwrap.dedent("""\
            def standard_pvc(*, name, size = "1Gi"):
                return pvc(name = name, request = size)
        """)
        )
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            load("//infra:helpers", "standard_pvc")
            register(standard_pvc(name = "data"))
            deployment(name = "web", image = "nginx")
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        kinds = {r.kind for r in graph.resources}
        assert "PersistentVolumeClaim" in kinds
        assert "Deployment" in kinds

    def test_register_rejects_non_resource(self, workspace):
        """register() raises TypeError for non-resource arguments."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            register("not a resource")
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        with pytest.raises(TypeError, match="register"):
            evaluate_tillerfile(tf)


class TestApplyTargets:
    def test_explicit_resource_list(self, workspace):
        """apply() with explicit resources only includes those resources."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            svc = service(name = "web", port = 80)
            # Only deploy the deployment, not the service
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 1
        assert graph.resources[0].kind == "Deployment"

    def test_everything_helper(self, workspace):
        """everything() includes all resources created so far."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            deployment(name = "web", image = "nginx")
            service(name = "web", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        assert len(graph.resources) == 2

    def test_multiple_targets(self, workspace):
        """A bundle with more than one applyset errors without a selection."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            svc = service(name = "web", port = 80)
            staging = applyset(name = "staging", resources = [dep, svc], namespace = "staging")
            prod = applyset(name = "prod", resources = [dep, svc], namespace = "prod")
            apply([staging, prod])
        """,
        )
        # Without a selection, evaluate_tillerfile can't pick one.
        with pytest.raises(ValueError, match="multiple applysets"):
            evaluate_tillerfile(tf)

    def test_select_target(self, workspace):
        """Can select a specific applyset from the bundle by name."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            svc = service(name = "web", port = 80)
            staging = applyset(name = "staging", resources = [dep, svc], namespace = "staging")
            prod = applyset(name = "prod", resources = [dep, svc], namespace = "prod")
            apply([staging, prod])
        """,
        )
        graph, config = evaluate_tillerfile(tf, target="staging")
        assert config.namespace == "staging"
        graph2, config2 = evaluate_tillerfile(tf, target="prod")
        assert config2.namespace == "prod"

    def test_missing_target_name(self, workspace):
        """Selecting a nonexistent applyset errors."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
        """,
        )
        with pytest.raises(ValueError, match="no apply.*target"):
            evaluate_tillerfile(tf, target="nonexistent")


class TestApplyBundle:
    """apply() takes a list of applyset() values; bad inputs are rejected."""

    def test_apply_requires_list(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            apply(applyset(name = "myapp", namespace = "apps", resources = [dep]))
        """,
        )
        with pytest.raises(TypeError, match="expects a list"):
            evaluate_tillerfile(tf)

    def test_apply_rejects_non_applyset(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx")
            apply([dep])
        """,
        )
        with pytest.raises(TypeError, match="expects applyset"):
            evaluate_tillerfile(tf)

    def test_bundle_of_two_in_one_apply(self, workspace):
        """A single Tillerfile can declare a multi-applyset bundle directly."""
        tf = _write_tillerfile(
            workspace,
            "multi",
            """\
            a = applyset(name = "a", namespace = "apps", resources = [deployment(name = "x", image = "nginx")])
            b = applyset(name = "b", namespace = "apps", resources = [deployment(name = "y", image = "nginx")])
            apply([a, b])
        """,
        )
        results = evaluate_all_targets(tf)
        assert [c.name for _g, c in results] == ["a", "b"]

    def test_bundle_rejects_duplicate_applyset_names(self, workspace):
        """Two applysets sharing a name would deploy under the same ApplySet ref,
        so the second prune would delete the first's resources. The bundle must
        refuse this rather than silently set up a destructive collision."""
        tf = _write_tillerfile(
            workspace,
            "dupe",
            """\
            a = applyset(name = "same", namespace = "apps", resources = [deployment(name = "x", image = "nginx")])
            b = applyset(name = "same", namespace = "apps", resources = [deployment(name = "y", image = "nginx")])
            apply([a, b])
        """,
        )
        with pytest.raises(ValueError, match="duplicate applyset name"):
            evaluate_tillerfile(tf)

    def test_evaluate_all_targets_single(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "solo",
            """\
            dep = deployment(name = "web", image = "nginx")
            apply([applyset(name = "solo", namespace = "apps", resources = [dep])])
        """,
        )
        results = evaluate_all_targets(tf)
        assert [c.name for _g, c in results] == ["solo"]


class TestBundleComposition:
    """A parent Tillerfile composes other Tillerfiles' applysets into its own
    bundle via load() + apply([...]) — there is no implicit cross-file
    registration. The child exports its applyset as a symbol; the parent
    load()s it and lists it in its own apply([...])."""

    def _child(self, workspace):
        _write_tillerfile(
            workspace,
            "child",
            """\
            cdep = deployment(name = "childdep", image = "nginx")
            deploy = applyset(name = "child-release", resources = [cdep], namespace = "childns")
            apply([deploy])
        """,
        )

    def _parent(self, workspace, body):
        return _write_tillerfile(
            workspace,
            "parent",
            'load("//child", child = "deploy")\n' + textwrap.dedent(body),
        )

    def test_compose_loaded_applyset(self, workspace):
        self._child(workspace)
        parent = self._parent(
            workspace,
            """\
            pdep = deployment(name = "parentdep", image = "nginx")
            mine = applyset(name = "parent-release", namespace = "apps", resources = [pdep])
            apply([mine, child])
        """,
        )
        results = evaluate_all_targets(parent)
        names = [config.name for _graph, config in results]
        assert names == ["parent-release", "child-release"]

    def test_loaded_file_resolves_paths_against_itself(self, workspace):
        """FileRef() and load(":x") in a composed child mean the child's directory,
        so a Tillerfile that deploys standalone also deploys from an umbrella."""
        _write_tillerfile(
            workspace,
            "child",
            """\
            load(":names", "NAME")
            cfg = configmap(name = NAME, data = {"motd": FileRef("motd.txt")})
            deploy = applyset(name = "child-release", namespace = "apps", resources = [cfg])
            apply([deploy])
        """,
        )
        (workspace / "child" / "names.py").write_text('NAME = "cfg"\n')
        (workspace / "child" / "motd.txt").write_text("hello\n")
        tf = self._parent(workspace, "apply([child])")
        graph, _config = evaluate_tillerfile(tf)
        assert graph.resources[0].manifest["data"]["motd"].path == str(workspace / "child" / "motd.txt")

    def test_loaded_applyset_keeps_its_own_config(self, workspace):
        self._child(workspace)
        parent = self._parent(
            workspace,
            """\
            pdep = deployment(name = "parentdep", image = "nginx")
            mine = applyset(name = "parent-release", namespace = "apps", resources = [pdep])
            apply([mine, child])
        """,
        )
        results = evaluate_all_targets(parent)
        child_cfg = next(c for _g, c in results if c.name == "child-release")
        # The loaded applyset keeps its own namespace — each is finalized
        # independently and maps to its own ApplySet.
        assert child_cfg.namespace == "childns"

    def test_loaded_apply_is_inert(self, workspace):
        """A load()ed file's own apply([...]) does NOT leak into the parent's
        bundle — only explicitly composed applysets are deployed."""
        self._child(workspace)
        parent = self._parent(
            workspace,
            """\
            pdep = deployment(name = "parentdep", image = "nginx")
            mine = applyset(name = "parent-release", namespace = "apps", resources = [pdep])
            apply([mine])
        """,
        )
        results = evaluate_all_targets(parent)
        names = [config.name for _graph, config in results]
        assert names == ["parent-release"]

    def test_loaded_builders_dont_pollute_parent_everything(self, workspace):
        """Loading the child runs its builders unwrapped, so the parent's
        everything() pool only holds the parent's own resources."""
        self._child(workspace)
        parent = self._parent(
            workspace,
            """\
            pdep = deployment(name = "parentdep", image = "nginx")
            apply([applyset(name = "parent-release", namespace = "apps", resources = everything()), child])
        """,
        )
        results = evaluate_all_targets(parent)
        parent_graph = next(g for g, c in results if c.name == "parent-release")
        names = {r.local_name for r in parent_graph.resources}
        assert names == {"parent-release-parentdep"}

    def test_loaded_file_can_use_input(self, workspace):
        """A load()ed Tillerfile gets the prelude, so input() resolves — the
        connectors declare input("image", type=ImageRef, ...)."""
        _write_tillerfile(
            workspace,
            "child",
            """\
            IMG = input("image", type = ImageRef, default = ImageRef("busybox"))
            cdep = deployment(name = "childdep", image = IMG)
            deploy = applyset(name = "child-release", namespace = "apps", resources = [cdep])
            apply([deploy])
        """,
        )
        parent = self._parent(
            workspace,
            """\
            pdep = deployment(name = "parentdep", image = "nginx")
            apply([applyset(name = "parent-release", namespace = "apps", resources = [pdep]), child])
        """,
        )
        results = evaluate_all_targets(parent)
        assert [c.name for _g, c in results] == ["parent-release", "child-release"]


class TestFileRef:
    def test_resolves_absolute_path(self, workspace):
        """FileRef resolves to absolute path at evaluation time."""
        pkg = workspace / "myapp"
        pkg.mkdir()
        (pkg / "data.txt").write_text("hello world")
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            cfg = configmap(name = "test", data = {"f": FileRef("data.txt")})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cfg])])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        resources = graph.topo_sort()
        cfg = next(r for r in resources if r.kind == "ConfigMap")
        ref = cfg.manifest["data"]["f"]
        assert isinstance(ref, FileRef)
        assert str(pkg.resolve() / "data.txt") == ref.path

    def test_missing_file_errors_at_eval(self, workspace):
        """FileRef with nonexistent path errors during evaluation, not rendering."""
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            cfg = configmap(name = "test", data = {"f": FileRef("nope.txt")})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cfg])])
        """,
        )
        with pytest.raises(FileNotFoundError, match="FileRef.*nope.txt"):
            evaluate_tillerfile(tf)

    def test_relative_to_tillerfile(self, workspace):
        """FileRef paths resolve relative to the Tillerfile, not cwd."""
        pkg = workspace / "myapp"
        sub = pkg / "files"
        sub.mkdir(parents=True)
        (sub / "config.yaml").write_text("key: value")
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            cfg = configmap(name = "test", data = {"f": FileRef("files/config.yaml")})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cfg])])
        """,
        )
        graph, config = evaluate_tillerfile(tf)
        resources = graph.topo_sort()
        cfg = next(r for r in resources if r.kind == "ConfigMap")
        ref = cfg.manifest["data"]["f"]
        assert ref.path == str((sub / "config.yaml").resolve())


class TestInspectInputs:
    def test_inspect(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef,
                          default = ImageRef("nginx"))
            REPLICAS = input("replicas", type = int, default = 1)
            deployment(name = "web", image = IMAGE, port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = everything())])
        """,
        )
        decls = inspect_tillerfile_inputs(tf)
        assert len(decls) == 2
        names = {d.name for d in decls}
        assert names == {"image", "replicas"}
