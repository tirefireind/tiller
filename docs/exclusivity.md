# Sharing scarce resources

Some things in a cluster can only be used by one release at a time, and Kubernetes can't
always tell. The usual example is a GPU. If the device plugin lets several pods share
one, Kubernetes will happily schedule two model servers on it, and the second runs out
of memory when it loads its model.

Tiller lets a release say what it needs to itself. It can then warn you about two
releases that want the same thing, and safely swap one for the other while you test.

[`examples/gpu`](../examples/gpu/Tillerfile) has both halves of the example below.

## Claims

Name the thing in an annotation, on any object in the release:

```python
llm = deployment(
    name = "server",
    image = "registry.example.com/llm:7",
    annotations = {"tiller.tirefireind.us/exclusive": "gpu-vram:gpu-1"},
)
```

The value can be any string, or several separated by commas. Two releases conflict if
they have one in common, so agree on a format. `gpu-vram:<node>` works well.

Tiller works out some claims for itself: a Service's fixed `clusterIP` or `nodePort`, and
a `hostPort` on a pod that's tied to one node.

Don't use claims for CPU, memory or whole GPUs. Kubernetes already keeps track of those.

## Permanent and ephemeral releases

A release is permanent unless you say otherwise. An ephemeral one is a temporary
stand-in, such as a release candidate:

```python
apply([applyset(
    name = "llm-staging",
    namespace = "llm",
    lifecycle = "ephemeral",
    ttl = "2h",
    resources = [llm],
)])
```

`ttl` limits how long it may displace a permanent release. It's a number followed by `s`,
`m`, `h` or `d`. Without it there is no limit.

`tiller apply` refuses an ephemeral release, because it would land beside the permanent
one.

## Finding conflicts

```console
$ tiller conflicts
  [swap ] ephemeral-permanent: gpu-vram:gpu-1 <- llm, llm-staging
OK: no permanent-permanent conflicts across 13 release(s).
```

An ephemeral release that shares a claim with a permanent one is expected. Two permanent
releases that share one are an error, and the command exits with 1, so you can run it in
CI.

## Swapping

```sh
tiller stage gpu/staging --against gpu -- ./burn_in.sh
```

This does the following:

1. Finds the permanent releases that share a claim with `gpu/staging`. If there's more
   than one, it stops unless you pass `--multi`.
2. Scales their Deployments and StatefulSets to zero.
3. Applies `gpu/staging`, and waits for it to start.
4. Runs your command.
5. Deletes the ephemeral release, and scales the others back up. It does this even if
   something above failed.

Production is down from step 2 to step 5. Try it with `--dry-run` first.

**Only swap for something that's freed when the permanent release's Deployments and
StatefulSets scale to zero**, such as GPU memory or a `hostPort`. Tiller finds other
conflicts, but `stage` can't resolve them, and doesn't notice until it has already
stopped the permanent release:

- A Service keeps its fixed `clusterIP` or `nodePort`, so the cluster rejects the
  ephemeral release's Service. Give that one a different address.
- A DaemonSet, a Job or a CronJob keeps running, and so keeps what it claims.

Step 5 deletes the release's Deployments, StatefulSets, Services, ConfigMaps and
ServiceMonitors. Anything else it created, such as a Secret, a claim or an Ingress, stays
until you delete it.

## If it's interrupted

Before scaling a workload down, Tiller writes the original replica count and the deadline
on the workload itself. If `tiller stage` is killed, the cluster still knows what to put
back:

```sh
tiller reconcile-exclusions
```

This restores anything whose stand-in is gone, or has run past its `ttl`. Run it from a
CronJob, so that nobody has to notice.

**Keep both releases in the same namespace.** `reconcile-exclusions` looks for the
stand-in in the namespace of the release it displaced. If it's anywhere else, it looks
like it's gone, and the permanent release is started again beside it.
