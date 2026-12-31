"""Tests for tiller.render — full pipeline round-trip."""

import textwrap

import pytest
import yaml

from tiller.render import render_all_targets, render_pipeline, resolve_target_path


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "WORKSPACE").touch()
    return tmp_path


def _write_tillerfile(workspace, package, content):
    pkg_dir = workspace / package
    pkg_dir.mkdir(parents=True, exist_ok=True)
    tf = pkg_dir / "Tillerfile"
    tf.write_text(textwrap.dedent(content))
    return tf


class TestRenderPipeline:
    def test_full_round_trip(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx:latest", port = 80)
            svc = service(name = "web", port = 80, target_port = 80)

            apply([applyset(
                name = "myapp",
                namespace = "apps",
                resources = [dep, svc],
            )])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = list(yaml.safe_load_all(output))
        docs = [d for d in docs if d is not None]
        assert len(docs) == 2

        names = {d["metadata"]["name"] for d in docs}
        assert "myapp-web" in names

        for doc in docs:
            assert doc["metadata"]["namespace"] == "apps"

        for doc in docs:
            labels = doc["metadata"]["labels"]
            assert labels["tiller.tirefireind.us/release"] == "myapp"
            assert labels["tiller.tirefireind.us/managed-by"] == "tiller"

    def test_with_refs(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            svc = service(name = "web", port = 80)
            ing = ingress(name = "web", host = "example.com", service_ref = svc)

            apply([applyset(
                name = "myapp",
                namespace = "apps",
                resources = [svc, ing],
            )])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = [d for d in yaml.safe_load_all(output) if d]

        ing = next(d for d in docs if d["kind"] == "Ingress")
        backend_name = ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"]
        assert backend_name == "myapp-web"

    def test_pin_images(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "registry.example.com/app:v1", port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline(
            "myapp",
            pins={"registry.example.com/app": "sha256:abc123"},
            secret_mode="redacted",
        )
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        image = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        assert image == "registry.example.com/app@sha256:abc123"

    def test_input_override(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef,
                          default = ImageRef("nginx"))

            dep = deployment(name = "web", image = IMAGE, port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline(
            "myapp",
            inputs={"image": "custom:v3"},
            secret_mode="redacted",
        )
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        image = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        assert "custom" in image

    def test_imageref_input_resolves_to_pinned_string_at_eval(self, workspace, monkeypatch):
        """An ImageRef input comes back as a concrete pinned STRING — so a
        Tillerfile can str()/concat/embed it (e.g. a pod template inside a
        ConfigMap), exactly like a resolved secret. The pin is applied at
        eval time, not just as a post-render manifest walk."""
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef,
                          default = ImageRef("registry.example.com/app",
                                             digest = "sha256:0000000000000000000000000000000000000000000000000000000000000000"))
            # The whole point: IMAGE is a string here, embeddable anywhere.
            cm = configmap(name = "tmpl", data = {"image.txt": IMAGE})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cm])])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline(
            "myapp",
            pins={"registry.example.com/app": "sha256:abc123"},
            secret_mode="redacted",
        )
        docs = [d for d in yaml.safe_load_all(output) if d]
        cm = next(d for d in docs if d["kind"] == "ConfigMap")
        # Embedded in a plain string field, the pin still applied at eval.
        assert cm["data"]["image.txt"] == "registry.example.com/app@sha256:abc123"

    def test_imageref_input_concatenates_like_a_string(self, workspace, monkeypatch):
        """str-concatenation on an ImageRef input works (it IS a string)."""
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMAGE = input("image", type = ImageRef, default = ImageRef("nginx", tag = "1"))
            cm = configmap(name = "c", data = {"ref": "image=" + IMAGE})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cm])])
        """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = [d for d in yaml.safe_load_all(output) if d]
        cm = next(d for d in docs if d["kind"] == "ConfigMap")
        assert cm["data"]["ref"] == "image=nginx:1"


class TestImageRefRendering:
    """ImageRef values must render as their string form no matter where
    in the manifest they land. The builder functions convert at their
    `image=` argument, but user-composed dicts (e.g. `extra_containers`
    sidecars) reach yaml.dump with the raw ImageRef — without a
    representer, PyYAML emits the `!!python/object:` tag shape.
    """

    def test_imageref_in_image_kwarg(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            ref = ImageRef("registry.example.com/svc", tag = "v1")
            dep = deployment(name = "svc", image = ref)
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
            """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        image = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        assert image == "registry.example.com/svc:v1"

    def test_imageref_in_extra_container(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            main_ref = ImageRef("registry.example.com/main", tag = "latest")
            side_ref = ImageRef("registry.example.com/side", tag = "v2")
            dep = deployment(
                name = "svc",
                image = main_ref,
                extra_containers = [
                    {"name": "sidecar", "image": side_ref},
                ],
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
            """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        containers = dep["spec"]["template"]["spec"]["containers"]
        assert len(containers) == 2
        assert containers[0]["image"] == "registry.example.com/main:latest"
        assert containers[1]["image"] == "registry.example.com/side:v2"
        # Guard against the regression-we-just-fixed: no `!!python/object`
        # tags in the rendered text.
        assert "!!python/object" not in output

    def test_pin_substitutes_imageref_in_raw_manifest(self, workspace, monkeypatch):
        """An `input(type=ImageRef)` embedded in a raw ManagedResource manifest
        must still get rewritten by --pin. Without the ImageRef branch in
        pin_images() the pin silently no-ops and the cluster pulls the tagged
        version instead of the pinned digest.
        """
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            IMG = input("image", type = ImageRef, default = ImageRef("registry.example.com/raw", tag = "v1"))
            dep = ManagedResource(
                manifest = {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": {"name": "svc"},
                    "spec": {
                        "selector": {"matchLabels": {"a": "b"}},
                        "template": {
                            "metadata": {"labels": {"a": "b"}},
                            "spec": {"containers": [{"name": "c", "image": IMG}]},
                        },
                    },
                },
                local_name = "svc",
                kind = "Deployment",
                api_version = "apps/v1",
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
            """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline(
            "myapp",
            pins={"registry.example.com/raw": "sha256:beef"},
            secret_mode="redacted",
        )
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        image = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        assert image == "registry.example.com/raw@sha256:beef"

    def test_imageref_digest(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            ref = ImageRef(
                "registry.example.com/svc",
                digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            )
            dep = deployment(
                name = "svc",
                image = "ignored:latest",
                extra_containers = [{"name": "side", "image": ref}],
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep])])
            """,
        )
        monkeypatch.chdir(workspace)
        output = render_pipeline("myapp", secret_mode="redacted")
        docs = [d for d in yaml.safe_load_all(output) if d]
        dep = next(d for d in docs if d["kind"] == "Deployment")
        side = dep["spec"]["template"]["spec"]["containers"][1]
        assert side["image"] == ("registry.example.com/svc@sha256:" + "a" * 64)


class TestResolveTargetPath:
    def test_explicit_path(self, workspace):
        tf = _write_tillerfile(workspace, "myapp", "")
        assert resolve_target_path(str(tf)) == tf

    def test_package_name(self, workspace, monkeypatch):
        _write_tillerfile(workspace, "myapp", "")
        monkeypatch.chdir(workspace)
        path = resolve_target_path("myapp")
        assert path == workspace / "myapp" / "Tillerfile"

    def test_not_found(self, workspace, monkeypatch):
        monkeypatch.chdir(workspace)
        with pytest.raises(FileNotFoundError):
            resolve_target_path("nonexistent")

    def test_relative_path_resolves_against_workspace_root(self, workspace, tmp_path, monkeypatch):
        # A relative file-path target must resolve against --workspace-root even when
        # cwd is elsewhere (e.g. `tiller apply --descriptor` under `bazel run`, whose
        # cwd is the runfiles tree, not the workspace).
        _write_tillerfile(workspace, "myapp", "")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        path = resolve_target_path("myapp/Tillerfile", workspace_root=workspace)
        assert path == workspace / "myapp" / "Tillerfile"

    def test_directory_path(self, tmp_path):
        """`apps/web` names a directory; its Tillerfile is the target."""
        tf = tmp_path / "apps" / "web" / "Tillerfile"
        tf.parent.mkdir(parents=True)
        tf.touch()
        assert resolve_target_path("apps/web", workspace_root=tmp_path) == tf
        assert resolve_target_path(str(tf.parent)) == tf

    def test_directory_without_tillerfile(self, tmp_path, monkeypatch):
        """The workspace's directory is the one meant, even if the cwd has a usable one."""
        workspace = tmp_path / "workspace"
        (workspace / "apps" / "web").mkdir(parents=True)
        decoy = tmp_path / "elsewhere" / "apps" / "web" / "Tillerfile"
        decoy.parent.mkdir(parents=True)
        decoy.touch()
        monkeypatch.chdir(tmp_path / "elsewhere")
        with pytest.raises(FileNotFoundError):
            resolve_target_path("apps/web", workspace_root=workspace)


