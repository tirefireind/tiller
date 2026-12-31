"""Tiller CLI entrypoint for Bazel py_binary.

Exists as a separate file so that the entrypoint's directory (scripts/)
does not contain types.py, avoiding a collision with the stdlib types module.
"""

from tiller.cli import main

if __name__ == "__main__":
    main()
