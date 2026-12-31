"""Starlark-based Tillerfile evaluation engine.

Replaces the exec()-based Python sandbox in loader.py with a real Starlark
runtime via starlark-pyo3.

Key design decisions:
- All tiller builtins (builders, types, helpers, transforms) are injected
  as Python callables via Module.add_callable().
- ManagedResource objects pass through Starlark as OpaquePythonObject, which
  auto-unwraps when received by Python callables.  This preserves full Python
  type fidelity (isinstance, .ref, .local_name, etc.) without needing a
  two-layer record wrapper.
- The sole exception is `input()`, which must be a Starlark function
  (defined in prelude.star) because its `type=ImageRef` parameter passes
  a callable value that Starlark cannot serialize across the Python boundary.
- FileLoader handles load() for both .py and Starlark files.
"""

from __future__ import annotations

import base64 as _base64
import dataclasses
import hashlib as _hashlib
import json as _json
from pathlib import Path
from typing import Any, Callable

import starlark

from tiller import BUILDER_NAMES, builders, transforms
from tiller.applyset import prepare_applyset
from tiller.loader import (
    _MISSING,
    SAFE_BUILTINS,
    ApplyTarget,
    InputDecl,
    _check_implicit_string_concat,
    _find_workspace_root,
    _parse_image_string,
    _tiller_builders_unwrapped,
    _tiller_types,
    _TillerfileContext,
)
from tiller.model import ManagedResource, ResourceGraph
from tiller.secrets import SecretMode, secret_functions
from tiller.transforms import CORE_PIPELINE
from tiller.types import (
    VALID_LIFECYCLES,
    FileRef,
    ImageRef,
    K8sFieldRef,
    K8sSecretKeyRef,
    ReleaseConfig,
)


def _opaque(obj: Any) -> starlark.OpaquePythonObject:
    """Wrap a Python object for passing through Starlark."""
    return starlark.OpaquePythonObject(obj)


_STARLARK_PRIMITIVES = (str, int, float, bool, type(None), dict, list, tuple)


def _maybe_opaque(obj: Any) -> Any:
    """Wrap non-primitive Python objects for Starlark; pass primitives through."""
    if isinstance(obj, _STARLARK_PRIMITIVES):
        return obj
    return _opaque(obj)


def _make_globals() -> starlark.Globals:
    """Create Starlark Globals with struct/record/print/typing extensions."""
    return starlark.Globals.extended_by(
        [
            starlark.LibraryExtension.StructType,
            starlark.LibraryExtension.Print,
            starlark.LibraryExtension.Typing,
        ]
    )


def _make_dialect() -> starlark.Dialect:
    """Create extended Starlark dialect."""
    d = starlark.Dialect.extended()
    d.enable_top_level_stmt = True
    d.enable_keyword_only_arguments = True
    d.enable_f_strings = True
    return d


# ---------------------------------------------------------------------------
# Type constructor callables
# ---------------------------------------------------------------------------


def _make_type_callables(context: _TillerfileContext) -> dict[str, Callable]:
    """Python callables for type constructors, returning OpaquePythonObject."""
    callables: dict[str, Callable] = {}

    def image_ref(repository: str, tag: str = "latest", digest: str | None = None):
        return _opaque(ImageRef(repository=repository, tag=tag, digest=digest))

    callables["ImageRef"] = image_ref

    def k8s_secret_key_ref(secret_name: str, key: str, optional: bool = False):
        return _opaque(
            K8sSecretKeyRef(
                secret_name=secret_name,
                key=key,
                optional=optional,
            )
        )

    callables["K8sSecretKeyRef"] = k8s_secret_key_ref

    def k8s_field_ref(field_path: str, api_version: str | None = None):
        return _opaque(K8sFieldRef(field_path=field_path, api_version=api_version))

    callables["K8sFieldRef"] = k8s_field_ref

    def file_ref(path: str):
        base_dir = context.file_path.parent
        resolved = (base_dir / path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"FileRef({path!r}): file not found at {resolved}")
        return _opaque(FileRef(path=str(resolved)))

    callables["FileRef"] = file_ref

    def managed_resource(
        manifest: dict,
        local_name: str,
        kind: str,
        api_version: str,
        refs: dict | None = None,
        markers: list | None = None,
        tiller_meta: dict | None = None,
    ):
        mr = ManagedResource(
            manifest=manifest,
            local_name=local_name,
            kind=kind,
            api_version=api_version,
            refs=refs or {},
            markers=set(markers) if markers else set(),
            tiller_meta=tiller_meta or {},
        )
        return _opaque(mr)

    callables["ManagedResource"] = managed_resource

    return callables


