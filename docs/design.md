# Design

## Objects, not text

Helm fills in text templates, so it doesn't know what it's producing. It can't tell
that a string in a Deployment is the name of a ConfigMap, so renaming one means
templating both by hand.

In Tiller, `configmap()` returns an object and `configmap_mount(config, ...)` refers
to it. Tiller knows where Kubernetes keeps names, images and selectors in each kind
of object. That lets it rename a whole release consistently, pin an image wherever it
is used, and add a pull secret to every pod that needs one.

## Starlark

A Tillerfile is [Starlark](https://github.com/bazelbuild/starlark), the language of
Bazel's `BUILD` files. It has functions, loops over lists and comprehensions, so you
can factor out what your services have in common. It has no imports, file access or
unbounded loops, so a Tillerfile always finishes, and what it renders depends only on
its files and inputs.

`tiller apply` makes one exception. Secrets come from 1Password or the environment,
and they're read while the Tillerfile runs so that you can build other values out of
them.

Modules named `.py` run as Python instead, because transforms need to modify objects
in place. They get a restricted set of builtins and can't import. That keeps policy
code honest, but it is **not a security boundary**: don't run Tillerfiles from people
you wouldn't give your cluster credentials to.

## Policy is code you pass in

A release takes a `pipeline`: a list of functions that each modify its objects. Pull
secrets, recommended labels and scrape configuration are all transforms, and so is
anything you write. Tiller has no plugin system and no site-wide configuration file.
You `load()` your policy like any other module, and you can see where it's applied.

## No state of its own

`kubectl` tracks what a release contains, using an
[ApplySet](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/declarative-config/#alternative-kubectl-apply-f-directory-prune).
Tiller keeps no release history, so to roll back you apply an older commit.

## Limits

- It checks references between objects in a release, not their schemas. The API
  server does that, in the dry run before each apply.
- There is no chart ecosystem. To use somebody's Helm chart, use Helm.
- ApplySets are still an alpha feature of `kubectl`.
- An object of a kind Tiller has no builder for can be written by hand with
  [`ManagedResource`](builtins.md#managedresource), but Tiller won't find the
  references inside it.
