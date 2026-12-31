"""tiller apply preflights every release with a server-side dry run before mutating.

kubectl applies a multi-document stream in order and stops at the first rejection,
so an admission-webhook denial on a late object (an Ingress, say) leaves every
object ahead of it already live. The preflight is what turns that half-apply into
a clean refusal.
"""

import subprocess
import textwrap

from click.testing import CliRunner

from tiller.cli import main

DENIED = (
    'admission webhook "validate.nginx.ingress.kubernetes.io" denied the request: '
    'host "example.com" and path "/" is already defined in ingress web/site'
)


def _workspace(tmp_path):
    (tmp_path / "WORKSPACE").touch()
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "Tillerfile").write_text(
        textwrap.dedent(
            """\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(
                name = "app",
                namespace = "apps",
                resources = everything(),
            )])
            """
        )
    )
    return pkg / "Tillerfile"


class _FakeKubectl:
    """Records every kubectl invocation and replays a scripted return code."""

    def __init__(self, *, preflight_rc=0, apply_rc=0, stderr=""):
        self.preflight_rc = preflight_rc
        self.apply_rc = apply_rc
        self.stderr = stderr
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if "--dry-run=server" in cmd:
            return subprocess.CompletedProcess(cmd, self.preflight_rc, "", self.stderr)
        return subprocess.CompletedProcess(cmd, self.apply_rc, "", "")

    @property
    def dry_runs(self):
        return [c for c in self.calls if "--dry-run=server" in c]

    @property
    def mutations(self):
        return [c for c in self.calls if "--dry-run=server" not in c]


def _run(tmp_path, monkeypatch, fake, extra_args=()):
    tf = _workspace(tmp_path)
    monkeypatch.setattr(subprocess, "run", fake)
    return CliRunner().invoke(main, ["apply", str(tf), "--workspace-root", str(tmp_path), *extra_args])


def test_preflight_rejection_applies_nothing(tmp_path, monkeypatch):
    fake = _FakeKubectl(preflight_rc=1, stderr=f"Error from server (BadRequest): {DENIED}")
    result = _run(tmp_path, monkeypatch, fake)

    assert result.exit_code == 1
    # The whole point: the real apply never ran, so nothing half-landed.
    assert fake.mutations == []
    assert fake.dry_runs, "expected a preflight"
    assert "preflight failed" in result.output
    # The operator needs the API server's own words, not a summary of them.
    assert "denied the request" in result.output
    assert "--no-preflight" in result.output


def test_preflight_pass_then_applies(tmp_path, monkeypatch):
    fake = _FakeKubectl()
    result = _run(tmp_path, monkeypatch, fake)

    assert result.exit_code == 0
    assert len(fake.dry_runs) == 1
    assert len(fake.mutations) == 1
    # Preflight must mirror the real command, or it validates something else.
    assert fake.dry_runs[0][:-1] == fake.mutations[0]


def test_no_preflight_skips_the_dry_run(tmp_path, monkeypatch):
    fake = _FakeKubectl()
    result = _run(tmp_path, monkeypatch, fake, ["--no-preflight"])

    assert result.exit_code == 0
    assert fake.dry_runs == []
    assert len(fake.mutations) == 1


def test_dry_run_is_server_side_and_mutates_nothing(tmp_path, monkeypatch):
    fake = _FakeKubectl()
    result = _run(tmp_path, monkeypatch, fake, ["--dry-run"])

    assert result.exit_code == 0
    # --dry-run=client would skip admission webhooks and green-light a doomed apply.
    assert len(fake.dry_runs) == 1
    assert "--dry-run=client" not in fake.dry_runs[0]
    assert fake.mutations == []


def test_dry_run_reports_rejection(tmp_path, monkeypatch):
    fake = _FakeKubectl(preflight_rc=1, stderr=f"Error from server (BadRequest): {DENIED}")
    result = _run(tmp_path, monkeypatch, fake, ["--dry-run"])

    assert result.exit_code == 1
    assert fake.mutations == []