# ---------------------------------------------------------------------------
# Builder callables
# ---------------------------------------------------------------------------


def _make_builder_callables(
    context: _TillerfileContext,
    *,
    auto_register: bool = True,
) -> dict[str, Callable]:
    """Python callables for all builders.

    When auto_register=True (root Tillerfile), builders register the created
    ManagedResource into the context graph.  When False (loaded files),
    builders return the ManagedResource without side effects.
    """
    callables: dict[str, Callable] = {}

    for name in BUILDER_NAMES:
        builder_fn = getattr(builders, name)
        if auto_register:

            def _wrapped(*args, _fn=builder_fn, **kwargs):
                mr = _fn(*args, **kwargs)
                mr.tiller_meta["component"] = mr.local_name
                context.graph.add(mr)
                return _opaque(mr)

            callables[name] = _wrapped
        else:

            def _unwrapped(*args, _fn=builder_fn, **kwargs):
                return _opaque(_fn(*args, **kwargs))

            callables[name] = _unwrapped

    return callables


# ---------------------------------------------------------------------------
# Helper callables (mount helpers, http_probe)
# ---------------------------------------------------------------------------


def _make_helper_callables() -> dict[str, Callable]:
    """Python callables for helpers (no side effects, no registration)."""
    callables: dict[str, Callable] = {}

    # http_probe returns a plain dict — no wrapping needed
    callables["http_probe"] = builders.http_probe

    # Mount helpers: return tuples which auto-convert to Starlark lists
    callables["pvc_mount"] = builders.pvc_mount
    callables["configmap_mount"] = builders.configmap_mount
    callables["secret_mount"] = builders.secret_mount
    callables["merge_mounts"] = builders.merge_mounts

    return callables


# ---------------------------------------------------------------------------
# Secret-source callables (mode-aware, resolve to strings)
# ---------------------------------------------------------------------------


def _make_secret_callables(mode: SecretMode) -> dict[str, Callable]:
    """Mode-aware secret constructors that resolve to strings at eval time."""
    return dict(secret_functions(mode))


# ---------------------------------------------------------------------------
# Prelude helpers (base64 / hashes / json structs)
# ---------------------------------------------------------------------------


def _make_prelude_helper_callables() -> dict[str, Callable]:
    """Python callables backing the base64 / hashes / json prelude structs."""

    def b64encode(s: str) -> str:
        return _base64.b64encode(s.encode("utf-8")).decode("ascii")

    def b64decode(s: str) -> str:
        return _base64.b64decode(s.encode("ascii")).decode("utf-8")

    def sha1(s: str) -> str:
        return _hashlib.sha1(s.encode("utf-8")).hexdigest()

    def md5(s: str) -> str:
        return _hashlib.md5(s.encode("utf-8")).hexdigest()

    def sha256(s: str) -> str:
        return _hashlib.sha256(s.encode("utf-8")).hexdigest()

    def json_encode(obj: Any) -> str:
        return _json.dumps(obj, separators=(",", ":"), sort_keys=False)

    def json_decode(s: str) -> Any:
        return _json.loads(s)

    return {
        "_py_b64encode": b64encode,
        "_py_b64decode": b64decode,
        "_py_sha1": sha1,
        "_py_md5": md5,
        "_py_sha256": sha256,
        "_py_json_encode": json_encode,
        "_py_json_decode": json_decode,
    }


# ---------------------------------------------------------------------------
# Transform callables
# ---------------------------------------------------------------------------


def _make_transform_callables() -> dict[str, Callable]:
    """Python callables for transforms, wrapped as OpaquePythonObject."""
    callables: dict[str, Callable] = {}

    transform_names = (
        "discover_implicit_refs",
        "prefix_names",
        "set_namespace",
        "set_tiller_labels",
        "set_recommended_labels",
        "lint_standard_labels",
        "create_namespace",
        "enable_reloader",
        "share_process_namespace",
    )
    for name in transform_names:
        callables[name] = _opaque(getattr(transforms, name))

    # Factories take configuration and return a transform — wrap each so the
    # returned transform is also opaque.
    for name in ("inject_pull_secrets", "ensure_namespace_pull_secret", "enable_prometheus_scrape"):

        def _factory(*args, _fn=getattr(transforms, name), **kwargs):
            return _opaque(_fn(*args, **kwargs))

        callables[name] = _factory

    callables["prepare_applyset"] = _opaque(prepare_applyset)

    return callables


