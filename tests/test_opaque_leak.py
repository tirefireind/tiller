"""Tests for the opaque-string-marker guard in `tiller apply`.

Starlark's `str(opaque_value)` returns the literal string
`"<opaque python object>"`. A Tillerfile that calls `str(IMAGE_INPUT)`
in a raw manifest silently embeds that marker; the cluster then pulls
nothing and ImagePullBackOffs. The guard rejects rendered manifests
that carry the marker so the diagnosis surfaces before deploy.
"""

from __future__ import annotations

import textwrap

import click
import pytest

from tiller.cli import _check_opaque_leakage

_MARKER = "<opaque python object>"


def _yaml(*docs: str) -> str:
    return "\n---\n".join(textwrap.dedent(d).strip() for d in docs) + "\n"


def test_clean_render_passes():
    y = _yaml(
        """
        apiVersion: v1
        kind: Pod
        metadata: {name: ok}
        spec:
          containers:
            - name: app
              image: registry.example/repo:v1
        """
    )
    _check_opaque_leakage(y)  # no exception


def test_marker_in_image_rejected():
    y = _yaml(
        f"""
        apiVersion: v1
        kind: Pod
        metadata: {{name: broken}}
        spec:
          containers:
            - name: app
              image: "{_MARKER}"
        """
    )
    with pytest.raises(click.ClickException) as ei:
        _check_opaque_leakage(y)
    assert _MARKER in ei.value.message
    assert "str(IMAGE_INPUT)" in ei.value.message


def test_marker_anywhere_rejected():
    """Match is substring-based — applies regardless of where the marker
    appears, so e.g. an annotation value or env var also fails fast.
    """
    y = _yaml(
        f"""
        apiVersion: v1
        kind: ConfigMap
        metadata: {{name: cfg}}
        data:
          some_key: "prefix {_MARKER} suffix"
        """
    )
    with pytest.raises(click.ClickException):
        _check_opaque_leakage(y)
