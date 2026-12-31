"""tiller apply refuses ephemeral releases (they must come up via tiller stage)."""

import textwrap

from click.testing import CliRunner

from tiller.cli import main


def _workspace(tmp_path, lifecycle_line):
    (tmp_path / "WORKSPACE").touch()
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "Tillerfile").write_text(
        textwrap.dedent(
            f"""\
            deployment(name = "web", image = "nginx:latest", port = 80)
            apply([applyset(
                name = "app",
                namespace = "apps",
                resources = everything(),
                {lifecycle_line}
            )])
            """
        )
    )
    return pkg / "Tillerfile"


def test_apply_refuses_ephemeral(tmp_path):
    tf = _workspace(tmp_path, 'lifecycle = "ephemeral",\n                ttl = "1h",')
    result = CliRunner().invoke(main, ["apply", str(tf), "--workspace-root", str(tmp_path), "--dry-run"])
    assert result.exit_code == 1
    assert "ephemeral" in result.output
    assert "tiller stage" in result.output