# ---------------------------------------------------------------------------
# input() support callables (called from prelude.star)
# ---------------------------------------------------------------------------


def _make_input_callables(context: _TillerfileContext) -> dict[str, Callable]:
    """Python callables that support the Starlark input() function."""
    callables: dict[str, Callable] = {}

    def _py_input_raw(name: str):
        """Return raw string value for input, or None if not set."""
        raw = context.input_values.get(name)
        if raw is not None:
            context.input_declarations.append(
                InputDecl(
                    name=name,
                    type=str,
                    default=_MISSING,
                    resolved_value=raw,
                )
            )
        return raw

    callables["_py_input_raw"] = _py_input_raw

    def _py_resolve_image(name="", raw=None, default=None):
        """Resolve an ImageRef input to a concrete, PINNED string.

        This is the crux of treating ImageRefs like secrets: instead of
        handing the Tillerfile an opaque ImageRef (whose Starlark
        ``str()`` is the useless ``"<opaque python object>"`` and which
        can only be dropped into an ``image:`` field for a post-render
        pin walk), we apply ``--pin`` here, at eval time, and return the
        plain ``repo@sha256:…`` string. The Tillerfile can then str(),
        concatenate, or embed it anywhere — e.g. a pod template inside a
        ConfigMap — exactly like a resolved secret.

        ``raw`` is the ``--set`` override (or None to use the default);
        ``default`` is the declared ``default=ImageRef(...)`` (unwrapped
        from its opaque at the pyo3 boundary). The post-render
        ``pin_images`` walk still runs and is idempotent against the
        already-pinned string, so bare ImageRef objects placed directly
        in manifests keep working unchanged.
        """
        default_img = default if isinstance(default, ImageRef) else None
        if raw is not None:
            img = _parse_image_string(raw, default=default_img)
        else:
            img = default_img
        if img is None:
            return raw
        pin_digest = context.pins.get(img.repository)
        if pin_digest:
            img = ImageRef(repository=img.repository, digest=pin_digest)
        context.input_declarations.append(
            InputDecl(
                name=name,
                type=ImageRef,
                default=default,
                resolved_value=img,
            )
        )
        return str(img)

    callables["_py_resolve_image"] = _py_resolve_image

    def _py_coerce_bool(raw: str) -> bool:
        return raw.lower() in ("true", "1", "yes")

    callables["_py_coerce_bool"] = _py_coerce_bool

    def _py_record_input(name: str, default):
        """Record an input declaration when using default value."""
        context.input_declarations.append(
            InputDecl(
                name=name,
                type=type(default),
                default=default,
                resolved_value=default,
            )
        )

    callables["_py_record_input"] = _py_record_input

    return callables


# ---------------------------------------------------------------------------
# apply(), everything(), register()
# ---------------------------------------------------------------------------


