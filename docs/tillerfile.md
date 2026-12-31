# Writing a Tillerfile

A `Tillerfile` is written in [Starlark](https://github.com/bazelbuild/starlark), which
looks like Python. It usually has four parts:

```python tillerfile
# 1. Load what you share with other Tillerfiles.
load("//infra:policy", "house_pipeline", "limits")

# 2. Declare what can change from outside.
IMAGE = input("image", type = ImageRef, default = ImageRef("registry.example.com/web"))

# 3. Build the objects.
web = deployment(name = "server", image = IMAGE, port = 8080, resources = limits("256Mi"))
svc = service(name = "server", port = 80, target_port = 8080)

# 4. Group them into a release, and apply it.
apply([applyset(
    name = "web",
    namespace = "web",
    resources = [web, svc],
    pipeline = house_pipeline(),
)])
```

The [examples](../examples) are complete versions of everything on this page.

## Where files go

`tiller render web` looks for `web/Tillerfile` at the top of your repository, then
for `*/web/Tillerfile` one level down. A target containing a slash is a path, either
to a Tillerfile or to the directory it's in.

The top of the repository is the nearest directory above that contains `.git`, `.jj`
or a file named `WORKSPACE`. Labels starting with `//` are relative to it.

## The language

Tillerfiles have functions, `if`, `for`, comprehensions, `lambda` and f-strings. Unlike
Python, they have no `import`, `while`, `class`, `try` or `with`, and two string
literals side by side are an error rather than one string.

The [builtin reference](builtins.md) lists every function Tiller adds. From Starlark
you also get `abs`, `all`, `any`, `bool`, `chr`, `dict`, `dir`, `enumerate`, `fail`,
`float`, `getattr`, `hasattr`, `hash`, `int`, `isinstance`, `len`, `list`, `max`,
`min`, `ord`, `print`, `range`, `repr`, `reversed`, `sorted`, `str`, `struct`,
`tuple`, `type` and `zip`. There are no sets.

Builders take keyword arguments only.

## Names and references

Give objects short names. Tiller adds the release name in front, so the Deployment
above becomes `web-server`, and it updates everything that refers to it.

Pass the object itself where a builder accepts one:

```python
ing = ingress(name = "server", host = "web.example.com", service_ref = svc)
data_vol, data_mount = pvc_mount(data, "/var/lib/web")
```

A plain string works too, if it's the short name of something in the same release:

```python
env = {"DATABASE_URL": K8sSecretKeyRef("creds", "database-url")}
```

A string that doesn't match anything in the release is left alone, so you can refer to
objects that already exist.

Some objects keep the name you give them: Namespaces, ClusterRoles and
ClusterRoleBindings, anything named in the release's `external_names`, and a
[`ManagedResource`](builtins.md#managedresource) marked
`tiller.tirefireind.us/no-prefix`.

Pods are selected by a label holding the short name, so a `service()` finds a
`deployment()` with the same `name`. If the names differ, pass `selector`:

```python
svc = service(
    name = "public",
    target_port = 8080,
    selector = {"tiller.tirefireind.us/component": "server"},
)
```

## Inputs

`input()` declares a value that can be set when you run Tiller:

```python
HOST = input("host", default = "web.example.com")
REPLICAS = input("replicas", type = int, default = 1)
TOKEN_NAME = input("token-name")    # no default, so it's required
```

`type` is `str`, `int`, `float`, `bool` or `ImageRef`. Set inputs on the command line,
or in a TOML file of top-level keys:

```sh
tiller render web --set host=test.example.com --set replicas=2
tiller render web -f production.toml
```

`--set` wins over a file, and later files win over earlier ones. `tiller inputs web`
lists what a Tillerfile accepts.

### Images

An `ImageRef` input takes any of these:

| Value | Meaning |
|-------|---------|
| `registry.example.com/web:1.4` | That repository and tag |
| `registry.example.com/web@sha256:...` | That repository and digest |
| `registry.example.com/web` | That repository, tag `latest` |
| `sha256:...` | The default's repository, with this digest |

You usually don't need to set it. `--pin registry.example.com/web=sha256:...` replaces
the tag everywhere that repository is used. The [Bazel rules](bazel.md) do this with
the image they just built.

The input's value is a string, already pinned, so you can also put it in a ConfigMap
or an argument.

Tiller refuses to apply an image whose digest is all zeros. Use one as the default to
make sure an unpinned release can't be deployed.

## Secrets

```python
password = onepassword("op://infra/postgres/password")    # 1Password, using `op`
token = env_secret("API_TOKEN")                           # an environment variable
fixture = literal_secret("not very secret")               # for testing

creds = secret(name = "creds", data = {
    "database-url": "postgres://app:" + password + "@db.example.com/app",
})
```

All three return a string, so you can build other values out of them. `base64`, `json`
and `hashes` are there to help, for example with a registry login:

```python
auth = base64.encode("robot:" + onepassword("op://infra/registry/password"))
pull = secret(
    name = "pull-secret",
    type = "kubernetes.io/dockerconfigjson",
    data = {".dockerconfigjson": json.encode({
        "auths": {"registry.example.com": {"auth": auth}},
    })},
)
```

`tiller render` never reads the real value: each of them returns `redacted`.
`tiller apply` and `tiller diff` do read it, and so does `tiller render --resolve-secrets`.

Those three functions are the only things `render` redacts. It doesn't look at where a
value ends up, so a password from `input()`, a values file, a `FileRef` or a plain string
is printed in full, even inside a `secret()`. The output is only safe to share if every
secret in the release comes from one of the three.

## Files

`FileRef` puts a file's contents in a ConfigMap:

```python
config = configmap(name = "config", data = {"app.toml": FileRef("etc/app.toml")})
```

The path is relative to the Tillerfile. A missing file is an error right away.

## Loading other files

| Label | File |
|-------|------|
| `//infra:policy` | `infra/policy.py`, or `infra/policy/Tillerfile` |
| `//umbrella/api` | `umbrella/api/Tillerfile` |
| `:helpers` | `helpers.py` beside this file, or `helpers/Tillerfile` |

A `.py` module runs as restricted Python. Tiller's builders, types and transforms are
already in scope, and it can't import, open files or `load()` other modules. It also
doesn't get `input()`, `applyset()`, the secret functions, `base64`, `json` or `hashes`,
so pass it values rather than having it look them up.

Use a `.py` module for [transforms](pipeline.md#writing-a-transform). Functions that
only build objects can go in either kind of file.

Names starting with an underscore can't be loaded.

### `everything()` and `register()`

Instead of naming each object, you can pass `resources = everything()`. That is every
object built so far in the main Tillerfile, including inside its own functions. It
doesn't include objects built in a loaded file, unless you `register()` them:

```python
load("//infra:web", "web_app")

register(web_app("server", IMAGE))
apply([applyset(name = "web", namespace = "web", resources = everything())])
```

## Releases

`applyset()` describes a release, and `apply()` takes a list of them.

| Argument | Meaning |
|----------|---------|
| `name` | Goes in front of every object's name. Required. |
| `namespace` | Where its objects go. Required. |
| `resources` | The objects in it. Required. |
| `pipeline` | [Transforms](pipeline.md) to run on it. |
| `create_namespace` | See [The namespace](#the-namespace). |
| `external_names` | Names to leave without a prefix. |
| `lifecycle`, `ttl` | See [Sharing scarce resources](exclusivity.md). |

`kubectl` records what's in each release in a Secret named `<name>-applyset`. When you
remove an object from the Tillerfile, the next apply deletes it from the cluster.
**Renaming a release leaves the old one running**, because Tiller doesn't know that
they're related. Delete it yourself.

### The namespace

Create the release's namespace yourself before the first apply:

```sh
kubectl create namespace web
```

Tiller can't do it for you, because `kubectl` keeps its record of the release in that
namespace, and writes it before anything else.

A release can still own its Namespace once it exists. Pass `create_namespace = True`, and
put the `create_namespace` transform in the pipeline. Be careful with this: if you later
take the Namespace out of the release, **the next apply deletes it and everything in
it**.

### Several releases in one file

```python
apply([staging, prod])
```

Each needs its own name. Choose one with `--apply-target staging`, or use them all with
`--all-targets`. See [`examples/environments`](../examples/environments/Tillerfile).

### Including another Tillerfile's release

An applyset is a value, so you can load one from another Tillerfile:

```python
load("//umbrella/api", api = "deploy")

apply([shared, api])
```

The other file's own `apply()` does nothing when it's loaded. The release keeps its
name, so deploying it from here or by itself manages the same objects. See
[`examples/umbrella`](../examples/umbrella/Tillerfile).
