"""Tests for the mode-aware secret model and prelude helpers."""

import base64
import json
import textwrap

import pytest

from tiller.secrets import REDACTED, secret_functions
from tiller.starlark_loader import evaluate_tillerfile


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


class TestSecretFunctions:
    def test_redacted_mode_always_returns_redacted(self):
        fns = secret_functions("redacted")
        assert fns["onepassword"]("op://vault/item/field") == REDACTED
        assert fns["env_secret"]("WHATEVER") == REDACTED
        assert fns["literal_secret"]("plaintext") == REDACTED

    def test_live_literal(self):
        fns = secret_functions("live")
        assert fns["literal_secret"]("plaintext") == "plaintext"

    def test_live_env_reads_os_environ(self, monkeypatch):
        monkeypatch.setenv("TILLER_TEST_SECRET", "hunter2")
        fns = secret_functions("live")
        assert fns["env_secret"]("TILLER_TEST_SECRET") == "hunter2"

    def test_live_env_missing_raises(self, monkeypatch):
        monkeypatch.delenv("TILLER_TEST_MISSING", raising=False)
        fns = secret_functions("live")
        with pytest.raises(ValueError, match="Environment variable not set"):
            fns["env_secret"]("TILLER_TEST_MISSING")


class TestTillerfileRedactedMode:
    def test_onepassword_resolves_to_redacted(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            sec = secret(
                name = "creds",
                data = {"token": onepassword("op://vault/item/token")},
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [sec])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="redacted")
        [secret_resource] = [r for r in graph.resources if r.kind == "Secret"]
        assert secret_resource.manifest["stringData"]["token"] == REDACTED

    def test_computed_secret_from_parts(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            user = onepassword("op://vault/regcred/username")
            pw = onepassword("op://vault/regcred/password")
            auth = base64.encode(user + ":" + pw)
            payload = json.encode({
                "auths": {
                    "registry.example.com": {"auth": auth},
                },
            })
            sec = secret(
                name = "regcred",
                type = "kubernetes.io/dockerconfigjson",
                data = {".dockerconfigjson": payload},
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [sec])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="redacted")
        [secret_resource] = [r for r in graph.resources if r.kind == "Secret"]
        payload = secret_resource.manifest["stringData"][".dockerconfigjson"]
        # In redacted mode user=pw="redacted", so auth=base64("redacted:redacted")
        # and the payload is deterministic — just make sure it's a valid JSON
        # wrapping of that base64.
        expected_auth = base64.b64encode(b"redacted:redacted").decode("ascii")
        assert json.loads(payload) == {"auths": {"registry.example.com": {"auth": expected_auth}}}


class TestTillerfileLiveMode:
    def test_literal_secret_returns_value(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            sec = secret(name = "creds", data = {"k": literal_secret("real-value")})
            apply([applyset(name = "myapp", namespace = "apps", resources = [sec])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="live")
        [secret_resource] = [r for r in graph.resources if r.kind == "Secret"]
        assert secret_resource.manifest["stringData"]["k"] == "real-value"

    def test_env_secret_resolves(self, workspace, monkeypatch):
        monkeypatch.setenv("TILLER_FOO", "bar")
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            sec = secret(name = "creds", data = {"k": env_secret("TILLER_FOO")})
            apply([applyset(name = "myapp", namespace = "apps", resources = [sec])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="live")
        [secret_resource] = [r for r in graph.resources if r.kind == "Secret"]
        assert secret_resource.manifest["stringData"]["k"] == "bar"


class TestHelperStructs:
    """base64 / hashes / json structs exposed via the prelude."""

    def test_base64_roundtrip(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            encoded = base64.encode("hello world")
            decoded = base64.decode(encoded)
            cm = configmap(name = "data", data = {"encoded": encoded, "decoded": decoded})
            apply([applyset(name = "myapp", namespace = "apps", resources = [cm])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="redacted")
        [cm] = [r for r in graph.resources if r.kind == "ConfigMap"]
        assert cm.manifest["data"]["encoded"] == "aGVsbG8gd29ybGQ="
        assert cm.manifest["data"]["decoded"] == "hello world"

    def test_hashes(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            cm = configmap(
                name = "digests",
                data = {
                    "sha1": hashes.sha1("hello"),
                    "md5": hashes.md5("hello"),
                    "sha256": hashes.sha256("hello"),
                },
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [cm])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="redacted")
        [cm] = [r for r in graph.resources if r.kind == "ConfigMap"]
        assert cm.manifest["data"]["sha1"] == "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"
        assert cm.manifest["data"]["md5"] == "5d41402abc4b2a76b9719d911017c592"
        assert cm.manifest["data"]["sha256"] == ("2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824")

    def test_json_encode_and_decode(self, workspace):
        tf = _write_tillerfile(
            workspace,
            "myapp",
            """\
            encoded = json.encode({"a": 1, "b": [2, 3]})
            decoded = json.decode('{"x": 10}')
            cm = configmap(
                name = "data",
                data = {
                    "encoded": encoded,
                    "decoded_x": str(decoded["x"]),
                },
            )
            apply([applyset(name = "myapp", namespace = "apps", resources = [cm])])
            """,
        )
        graph, _ = evaluate_tillerfile(tf, workspace_root=workspace, secret_mode="redacted")
        [cm] = [r for r in graph.resources if r.kind == "ConfigMap"]
        assert cm.manifest["data"]["encoded"] == '{"a":1,"b":[2,3]}'
        assert cm.manifest["data"]["decoded_x"] == "10"