def _make_applyset_callables(
    context: _TillerfileContext,
    *,
    auto_register: bool = True,
) -> dict[str, Callable]:
    """Python callables for applyset(), apply(), everything(), register().

    A Tillerfile's deploy is a *bundle of applysets*:

      - ``applyset(name=..., resources=[...], pipeline=...)`` is a pure
        constructor — it builds and returns one applyset value. No side effects,
        so it behaves identically in the root file and in load()ed files. The
        returned value can be assigned to a name, exported via load(), and
        composed into another Tillerfile's bundle.

      - ``apply([applyset, ...])`` declares this Tillerfile's bundle: the list
        of applysets to deploy. It only takes effect in the *root* Tillerfile
        (the render/deploy target). In a load()ed file ``apply([...])`` is
        inert — you import a child's exported applyset value(s) with load() and
        list them in your *own* ``apply([...])``; you never inherit the child's
        bundle implicitly.
    """
    callables: dict[str, Callable] = {}

    def applyset_fn(
        *,
        name: str,
        resources: list,
        namespace: str,
        pipeline: list | None = None,
        _core_pipeline: list | None = None,
        lifecycle: str = "permanent",
        ttl: str | None = None,
        **kwargs,
    ):
        if lifecycle not in VALID_LIFECYCLES:
            raise ValueError(f"applyset({name!r}): lifecycle must be one of {VALID_LIFECYCLES}, got {lifecycle!r}")
        if ttl is not None and lifecycle != "ephemeral":
            raise ValueError(f"applyset({name!r}): ttl is only meaningful for lifecycle='ephemeral' releases")
        config = ReleaseConfig(name=name, namespace=namespace, lifecycle=lifecycle, ttl=ttl, **kwargs)
        return _opaque(
            ApplyTarget(
                config=config,
                resources=list(resources),
                pipeline=pipeline,
                core_pipeline=_core_pipeline,
            )
        )

    callables["applyset"] = applyset_fn

    def apply_fn(applysets: list) -> None:
        # Only the root Tillerfile's bundle is the deploy; a load()ed file's
        # apply([...]) is inert (the importer composes its own bundle).
        if not auto_register:
            return
        if not isinstance(applysets, (list, tuple)):
            raise TypeError(
                "apply() expects a list of applyset() values, e.g. "
                f"apply([applyset(...)]); got {type(applysets).__name__}. "
                "Did you mean applyset(name=...)?"
            )
        for item in applysets:
            if not isinstance(item, ApplyTarget):
                raise TypeError(
                    f"apply() expects applyset() values (or applysets imported via load()); got {type(item).__name__}."
                )
            context.apply_targets.append(item)
        # Each applyset name maps 1:1 to its own k8s ApplySet. Two applysets
        # sharing a name in one bundle would deploy under the SAME
        # secret/<name>-applyset ref, so the second apply --prune would silently
        # delete the first's live resources — the exact ownership conflict this
        # bundle model exists to prevent. Refuse the bundle instead.
        seen: dict[str, int] = {}
        for t in context.apply_targets:
            seen[t.config.name] = seen.get(t.config.name, 0) + 1
        dupes = sorted(n for n, c in seen.items() if c > 1)
        if dupes:
            raise ValueError(
                "duplicate applyset name(s) in deploy bundle: "
                f"{', '.join(dupes)}. Each applyset must have a unique name — it "
                "maps to its own ApplySet, and a collision makes one prune the other."
            )

    callables["apply"] = apply_fn

    def everything_fn() -> list:
        return [_opaque(r) for r in context.graph.resources]

    callables["everything"] = everything_fn

    def register_fn(*args):
        for arg in args:
            if isinstance(arg, (list, tuple)):
                for r in arg:
                    if not isinstance(r, ManagedResource):
                        raise TypeError(f"register() expects ManagedResource, got {type(r).__name__}")
                    r.tiller_meta.setdefault("component", r.local_name)
                    context.graph.add(r)
            elif isinstance(arg, ManagedResource):
                arg.tiller_meta.setdefault("component", arg.local_name)
                context.graph.add(arg)
            else:
                raise TypeError(f"register() expects ManagedResource or list, got {type(arg).__name__}")

    callables["register"] = register_fn

    return callables


# ---------------------------------------------------------------------------
# FileLoader
# ---------------------------------------------------------------------------


def _make_file_loader(
    context: _TillerfileContext,
    globals_: starlark.Globals,
    dialect: starlark.Dialect,
    loaded_cache: dict[str, starlark.FrozenModule],
) -> starlark.FileLoader:
    """Create a FileLoader for load() statements.

    Resolves Bazel-style labels to files:
    - //package:name -> workspace_root/package/name.py or name/Tillerfile
    - //tiller -> no-op (symbols pre-injected)
    - :name -> relative to the directory of the file containing the load()
    - .py files: exec with Python sandbox, wrap exports as OpaquePythonObject
    - Tillerfile/.star: evaluate with Starlark
    """

    def load_func(label: str) -> starlark.FrozenModule:
        # load("//tiller", ...) is a no-op — symbols are pre-injected
        if label == "//tiller":
            # Return a module with all tiller symbols
            mod = starlark.Module()
            _install_module_symbols(mod, context)
            # Load prelude so input()/base64/hashes/json are available
            _load_prelude(_make_globals(), _make_dialect(), mod)
            return mod.freeze()

        path = _resolve_label_to_path(label, context)
        resolved = str(path.resolve())

        if resolved in loaded_cache:
            return loaded_cache[resolved]

        if path.suffix == ".py":
            frozen = _load_python_file(path, context, loaded_cache)
        else:
            frozen = _load_starlark_file(path, context, globals_, dialect, loaded_cache)

        loaded_cache[resolved] = frozen
        return frozen

    return starlark.FileLoader(load_func)


