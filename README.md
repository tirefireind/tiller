# Tiller

Tiller generates Kubernetes manifests from Starlark, and applies them.

You describe a release in a `Tillerfile`. Tiller turns it into objects, not text, so
it can do the tedious parts for you: prefix names and fix every reference to them,
set labels and namespaces, pin images, fill in secrets, put things in a workable
order, and delete what you've removed.

```python tillerfile
IMAGE = input("image", type = ImageRef, default = ImageRef("registry.example.com/hello"))

config = configmap(name = "config", data = {"motd": "Hello from Tiller"})
config_vol, config_mounts = configmap_mount(config, "/etc/hello")

web = deployment(
    name = "web",
    image = IMAGE,
    port = 8080,
    volumes = [config_vol],
    volume_mounts = config_mounts,
)
svc = service(name = "web", port = 80, target_port = 8080)
ing = ingress(name = "web", host = "hello.example.com", service_ref = svc)

apply([applyset(
    name = "hello",
    namespace = "hello",
    resources = [config, web, svc, ing],
)])
```

This isn't the Tiller that ran inside your cluster for Helm 2. There is no server
side: it's a command that writes YAML and calls `kubectl`.

## Install

You need Python 3.11 or newer. To apply anything you also need `kubectl` 1.27 or
newer on your `PATH`, and the 1Password CLI if you use `onepassword()`.

```sh
uv tool install git+https://github.com/tirefireind/tiller
```

The `tiller` package on PyPI is an unrelated project.

## Use

Save the Tillerfile above as `hello/Tillerfile` in a git repository, and from the
top of that repository:

```sh
tiller render hello    # print the manifests
tiller diff hello      # compare them with the cluster
tiller apply hello     # apply them, and delete what's no longer there
```

`render` hides secrets only if they come from one of Tiller's
[secret functions](docs/tillerfile.md#secrets), so check its output before you share it.

`apply` checks the whole release against the API server first, so it won't stop
halfway because the last object was invalid. The namespace has to exist already, so
run `kubectl create namespace hello` before the first apply.

## Documentation

- [Writing a Tillerfile](docs/tillerfile.md)
- [Builtin reference](docs/builtins.md): every builder, type, helper and transform
- [Command reference](docs/cli.md)
- [Pipelines](docs/pipeline.md): how names, labels and your own policy get applied
- [Sharing scarce resources](docs/exclusivity.md): swapping one release for another
  that needs the same GPU
- [Bazel rules](docs/bazel.md): build an image, pin its digest and deploy it with
  one command
- [Design](docs/design.md): why it works this way, and what it doesn't do

[`examples/`](examples) has a complete Tillerfile for each of the common cases, next
to the manifests it produces.

## Status

Tiller runs one homelab, and it's shaped by what that needed. Expect interfaces to
change between commits, and pin the one you use. Labels and annotations are prefixed
`tiller.tirefireind.us/`. They end up in selectors that Kubernetes won't let you
change, so the prefix isn't configurable.

It is developed in a private monorepo and exported here with its history.