class TestRenderAllTargets:
    def test_renders_umbrella_plus_composed(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "child",
            """\
            cdep = deployment(name = "childdep", image = "busybox:latest")
            deploy = applyset(name = "child-release", resources = [cdep], namespace = "childns")
            apply([deploy])
        """,
        )
        _write_tillerfile(
            workspace,
            "parent",
            """\
            load("//child", child = "deploy")
            pdep = deployment(name = "parentdep", image = "nginx:latest")
            mine = applyset(name = "parent-release", namespace = "apps", resources = [pdep])
            apply([mine, child])
        """,
        )
        monkeypatch.chdir(workspace)

        results = render_all_targets("parent")
        assert [config.name for _yaml, config in results] == ["parent-release", "child-release"]

        # Each target renders independently — its own resources, its own namespace.
        by_name = {config.name: y for y, config in results}
        parent_docs = [d for d in yaml.safe_load_all(by_name["parent-release"]) if d]
        child_docs = [d for d in yaml.safe_load_all(by_name["child-release"]) if d]
        assert parent_docs[0]["metadata"]["name"] == "parent-release-parentdep"
        assert child_docs[0]["metadata"]["name"] == "child-release-childdep"
        assert child_docs[0]["metadata"]["namespace"] == "childns"


class TestOverrideNamespace:
    """--override-namespace re-targets the whole release: the rendered objects'
    metadata.namespace (and every namespace-derived property) move together, not
    just the kubectl flag — the namespace is a property of the release."""

    def _render(self, workspace, monkeypatch, **kw):
        _write_tillerfile(
            workspace,
            "myapp",
            """\
            dep = deployment(name = "web", image = "nginx:latest", port = 80)
            svc = service(name = "web", port = 80, target_port = 80)
            apply([applyset(name = "myapp", namespace = "apps", resources = [dep, svc])])
        """,
        )
        monkeypatch.chdir(workspace)
        return list(yaml.safe_load_all(render_pipeline("myapp", secret_mode="redacted", **kw)))

    def test_override_restamps_all_objects(self, workspace, monkeypatch):
        docs = [d for d in self._render(workspace, monkeypatch, override_namespace="staging-xyz") if d]
        assert docs and all(d["metadata"]["namespace"] == "staging-xyz" for d in docs)

    def test_default_namespace_without_override(self, workspace, monkeypatch):
        docs = [d for d in self._render(workspace, monkeypatch) if d]
        assert all(d["metadata"]["namespace"] == "apps" for d in docs)

    def test_override_applies_across_all_targets(self, workspace, monkeypatch):
        _write_tillerfile(
            workspace,
            "multi",
            """\
            a = deployment(name = "a", image = "nginx:latest", port = 80)
            b = deployment(name = "b", image = "nginx:latest", port = 80)
            apply([
                applyset(name = "rel-a", namespace = "apps", resources = [a]),
                applyset(name = "rel-b", namespace = "apps", resources = [b]),
            ])
        """,
        )
        monkeypatch.chdir(workspace)
        rendered = render_all_targets("multi", secret_mode="redacted", override_namespace="ephemeral")
        for yaml_out, config in rendered:
            assert config.namespace == "ephemeral"
            for d in (d for d in yaml.safe_load_all(yaml_out) if d):
                assert d["metadata"]["namespace"] == "ephemeral"
