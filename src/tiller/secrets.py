"""Secret resolution.

Secrets resolve at Tillerfile evaluation time. Two modes:

- ``live``: onepassword()/env_secret()/literal_secret() return real values.
  Used by ``tiller apply`` and ``tiller diff``.
- ``redacted``: they all return the literal string ``"redacted"``. Used by
  ``tiller render`` and ``tiller render --check`` so rendered YAML is safe
  to print, commit, and diff without leaking secret material.

Because resolution happens during evaluation, Tillerfile code can compute
on secret values arbitrarily: concatenate, base64-encode, json-encode, etc.
No side-channel, no marker grammar, no two-phase apply.
"""

from __future__ import annotations

import os
import subprocess
from typing import Callable, Literal

SecretMode = Literal["live", "redacted"]

REDACTED = "redacted"


class _OnePassword:
    """Resolver around `op read` with a cached preflight check."""

    _preflight_passed: bool = False

    def _preflight(self) -> None:
        if self._preflight_passed:
            return
        try:
            # --format=json works for service-account tokens, desktop sessions,
            # AND 1Password Connect (OP_CONNECT_HOST/TOKEN). Connect REQUIRES json
            # output, so a bare `op whoami` errors when running against Connect
            # (e.g. a CD job resolving secrets via Connect).
            subprocess.run(
                ["op", "whoami", "--format=json"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
        except FileNotFoundError:
            raise ValueError(
                "1Password CLI (op) not found on PATH. "
                "Install it from https://developer.1password.com/docs/cli/ or use a different secret backend."
            )
        except subprocess.TimeoutExpired:
            raise ValueError("1Password CLI timed out. Is the 1Password desktop app running and unlocked?")
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.strip() if e.stderr else "(no output)"
            raise ValueError(
                f"1Password CLI is not ready — is the desktop app running and unlocked?\n  op whoami failed: {stderr}"
            )
        self._preflight_passed = True

    def __call__(self, key: str) -> str:
        self._preflight()
        try:
            result = subprocess.run(
                ["op", "read", key],
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip()
        except subprocess.CalledProcessError as e:
            raise ValueError(f"Failed to read 1Password secret {key}: {e.stderr}") from e


_op = _OnePassword()


def _onepassword_live(key: str) -> str:
    return _op(key)


def _env_live(var: str) -> str:
    val = os.environ.get(var)
    if val is None:
        raise ValueError(f"Environment variable not set: {var}")
    return val


def _literal_live(value: str) -> str:
    return value


def _redacted(_key: str) -> str:
    return REDACTED


def secret_functions(mode: SecretMode) -> dict[str, Callable[[str], str]]:
    """Return the set of secret-source constructors bound to a resolution mode.

    The returned callables all take a single string argument (vault URI, env
    var name, or literal) and return a string. In ``redacted`` mode every
    callable ignores its input and returns ``"redacted"``.
    """
    if mode == "redacted":
        return {
            "onepassword": _redacted,
            "env_secret": _redacted,
            "literal_secret": _redacted,
        }
    return {
        "onepassword": _onepassword_live,
        "env_secret": _env_live,
        "literal_secret": _literal_live,
    }
