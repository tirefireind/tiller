# Command reference

| Command | What it does |
|---------|--------------|
| [`render`](#tiller-render) | Print the manifests |
| [`diff`](#tiller-diff) | Compare them with the cluster |
| [`apply`](#tiller-apply) | Apply them, and delete what's been removed |
| [`targets`](#tiller-targets) | List the releases in a Tillerfile |
| [`inputs`](#tiller-inputs) | List its inputs |
| [`conflicts`](#tiller-conflicts) | Find releases that can't run at the same time |
| [`stage`](#tiller-stage) | Run one release in place of another |
| [`reconcile-exclusions`](#tiller-reconcile-exclusions) | Undo a `stage` that was interrupted |

Every command that takes a `TARGET` accepts the name of a directory, or a path to a
Tillerfile or its directory. See [Where files go](tillerfile.md#where-files-go).

## Shared options

| Option | Meaning | Commands |
|--------|---------|----------|
| `--set KEY=VALUE` | Set an [input](tillerfile.md#inputs). Repeatable. | `render`, `diff`, `apply`, `stage` |
| `-f FILE` | Read inputs from a TOML file. Repeatable. | `render`, `diff`, `apply` |
| `--pin REPO=DIGEST` | Use this digest for every image from that repository. Repeatable. | `render`, `diff`, `apply`, `stage` |
| `--apply-target NAME` | Choose one release from a Tillerfile with several. | `render`, `diff`, `apply` |
| `--all-targets` | Use every release in the Tillerfile. | `render`, `apply` |
| `--override-namespace NS` | Move the whole release to another namespace. | `render`, `apply` |
| `--workspace-root DIR` | The directory that `//` labels are relative to. | `render`, `diff`, `apply`, `targets`, `inputs`, `conflicts`, `stage` |

## `tiller render`

```sh
tiller render TARGET
```

Prints the manifests as YAML. A value from `onepassword()`, `env_secret()` or
`literal_secret()` is printed as `redacted`. Nothing else is hidden, even in a Secret:
inputs, `-f` files, `FileRef` contents and strings in the Tillerfile are printed as they
are. See [Secrets](tillerfile.md#secrets).

| Option | Meaning |
|--------|---------|
| `--check` | Print nothing, and exit with 1 if the manifests aren't valid. |
| `--output FILE`, `-o` | Write to a file. |
| `--resolve-secrets` | Print the real values of those three too. |

`--check` finds errors in the Tillerfile, duplicate objects and missing references. It
doesn't contact the cluster, so it can't tell whether a field name is right. Use
`tiller apply --dry-run` for that.

## `tiller diff`

```sh
tiller diff TARGET
```

Runs `kubectl diff` on the manifests. It reads the real secrets, because otherwise every
Secret would look different, so **don't publish its output**.

It doesn't show objects that `apply` would delete. It exits with 0 whether or not there
are differences.

## `tiller apply`

```sh
tiller apply [TARGET]
```

Renders the manifests with real secrets, and gives them to `kubectl apply`. It then
deletes objects that were in the release last time and aren't now.

| Option | Meaning |
|--------|---------|
| `--dry-run` | Only do the check described below, and print the result. |
| `--no-preflight` | Skip the check. |
| `--allow-ephemeral` | Apply an [ephemeral](exclusivity.md) release directly. |
| `--namespace NS`, `-n` | Pass a different namespace to `kubectl`. The objects keep the one from the Tillerfile, so you probably want `--override-namespace`. |
| `--descriptor FILE` | Deploy what a [delivery descriptor](bazel.md#delivery) describes, instead of naming a target. |

With `--all-targets`, if one release fails to apply, Tiller carries on with the rest and
exits with an error at the end.

### Apply preflight

`kubectl` applies objects one at a time and stops at the first that's rejected, which can
leave a release half updated. So Tiller first sends every release to the API server as a
dry run. If anything is rejected, it applies nothing.

Two cases need some help:

- **The release contains a CRD, or a second namespace, and objects that need it.** On
  the first apply the API server can't check those objects. Use `--no-preflight` once.
- **You renamed an Ingress.** ingress-nginx rejects a second Ingress for the same host and
  path. Delete the old one first.

## `tiller targets`

```sh
tiller targets TARGET
```

```console
$ tiller targets environments
  shop-staging
  shop-prod
```

## `tiller inputs`

```sh
tiller inputs TARGET
```

```console
$ tiller inputs web
  image                type=ImageRef (default: ImageRef(repository='registry.example.com/web', tag='1.4.2', digest=None))
  host                 type=str (default: 'web.example.com')
```

It runs the Tillerfile to find out, so it stops at the first required input, and doesn't
list that one.

## `tiller conflicts`

```sh
tiller conflicts [TARGETS]...
```

Lists the exclusive claims held by more than one release, and exits with 1 if two
permanent releases share one. Without targets, it checks every Tillerfile in the
repository. See [Sharing scarce resources](exclusivity.md).

## `tiller stage`

```sh
tiller stage TARGET [-- COMMAND...]
```

Stops the permanent release that `TARGET` conflicts with, applies `TARGET`, runs
`COMMAND`, and puts everything back. It exits with the command's exit code.

It stops a release by scaling its Deployments and StatefulSets to zero, which doesn't
free every kind of claim. See [Swapping](exclusivity.md#swapping).

`--set` and `--pin` apply to `TARGET`. The releases it might stop are read with their
default inputs. If yours are deployed with others that change their name, namespace or
claims, Tiller won't find the right one to stop.

| Option | Meaning |
|--------|---------|
| `--against TARGET` | Only consider stopping this release. Repeatable. By default Tiller checks every Tillerfile. |
| `--multi` | Allow it to stop more than one release. |
| `--ready-timeout TIME` | How long to wait for `TARGET` to start. Defaults to `300s`. If it isn't ready by then, the command runs anyway. |
| `--dry-run` | Print what would happen, and change nothing. |

## `tiller reconcile-exclusions`

Restores releases that `tiller stage` stopped, if it was killed before it could or ran
past its time limit. Run it on a schedule.

| Option | Meaning |
|--------|---------|
| `--namespace NS` | Only look in this namespace. |
| `--dry-run` | Print what would happen, and change nothing. |

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | It worked |
| 1 | Something was wrong with the Tillerfile or its inputs, or the preflight failed |
| 2 | The command line was wrong, or `stage` couldn't start |

If `kubectl` fails, `apply` and `diff` exit with its code.
