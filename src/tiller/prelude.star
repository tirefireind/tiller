# Tiller Starlark prelude.
#
# Evaluated once per tiller invocation. Defines:
#   - input()     — input variable resolution (Starlark because type=ImageRef
#                   passes a callable that can't cross the Python boundary)
#   - base64, hashes, json — helper structs backed by Python callables
#
# All other tiller builtins (builders, types, transforms) are injected as
# Python callables on the Module.

_MISSING = struct(__sentinel__ = True)

def input(name, type = str, default = _MISSING):
    """Declare and resolve an input variable.

    Args:
        name: Input variable name (matched against --set KEY=VALUE).
        type: Expected type -- str, int, float, bool, or ImageRef.
        default: Default value if not provided via --set.
    """
    raw = _py_input_raw(name)

    if raw != None:
        if type == ImageRef:
            # Resolve --pin at eval time and return a concrete pinned
            # string, not an opaque ImageRef — so it str()s/concats/embeds
            # like a secret does.
            return _py_resolve_image(name, raw, default if default != _MISSING else None)
        elif type == int:
            return int(raw)
        elif type == float:
            return float(raw)
        elif type == bool:
            return _py_coerce_bool(raw)
        else:
            return raw
    elif default != _MISSING:
        if type == ImageRef:
            return _py_resolve_image(name, None, default)
        _py_record_input(name, default)
        return default
    else:
        fail("Required input '" + name + "' not provided. Use --set " + name + "=VALUE")

# Helper structs. These operate on plain strings / dicts / lists — no secret
# awareness, so they're mode-independent. In redacted mode, calling e.g.
# base64.encode(onepassword("...")) just encodes the literal "redacted".
base64 = struct(
    encode = _py_b64encode,
    decode = _py_b64decode,
)

hashes = struct(
    sha1 = _py_sha1,
    md5 = _py_md5,
    sha256 = _py_sha256,
)

json = struct(
    encode = _py_json_encode,
    decode = _py_json_decode,
)