def _resolve_label_to_path(label: str, context: _TillerfileContext) -> Path:
    """Resolve a Bazel-style label to a file path."""
    if label.startswith("//"):
        rest = label[2:]
        if ":" in rest:
            package, name = rest.split(":", 1)
        else:
            package = rest
            name = None

        if name:
            candidate = context.workspace_root / package / f"{name}.py"
            if not candidate.exists():
                candidate = context.workspace_root / package / name / "Tillerfile"
            if not candidate.exists():
                raise FileNotFoundError(f"load({label!r}): cannot find {candidate}")
        else:
            candidate = context.workspace_root / package / "Tillerfile"
            if not candidate.exists():
                raise FileNotFoundError(f"load({label!r}): cannot find {candidate}")
        return candidate

    if label.startswith(":"):
        name = label[1:]
        current_dir = context.file_path.parent
        candidate = current_dir / f"{name}.py"
        if not candidate.exists():
            candidate = current_dir / name / "Tillerfile"
        if not candidate.exists():
            raise FileNotFoundError(f"load({label!r}): cannot find {name}.py or {name}/Tillerfile in {current_dir}")
        return candidate

    raise ValueError(f"Invalid load label: {label!r}")


def _load_python_file(
    path: Path,
    context: _TillerfileContext,
    loaded_cache: dict[str, starlark.FrozenModule],
) -> starlark.FrozenModule:
    """Load a .py file using the Python sandbox, exporting symbols as a FrozenModule.

    Policy files (like tools/tiller/policy.py) use Python features (closures,
    imports from tiller, etc.) that can't run in Starlark.  We exec them with
    the existing Python sandbox and wrap their exports.
    """
    source = path.read_text()
    _check_implicit_string_concat(source, str(path))
    code = compile(source, str(path), "exec")

    # Build Python sandbox globals with tiller symbols
    py_globals: dict[str, Any] = {"__builtins__": dict(SAFE_BUILTINS)}
    py_globals.update(_tiller_types())
    py_globals.update(_tiller_builders_unwrapped())
    py_globals["FileRef"] = lambda p: FileRef(path=str((path.parent / p).resolve()))

    exec(code, py_globals)

    # Extract public exports (not starting with _, not builtins)
    builtin_names = (
        set(SAFE_BUILTINS)
        | set(_tiller_types())
        | set(_tiller_builders_unwrapped())
        | {"load", "FileRef", "__builtins__"}
    )
    exports = {k: v for k, v in py_globals.items() if not k.startswith("_") and k not in builtin_names}

    # Build a Starlark Module with exports as OpaquePythonObject or callables
    mod = starlark.Module()
    for name, value in exports.items():
        if callable(value):
            # Wrap callables so their return values are also opaque
            def _wrap_export(fn=value):
                def wrapper(*args, **kwargs):
                    result = fn(*args, **kwargs)
                    if isinstance(result, list):
                        return [_maybe_opaque(item) for item in result]
                    return _maybe_opaque(result)

                return wrapper

            mod.add_callable(name, _wrap_export())
        else:
            mod[name] = _opaque(value) if not isinstance(value, (str, int, float, bool, type(None))) else value

    return mod.freeze()


def _load_starlark_file(
    path: Path,
    context: _TillerfileContext,
    globals_: starlark.Globals,
    dialect: starlark.Dialect,
    loaded_cache: dict[str, starlark.FrozenModule],
) -> starlark.FrozenModule:
    """Load a Starlark/Tillerfile as a FrozenModule."""
    # FileRef() and load(":x") are relative to the file they're written in, so
    # this file gets its own path. Everything else in the context stays shared.
    context = dataclasses.replace(context, file_path=path.resolve())
    source = path.read_text()
    ast = starlark.parse(str(path), source, dialect=dialect)

    mod = starlark.Module()
    _install_module_symbols(mod, context, auto_register=False)
    # Load the prelude so input()/base64/hashes/json resolve in loaded files too
    # — without this a load()ed Tillerfile that declares input() fails with
    # "Variable `input` not found" (the prelude is only otherwise loaded into
    # the root module by _evaluate_raw).
    _load_prelude(globals_, dialect, mod)

    file_loader = _make_file_loader(context, globals_, dialect, loaded_cache)
    starlark.eval(mod, ast, globals_, file_loader=file_loader)

    return mod.freeze()


