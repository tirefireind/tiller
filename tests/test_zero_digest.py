"""Tests for the zero-digest placeholder guard in `tiller apply`.

Tillerfiles declare images with an all-zero sha256 default that the
deploy pipeline overrides via --pin. When the override doesn't happen
the placeholder leaks into the cluster, the kubelet spends days in
ImagePullBackOff against a digest that doesn't exist, and CronJobs
with `concurrencyPolicy: Forbid` silently stop firing. This guard
refuses to apply those manifests.
"""

from __future__ import annotations

import textwrap

import click
import pytest

from tiller.cli import _check_zero_digest_images, _walk_containers

_ZERO = "sha256:0000000000000000000000000000000000000000000000000000000000000000"
_REAL = "sha256:3475f55c1509ecf23c673000d58db6fbff2882e8e0dec454e061903f6c1f4fe1"


def _yaml(*docs: str) -> str:
    return "\n---\n".join(textwrap.dedent(d).strip() for d in docs) + "\n"


def test_real_digest_passes():
    y = _yaml(
        f"""
        apiVersion: v1
        kind: Pod
        metadata: {{name: ok}}
        spec:
          containers:
            - name: app
              image: registry.example/repo@{_REAL}
        """
    )
    _check_zero_digest_images(y)  # no exception


def test_tag_only_passes():
    """We don't require digest pinning — `:latest` and friends are fine."""
    y = _yaml(
        """
        apiVersion: v1
        kind: Pod
        metadata: {name: ok}
        spec:
          containers:
            - name: app
              image: registry.example/repo:latest
        """
    )
    _check_zero_digest_images(y)


def test_zero_digest_pod_rejected():
    y = _yaml(
        f"""
        apiVersion: v1
        kind: Pod
        metadata: {{name: bad}}
        spec:
          containers:
            - name: app
              image: registry.example/repo@{_ZERO}
        """
    )
    with pytest.raises(click.ClickException) as exc:
        _check_zero_digest_images(y)
    assert "Pod/bad" in exc.value.message
    assert "all-zero sha256 placeholder" in exc.value.message


def test_zero_digest_in_cronjob_jobtemplate_rejected():
    """Cronjob containers nest under jobTemplate.spec.template.spec — the
    walker finds them anyway because it doesn't care about kind shape."""
    y = _yaml(
        f"""
        apiVersion: batch/v1
        kind: CronJob
        metadata: {{name: framer-framer}}
        spec:
          schedule: "*/5 * * * *"
          jobTemplate:
            spec:
              template:
                spec:
                  containers:
                    - name: framer
                      image: registry.example/framer@{_ZERO}
        """
    )
    with pytest.raises(click.ClickException) as exc:
        _check_zero_digest_images(y)
    assert "CronJob/framer-framer" in exc.value.message
    assert "framer" in exc.value.message


def test_zero_digest_in_init_container_rejected():
    y = _yaml(
        f"""
        apiVersion: apps/v1
        kind: Deployment
        metadata: {{name: app}}
        spec:
          template:
            spec:
              initContainers:
                - name: setup
                  image: registry.example/init@{_ZERO}
              containers:
                - name: app
                  image: registry.example/app@{_REAL}
        """
    )
    with pytest.raises(click.ClickException) as exc:
        _check_zero_digest_images(y)
    assert "Deployment/app" in exc.value.message
    assert "'setup'" in exc.value.message


def test_multiple_offenders_all_listed():
    y = _yaml(
        f"""
        apiVersion: v1
        kind: Pod
        metadata: {{name: a}}
        spec:
          containers:
            - name: c1
              image: r/x@{_ZERO}
        """,
        f"""
        apiVersion: v1
        kind: Pod
        metadata: {{name: b}}
        spec:
          containers:
            - name: c2
              image: r/y@{_ZERO}
        """,
    )
    with pytest.raises(click.ClickException) as exc:
        _check_zero_digest_images(y)
    assert "Pod/a" in exc.value.message
    assert "Pod/b" in exc.value.message


def test_walker_finds_nested_containers():
    """Sanity: the recursive walker reaches every container shape."""
    doc = {
        "kind": "CronJob",
        "spec": {
            "jobTemplate": {
                "spec": {
                    "template": {
                        "spec": {
                            "initContainers": [{"name": "i", "image": "x"}],
                            "containers": [{"name": "c", "image": "y"}],
                        }
                    }
                }
            }
        },
    }
    found = {c["name"] for c in _walk_containers(doc)}
    assert found == {"i", "c"}


def test_empty_document_is_ok():
    """`yaml.safe_load_all` yields a None for `---\n---`; the guard skips it."""
    _check_zero_digest_images("---\n---\n")
