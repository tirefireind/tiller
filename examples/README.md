# Examples

Each directory has a `Tillerfile` and the `expected.yaml` it renders, which the tests
compare. From here:

```sh
tiller render web
```

| Example | Shows |
|---------|-------|
| [`web`](web/Tillerfile) | A web app with a config file, a volume and an Ingress |
| [`cron`](cron/Tillerfile) | A nightly job, and secrets built from 1Password |
| [`environments`](environments/Tillerfile) | Staging and production from one function |
| [`umbrella`](umbrella/Tillerfile) | One deploy that includes other Tillerfiles' releases |
| [`gpu`](gpu/Tillerfile) | Two releases that can't run at once, and how to swap them |
| [`raw`](raw/Tillerfile) | Kinds of object that Tiller has no builder for |
| [`infra/policy.py`](infra/policy.py) | The policy they all share, with a transform of its own |
| [`bazel`](bazel) | A separate Bazel workspace that builds an image and pins it |

`environments` and `umbrella` contain several releases, so pick one with
`--apply-target`, or render them all with `--all-targets`.

The empty `WORKSPACE` file marks this directory as the root that `//infra:policy` is
relative to. In a repository of your own, the `.git` directory does that.