def _install_module_symbols(
    module: starlark.Module,
    context: _TillerfileContext,
    *,
    auto_register: bool = True,
) -> None:
    """Install every tiller symbol (types, builders, helpers, transforms,
    secret sources, prelude support callables) onto a Starlark Module."""
    for name, fn in _make_type_callables(context).items():
        module.add_callable(name, fn)
    for name, fn in _make_helper_callables().items():
        module.add_callable(name, fn)
    for name, fn in _make_builder_callables(context, auto_register=auto_register).items():
        module.add_callable(name, fn)
    for name, fn in _make_transform_callables().items():
        if isinstance(fn, starlark.OpaquePythonObject):
            module[name] = fn
        else:
            module.add_callable(name, fn)
    for name, fn in _make_secret_callables(context.secret_mode).items():
        module.add_callable(name, fn)
    for name, fn in _make_input_callables(context).items():
        module.add_callable(name, fn)
    for name, fn in _make_applyset_callables(context, auto_register=auto_register).items():
        module.add_callable(name, fn)
    for name, fn in _make_prelude_helper_callables().items():
        module.add_callable(name, fn)


# ---------------------------------------------------------------------------
# Prelude loading
# ---------------------------------------------------------------------------

_PRELUDE_PATH = Path(__file__).parent / "prelude.star"


def _load_prelude(
    globals_: starlark.Globals,
    dialect: starlark.Dialect,
    module: starlark.Module,
) -> None:
    """Evaluate the prelude into the given module.

    The prelude defines `input()` as a Starlark function that dispatches
    to _py_input_raw / _py_resolve_image / _py_coerce_bool callables
    already on the module.
    """
    source = _PRELUDE_PATH.read_text()
    ast = starlark.parse("prelude.star", source, dialect=dialect)
    starlark.eval(module, ast, globals_)


# ---------------------------------------------------------------------------
# Shared evaluation setup
# ---------------------------------------------------------------------------


def _evaluate_raw(
    path: Path,
    input_values: dict[str, str] | None = None,
    workspace_root: Path | None = None,
    secret_mode: SecretMode = "redacted",
    pins: dict[str, str] | None = None,
) -> _TillerfileContext:
    """Evaluate a Tillerfile with Starlark and return the raw context.

    Shared by evaluate_tillerfile, inspect_tillerfile_inputs, and
    list_tillerfile_targets.
    """
    workspace = workspace_root or _find_workspace_root(path.parent)
    context = _TillerfileContext(
        graph=ResourceGraph(),
        file_path=path.resolve(),
        workspace_root=workspace,
        input_values=input_values or {},
        secret_mode=secret_mode,
        pins=pins or {},
    )
    loaded_cache: dict[str, starlark.FrozenModule] = {}

    globals_ = _make_globals()
    dialect = _make_dialect()

    module = starlark.Module()
    _install_module_symbols(module, context, auto_register=True)

    file_loader = _make_file_loader(context, globals_, dialect, loaded_cache)
    _load_prelude(globals_, dialect, module)

    source = path.read_text()
    ast = starlark.parse(str(path), source, dialect=dialect)
    try:
        starlark.eval(module, ast, globals_, file_loader=file_loader)
    except starlark.StarlarkError as e:
        msg = str(e)
        # Re-raise known error patterns as clean Python exceptions
        if "Required input" in msg:
            raise ValueError(msg) from e
        if "duplicate applyset name" in msg:
            raise ValueError(msg) from e
        if "register()" in msg or "apply()" in msg:
            raise TypeError(msg) from e
        if "FileRef" in msg and "not found" in msg:
            raise FileNotFoundError(msg) from e
        raise

    return context


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _finalize_apply_target(
    apply_target: ApplyTarget, override_namespace: str | None = None
) -> tuple[ResourceGraph, ReleaseConfig]:
    """Build + transform the graph for a single apply() target.

    Builds a fresh graph from the target's explicit resource list, then runs
    the core pipeline followed by the user pipeline.

    ``override_namespace`` re-targets the whole release to a different namespace
    BEFORE the transforms run, so every namespace-derived property moves together
    — object ``metadata.namespace``, the ApplySet id, ServiceMonitor selectors —
    rather than just the kubectl flag. The namespace is a property of the release.
    """
    if override_namespace:
        apply_target.config.namespace = override_namespace

    graph = ResourceGraph()
    for r in apply_target.resources:
        graph.add(r)

    core = apply_target.core_pipeline if apply_target.core_pipeline is not None else CORE_PIPELINE
    user = apply_target.pipeline or []
    for transform in [*core, *user]:
        transform(graph, apply_target.config)

    return graph, apply_target.config


def evaluate_tillerfile(
    path: Path,
    input_values: dict[str, str] | None = None,
    target: str | None = None,
    workspace_root: Path | None = None,
    secret_mode: SecretMode = "redacted",
    pins: dict[str, str] | None = None,
    override_namespace: str | None = None,
) -> tuple[ResourceGraph, ReleaseConfig]:
    """Evaluate a Tillerfile using the Starlark runtime."""
    context = _evaluate_raw(path, input_values, workspace_root, secret_mode=secret_mode, pins=pins)

    if not context.apply_targets:
        raise ValueError(f"{path}: missing apply([...]) call (declare a bundle of applyset() values)")

    # Select the target
    if target is not None:
        matches = [t for t in context.apply_targets if t.config.name == target]
        if not matches:
            available = [t.config.name for t in context.apply_targets]
            raise ValueError(f"{path}: no apply() target named {target!r}. Available: {available}")
        apply_target = matches[0]
    elif len(context.apply_targets) == 1:
        apply_target = context.apply_targets[0]
    else:
        names = [t.config.name for t in context.apply_targets]
        raise ValueError(
            f"{path}: multiple applysets in bundle: {names}. Use --apply-target to select one, or --all-targets."
        )

    return _finalize_apply_target(apply_target, override_namespace)


def evaluate_all_targets(
    path: Path,
    input_values: dict[str, str] | None = None,
    workspace_root: Path | None = None,
    secret_mode: SecretMode = "redacted",
    pins: dict[str, str] | None = None,
    override_namespace: str | None = None,
) -> list[tuple[ResourceGraph, ReleaseConfig]]:
    """Evaluate a Tillerfile and finalize *every* applyset in its bundle.

    Each applyset in the apply([...]) bundle (including any composed in via
    load()) is built + transformed independently and returned in bundle order.
    Callers render and apply each separately so every applyset keeps its own
    ApplySet. ``override_namespace`` re-targets every release to one namespace.
    """
    context = _evaluate_raw(path, input_values, workspace_root, secret_mode=secret_mode, pins=pins)

    if not context.apply_targets:
        raise ValueError(f"{path}: missing apply([...]) call (declare a bundle of applyset() values)")

    return [_finalize_apply_target(t, override_namespace) for t in context.apply_targets]


def inspect_tillerfile_inputs(
    path: Path,
    workspace_root: Path | None = None,
) -> list[InputDecl]:
    """Evaluate a Tillerfile to collect input declarations.

    Errors are suppressed because required inputs without values will fail
    evaluation, but we still return declarations made before the failure.
    """
    workspace = workspace_root or _find_workspace_root(path.parent)
    context = _TillerfileContext(
        graph=ResourceGraph(),
        file_path=path.resolve(),
        workspace_root=workspace,
        input_values={},
        secret_mode="redacted",
    )
    loaded_cache: dict[str, starlark.FrozenModule] = {}
    globals_ = _make_globals()
    dialect = _make_dialect()

    module = starlark.Module()
    _install_module_symbols(module, context, auto_register=True)

    file_loader = _make_file_loader(context, globals_, dialect, loaded_cache)
    _load_prelude(globals_, dialect, module)

    source = path.read_text()
    ast = starlark.parse(str(path), source, dialect=dialect)
    try:
        starlark.eval(module, ast, globals_, file_loader=file_loader)
    except (ValueError, TypeError, starlark.StarlarkError):
        pass  # Expected for required inputs without values

    return context.input_declarations


def list_tillerfile_targets(
    path: Path,
    input_values: dict[str, str] | None = None,
    workspace_root: Path | None = None,
) -> list[str]:
    """Evaluate a Tillerfile and return the names of all apply() targets."""
    try:
        context = _evaluate_raw(path, input_values, workspace_root)
    except (ValueError, TypeError, starlark.StarlarkError):
        return []

    return [t.config.name for t in context.apply_targets]
