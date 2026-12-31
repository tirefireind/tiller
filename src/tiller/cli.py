"""CLI for tiller."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import click
import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from tiller.exclusivity import find_conflicts
from tiller.index import build_index
from tiller.loader import _MISSING
from tiller.render import (
    render_all_targets,
    render_pipeline,
    render_pipeline_with_config,
    resolve_target_path,
)
from tiller.staging import reconcile, stage
from tiller.starlark_loader import (
    inspect_tillerfile_inputs,
    list_tillerfile_targets,
)


def _parse_set_flags(set_flags: tuple[str, ...]) -> dict[str, str]:
    """Parse --set KEY=VALUE flags into a dict."""
    result = {}
    for s in set_flags:
        if "=" not in s:
            click.echo(f"Invalid --set format: {s!r}. Expected KEY=VALUE", err=True)
            raise SystemExit(1)
        key, value = s.split("=", 1)
        result[key] = value
    return result


def _load_values_files(files: tuple[str, ...]) -> dict[str, str]:
    """Load and merge values from TOML files (left-to-right precedence)."""
    if not files:
        return {}

    result = {}
    for f in files:
        with open(f, "rb") as fh:
            data = tomllib.load(fh)
        # Flatten to string values
        for k, v in data.items():
            result[k] = str(v)
    return result


def _merge_inputs(
    set_flags: tuple[str, ...],
    values_files: tuple[str, ...],
) -> dict[str, str]:
    """Merge inputs from --set flags and -f values files. --set wins."""
    inputs = _load_values_files(values_files)
    inputs.update(_parse_set_flags(set_flags))
    return inputs


def _parse_pins(pin: tuple[str, ...]) -> dict[str, str]:
    """Parse --pin REPO=DIGEST flags into a dict."""
    pins = {}
    for p in pin:
        if "=" not in p:
            click.echo(f"Invalid --pin format: {p!r}. Expected REPO=DIGEST", err=True)
            raise SystemExit(1)
        repo, digest = p.split("=", 1)
        pins[repo] = digest
    return pins


def _apply_args_from_descriptor(descriptor_file: str) -> tuple[str, dict[str, str], str, str | None]:
    """Derive (tiller target, image pins, namespace, git_sha) from a delivery descriptor.

    The descriptor's `target` is a Bazel label like ``@@//apps/web:deploy_deliver``;
    its package maps to that project's Tillerfile (``apps/web/Tillerfile``), unless the
    descriptor names another in ``tillerfile``. The pinned image digests + namespace are
    deployed exactly as delivered — only secrets are resolved fresh (live), so the deployed artifact matches what was delivered. The
    delivered ``git_sha`` is surfaced as a Tillerfile input so a release can stamp its own
    version (e.g. so a running service can report which commit it is).
    """
    with open(descriptor_file) as fh:
        descriptor = json.load(fh)

    label = descriptor["target"].lstrip("@")
    package = label.split(":", 1)[0].lstrip("/")  # //apps/web -> apps/web
    tillerfile = descriptor.get("tillerfile") or f"{package}/Tillerfile".lstrip("/")
    if "/" not in tillerfile:
        tillerfile = f"./{tillerfile}"  # a path in the root package, not a project's name
    return tillerfile, dict(descriptor.get("images", {})), descriptor.get("namespace"), descriptor.get("git_sha")


_ZERO_DIGEST_RE = re.compile(r"@sha256:0+(?=$|[^0-9a-f])")
_OPAQUE_MARKER = "<opaque python object>"


def _check_opaque_leakage(rendered_yaml: str) -> None:
    """Refuse rendered output that contains the Starlark opaque marker.

    `str(opaque_value)` in Starlark returns the literal string
    `"<opaque python object>"`, so a Tillerfile that writes
    `{"image": str(IMAGE_INPUT)}` silently embeds that string in the
    manifest. Render succeeds, ImagePullBackOff follows. Catch it at
    the rendered-yaml boundary.
    """
    if _OPAQUE_MARKER not in rendered_yaml:
        return
    raise click.ClickException(
        "refusing to apply: rendered manifests contain the Starlark "
        f"opaque marker {_OPAQUE_MARKER!r}. This usually means a "
        "Tillerfile called `str(IMAGE_INPUT)` on an `input(type=ImageRef)` "
        "value — pass the input directly instead, the YAML representer "
        "and --pin both handle it."
    )


def _check_zero_digest_images(rendered_yaml: str) -> None:
    """Reject manifests whose container images carry the placeholder
    all-zero sha256 digest.

    Tillerfiles declare images with `input("image", type=ImageRef,
    default=ImageRef(..., digest="sha256:0000…"))`. The deploy pipeline
    is meant to override that default via `--pin`. When the pipeline is
    skipped or buggy the placeholder leaks into the cluster, the kubelet
    spends days in ImagePullBackOff against a digest that doesn't exist,
    and (if the workload is a CronJob with `concurrencyPolicy: Forbid`)
    every subsequent tick is silently suppressed.

    We don't require digest pinning generally — `:latest` and other tags
    are still allowed. We only refuse the all-zero digest, which is a
    sentinel value that's never a legitimate manifest digest.
    """
    offenders: list[str] = []
    for doc in yaml.safe_load_all(rendered_yaml):
        if not isinstance(doc, dict):
            continue
        kind = doc.get("kind", "?")
        name = (doc.get("metadata") or {}).get("name", "?")
        for container in _walk_containers(doc):
            image = container.get("image", "")
            if isinstance(image, str) and _ZERO_DIGEST_RE.search(image):
                cname = container.get("name", "?")
                offenders.append(f"{kind}/{name} container={cname!r} image={image}")
    if offenders:
        msg = (
            "refusing to apply: container images pinned to the all-zero sha256 placeholder "
            "(this is tiller's input default — the deploy pipeline failed to pin a real digest):\n"
            + "\n".join(f"  - {line}" for line in offenders)
        )
        raise click.ClickException(msg)


def _walk_containers(doc: dict) -> list[dict]:
    """Yield every container dict reachable from a Kubernetes manifest.

    Generic walker rather than a per-kind switch — finds containers in
    pods, deployments, statefulsets, daemonsets, jobs, cronjobs, and any
    other shape that nests a `containers`/`initContainers`/
    `ephemeralContainers` list of dicts. Doesn't care about workload
    kind, version, or where in the spec the pod template lives.
    """
    out: list[dict] = []

    def visit(node):
        if isinstance(node, dict):
            for key in ("containers", "initContainers", "ephemeralContainers"):
                value = node.get(key)
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            out.append(item)
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(doc)
    return out


def _resolve_workspace_root(workspace_root: str | None) -> Path | None:
    """Convert --workspace-root string to Path, or None for auto-detect."""
    if workspace_root:
        return Path(workspace_root).resolve()
    return None


@click.group()
def main():
    """Render and apply Kubernetes manifests written in Starlark."""
    pass


@main.command()
@click.argument("target")
@click.option("--set", "set_flags", multiple=True, help="Set input: KEY=VALUE")
@click.option("-f", "values_files", multiple=True, help="Values file (TOML)")
@click.option("--pin", multiple=True, help="Pin image: REPO=DIGEST")
@click.option(
    "--resolve-secrets",
    is_flag=True,
    help="Resolve secrets to real values instead of the literal 'redacted'. Use with caution.",
)
@click.option("--check", is_flag=True, help="Validate only — exit 0 if valid, 1 if not")
@click.option("--apply-target", "apply_target", default=None, help="Select apply() target by name")
@click.option(
    "--all-targets",
    "all_targets",
    is_flag=True,
    help="Render every applyset in the Tillerfile's apply([...]) bundle (including ones "
    "composed in via load()), concatenated. Mutually exclusive with --apply-target.",
)
@click.option(
    "--workspace-root",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Override workspace root (default: auto-detect via .git/.jj)",
)
@click.option("--output", "-o", default=None, type=click.Path(), help="Write YAML to file instead of stdout")
@click.option(
    "--override-namespace",
    default=None,
    help="Re-target the release to this namespace (stamps object metadata, ApplySet id, "
    "namespace selectors). Mirrors `tiller apply --override-namespace`.",
)
def render(
    target: str,
    set_flags: tuple[str, ...],
    values_files: tuple[str, ...],
    pin: tuple[str, ...],
    resolve_secrets: bool,
    check: bool,
    apply_target: str | None,
    all_targets: bool,
    workspace_root: str | None,
    output: str | None,
    override_namespace: str | None,
):
    """Render a target to YAML on stdout.

    Values from onepassword(), env_secret() and literal_secret() are printed as
    'redacted'. Nothing else is hidden: a password from an input or a file is
    printed in full, even in a Secret. Pass --resolve-secrets to print the real
    values of those three as well (use sparingly).
    """
    if all_targets and apply_target:
        click.echo("Error: --all-targets and --apply-target are mutually exclusive.", err=True)
        raise SystemExit(1)

    inputs = _merge_inputs(set_flags, values_files)
    pins = _parse_pins(pin)
    ws_root = _resolve_workspace_root(workspace_root)
    secret_mode = "live" if resolve_secrets and not check else "redacted"

    try:
        if all_targets:
            rendered = render_all_targets(
                target,
                inputs=inputs,
                pins=pins,
                secret_mode=secret_mode,
                workspace_root=ws_root,
                override_namespace=override_namespace,
            )
            yaml_output = "---\n".join(y for y, _config in rendered)
        else:
            yaml_output = render_pipeline(
                target,
                inputs=inputs,
                pins=pins,
                secret_mode=secret_mode,
                apply_target=apply_target,
                workspace_root=ws_root,
                override_namespace=override_namespace,
            )
    except Exception as e:
        if check:
            click.echo(f"FAIL: {e}", err=True)
            raise SystemExit(1)
        click.echo(f"Error: {e}", err=True)
        raise SystemExit(1)

    if check:
        # Validate the YAML parses and has required fields
        try:
            docs = [d for d in yaml.safe_load_all(yaml_output) if d is not None]
            for doc in docs:
                if "apiVersion" not in doc or "kind" not in doc:
                    click.echo(
                        f"FAIL: document missing apiVersion or kind: {doc.get('metadata', {}).get('name', '?')}",
                        err=True,
                    )
                    raise SystemExit(1)
                if "metadata" not in doc or "name" not in doc["metadata"]:
                    click.echo("FAIL: document missing metadata.name", err=True)
                    raise SystemExit(1)
        except yaml.YAMLError as e:
            click.echo(f"FAIL: invalid YAML: {e}", err=True)
            raise SystemExit(1)
        click.echo(f"OK: {len(docs)} resources validated", err=True)
        return

    if output:
        Path(output).write_text(yaml_output)
    else:
        click.echo(yaml_output, nl=False)


@main.command()
@click.argument("target")
@click.option(
    "--workspace-root",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Override workspace root (default: auto-detect via .git/.jj)",
)
def targets(target: str, workspace_root: str | None):
    """List apply() targets declared in a Tillerfile."""
    ws_root = _resolve_workspace_root(workspace_root)

    try:
        path = resolve_target_path(target, workspace_root=ws_root)
        names = list_tillerfile_targets(path, workspace_root=ws_root)
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        raise SystemExit(1)

    if not names:
        click.echo("No apply() targets declared.")
        return

    for name in names:
        click.echo(f"  {name}")


@main.command()
@click.argument("target")
@click.option(
    "--workspace-root",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Override workspace root (default: auto-detect via .git/.jj)",
)
def inputs(target: str, workspace_root: str | None):
    """List declared inputs for a target."""
    ws_root = _resolve_workspace_root(workspace_root)

    try:
        path = resolve_target_path(target, workspace_root=ws_root)
        decls = inspect_tillerfile_inputs(path, workspace_root=ws_root)
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        raise SystemExit(1)

    if not decls:
        click.echo("No inputs declared.")
        return

    for decl in decls:
        default_str = "" if decl.default is _MISSING else f" (default: {decl.default!r})"
        required_str = " [REQUIRED]" if decl.default is _MISSING else ""
        click.echo(f"  {decl.name:20s} type={decl.type.__name__}{default_str}{required_str}")


@main.command()
@click.argument("target")
@click.option("--set", "set_flags", multiple=True, help="Set input: KEY=VALUE")
@click.option("-f", "values_files", multiple=True, help="Values file (TOML)")
@click.option("--pin", multiple=True, help="Pin image: REPO=DIGEST")
@click.option("--apply-target", "apply_target", default=None, help="Select apply() target by name")
@click.option(
    "--workspace-root",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Override workspace root (default: auto-detect via .git/.jj)",
)
def diff(
    target: str,
    set_flags: tuple[str, ...],
    values_files: tuple[str, ...],
    pin: tuple[str, ...],
    apply_target: str | None,
    workspace_root: str | None,
):
    """Render a target and diff against the cluster.

    Always resolves secrets, since the live cluster stores real values and
    redacted output would produce spurious diffs on every secret field.
    """
    inputs = _merge_inputs(set_flags, values_files)
    pins = _parse_pins(pin)
    ws_root = _resolve_workspace_root(workspace_root)

    try:
        output = render_pipeline(
            target,
            inputs=inputs,
            pins=pins,
            secret_mode="live",
            apply_target=apply_target,
            workspace_root=ws_root,
        )
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        raise SystemExit(1)

    result = subprocess.run(
        ["kubectl", "diff", "-f", "-"],
        input=output,
        text=True,
        capture_output=True,
    )
    if result.stdout:
        click.echo(result.stdout, nl=False)
    if result.returncode == 0:
        click.echo("No differences.", err=True)
    elif result.returncode == 1:
        pass  # diff found, already printed
    else:
        click.echo(result.stderr, err=True)
        raise SystemExit(result.returncode)


@main.command(name="apply")
@click.argument("target", required=False)
@click.option("--set", "set_flags", multiple=True, help="Set input: KEY=VALUE")
@click.option("-f", "values_files", multiple=True, help="Values file (TOML)")
@click.option("--pin", multiple=True, help="Pin image: REPO=DIGEST")
@click.option("--apply-target", "apply_target", default=None, help="Select apply() target by name")
@click.option(
    "--all-targets",
    "all_targets",
    is_flag=True,
    help="Apply every applyset in the Tillerfile's apply([...]) bundle (including ones "
    "composed in via load()), each under its own ApplySet. Mutually exclusive with --apply-target.",
)
@click.option("--dry-run", is_flag=True, help="Pass --dry-run=server to kubectl; apply nothing")
@click.option(
    "--no-preflight",
    "no_preflight",
    is_flag=True,
    help="Skip the server-side dry-run preflight. Needed only to bootstrap a release "
    "whose own objects depend on something it creates in the same apply (a Namespace, "
    "a CRD) — the API server can't validate those until the parent exists.",
)
@click.option(
    "--allow-ephemeral",
    "allow_ephemeral",
    is_flag=True,
    help="Permit applying a lifecycle='ephemeral' release directly. Normally these "
    "must come up via `tiller stage`, which suppresses their permanent peers first.",
)
@click.option(
    "--namespace",
    "-n",
    default=None,
    help="Override kubectl namespace only (the rendered objects keep their baked namespace)",
)
@click.option(
    "--override-namespace",
    default=None,
    help="Re-target the whole release to this namespace: stamps the rendered objects' "
    "metadata.namespace, the ApplySet id, and namespace selectors — and applies there. "
    "Use this (not --namespace) to deploy a release into a different namespace, e.g. an "
    "ephemeral staging namespace.",
)
@click.option(
    "--descriptor",
    "descriptor_file",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Deploy a delivery descriptor (see the tiller_deliver Bazel rule): derive the Tillerfile target, "
    "image pins, and namespace from it and re-render at the current checkout. "
    "The caller is responsible for checking out the descriptor's git_sha first.",
)
@click.option(
    "--workspace-root",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Override workspace root (default: auto-detect via .git/.jj)",
)
def apply_cmd(
    target: str | None,
    set_flags: tuple[str, ...],
    values_files: tuple[str, ...],
    pin: tuple[str, ...],
    apply_target: str | None,
    all_targets: bool,
    dry_run: bool,
    no_preflight: bool,
    allow_ephemeral: bool,
    namespace: str | None,
    override_namespace: str | None,
    descriptor_file: str | None,
    workspace_root: str | None,
):
    """Evaluate a Tillerfile, render with live secrets, kubectl apply with ApplySet pruning.

    Every release is preflighted with a server-side dry run first, so a release the
    API server would reject fails closed instead of half-landing. See --no-preflight.
    """
    if all_targets and apply_target:
        click.echo("Error: --all-targets and --apply-target are mutually exclusive.", err=True)
        raise SystemExit(1)

    inputs = _merge_inputs(set_flags, values_files)
    pins = _parse_pins(pin)

    if descriptor_file:
        target, descriptor_pins, descriptor_ns, descriptor_sha = _apply_args_from_descriptor(descriptor_file)
        # Explicit --pin / --namespace still win over the descriptor's.
        descriptor_pins.update(pins)
        pins = descriptor_pins
        namespace = namespace or descriptor_ns
        # Surface the delivered git_sha to the Tillerfile (a release that declares a
        # `git_sha` input stamps its own version from it). An explicit --set wins.
        if descriptor_sha:
            inputs.setdefault("git_sha", descriptor_sha)
    elif not target:
        raise click.UsageError("Provide a TARGET or --descriptor.")

    ws_root = _resolve_workspace_root(workspace_root)

    # Build the list of (yaml, config) releases to apply. A single target is
    # just a one-element list, so the apply loop below is shared.
    try:
        if all_targets:
            releases = render_all_targets(
                target,
                inputs=inputs,
                pins=pins,
                secret_mode="live",
                workspace_root=ws_root,
                override_namespace=override_namespace,
            )
        else:
            output, config = render_pipeline_with_config(
                target,
                inputs=inputs,
                pins=pins,
                secret_mode="live",
                apply_target=apply_target,
                workspace_root=ws_root,
                override_namespace=override_namespace,
            )
            releases = [(output, config)]
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        raise SystemExit(1)

    # Validate every release up front so we don't apply half the stack and
    # then bail on a leak in a later one.
    for output, config in releases:
        try:
            _check_opaque_leakage(output)
            _check_zero_digest_images(output)
        except click.ClickException as e:
            click.echo(f"Error: [{config.name}] {e.message}", err=True)
            raise SystemExit(1)

    # An ephemeral release is a transient peer (e.g. a staging burn-in) that must
    # come up via `tiller stage`, which suppresses the permanent release holding
    # its exclusive claim first. Applied directly (by a CD sweep, say) it would land
    # beside prod and wedge both. Refuse unless explicitly forced.
    if not allow_ephemeral:
        ephemeral = [config.name for _output, config in releases if config.lifecycle == "ephemeral"]
        if ephemeral:
            click.echo(
                f"Error: {', '.join(ephemeral)} is lifecycle='ephemeral' — bring it up with "
                f"`tiller stage <target>` (which suppresses its permanent peer), not `tiller apply`. "
                f"Pass --allow-ephemeral to override.",
                err=True,
            )
            raise SystemExit(1)

    if all_targets:
        names = ", ".join(config.name for _output, config in releases)
        click.echo(f"Applying {len(releases)} release(s): {names}", err=True)

    env = {**os.environ, "KUBECTL_APPLYSET": "true"}

    def _apply_argv(config) -> tuple[str, list[str]]:
        # override_namespace already drove the render (config.namespace == it), so
        # the rendered objects and the kubectl flag agree. It wins over --namespace.
        ns = override_namespace or namespace or config.namespace
        applyset_ref = f"secret/{config.name}-applyset"
        return ns, [
            "kubectl",
            "apply",
            "--namespace",
            ns,
            "--prune",
            f"--applyset={applyset_ref}",
            "-f",
            "-",
        ]

    if dry_run:
        exit_code = 0
        for output, config in releases:
            ns, cmd = _apply_argv(config)
            click.echo(f"Dry-running {config.name} against namespace {ns}...", err=True)
            result = subprocess.run(cmd + ["--dry-run=server"], input=output, text=True, env=env)
            if result.returncode != 0:
                exit_code = result.returncode
                click.echo(f"  {config.name}: kubectl exited {result.returncode}", err=True)
        raise SystemExit(exit_code)

    # Preflight every release against the live API server before mutating anything.
    # kubectl renders objects in order and stops at the first rejection, so without
    # this a release half-lands: the objects ahead of the bad one are already live
    # and only the tail-end error says otherwise. Renaming an Ingress is the classic
    # case: the new one is denied by the nginx admission webhook (its host+path still
    # belong to the old Ingress) after the ConfigMap ahead of it has already replaced
    # the *live* site's config.
    #
    # This has to be --dry-run=server: --dry-run=client never leaves the client, so
    # it runs no admission webhooks and cheerfully green-lights exactly the Ingress
    # the API server was about to reject.
    if not no_preflight:
        for output, config in releases:
            _ns, cmd = _apply_argv(config)
            result = subprocess.run(
                cmd + ["--dry-run=server"],
                input=output,
                text=True,
                env=env,
                capture_output=True,
            )
            if result.returncode != 0:
                click.echo(f"Error: [{config.name}] preflight failed — nothing was applied.", err=True)
                click.echo(result.stderr.rstrip("\n"), err=True)
                click.echo(
                    "  A release that creates a Namespace or CRD its own objects live in "
                    "cannot be preflighted on its first apply; re-run with --no-preflight.",
                    err=True,
                )
                raise SystemExit(1)

    exit_code = 0
    for output, config in releases:
        ns, cmd = _apply_argv(config)
        click.echo(f"Applying {config.name} to namespace {ns}...", err=True)
        result = subprocess.run(cmd, input=output, text=True, env=env)
        if result.returncode != 0:
            exit_code = result.returncode
            # Keep going so the rest of the stack still reconciles; report the
            # first failing exit code at the end.
            click.echo(f"  {config.name}: kubectl exited {result.returncode}", err=True)

    raise SystemExit(exit_code)


@main.command(name="conflicts")
@click.argument("targets", nargs=-1)
@click.option("--workspace-root", "workspace_root", default=None)
def conflicts_cmd(targets: tuple[str, ...], workspace_root: str | None):
    """Detect exclusivity conflicts across in-repo releases.

    Renders the given TARGETS (or every Tillerfile in the repo if none given),
    derives each release's exclusive-claim set, and reports any key claimed by
    more than one release. Two *permanent* releases sharing a key is an error
    (exit 1); an *ephemeral* release sharing a key with a permanent one is the
    intended `tiller stage` swap and is reported as info.
    """
    ws_root = _resolve_workspace_root(workspace_root)
    releases, errors = build_index(list(targets) or None, workspace_root=ws_root)
    for err in errors:
        click.echo(f"  (skipped un-evaluatable target: {err})", err=True)

    conflicts = find_conflicts([r.claims for r in releases])
    errors_found = [c for c in conflicts if c.is_error]

    for c in conflicts:
        marker = "ERROR" if c.is_error else "swap "
        click.echo(f"  [{marker}] {c.kind}: {c.key} <- {', '.join(c.releases)}")

    if errors_found:
        click.echo(
            f"Error: {len(errors_found)} permanent-permanent conflict(s) — two standing "
            f"releases cannot both hold an exclusive claim.",
            err=True,
        )
        raise SystemExit(1)
    click.echo(f"OK: no permanent-permanent conflicts across {len(releases)} release(s).", err=True)


@main.command(name="stage")
@click.argument("target")
@click.option(
    "--against",
    multiple=True,
    help="Limit peer search to these target(s). Default: discover every Tillerfile.",
)
@click.option("--multi", is_flag=True, help="Confirm suppressing more than one permanent peer.")
@click.option(
    "--dry-run", "dry_run", is_flag=True, help="Print the swap without changing the cluster or running COMMAND."
)
@click.option("--ready-timeout", "ready_timeout", default="300s")
@click.option("--set", "set_flags", multiple=True, help="Set input: KEY=VALUE")
@click.option("--pin", multiple=True, help="Pin image: REPO=DIGEST")
@click.option("--workspace-root", "workspace_root", default=None)
@click.argument("command", nargs=-1)
def stage_cmd(
    target: str,
    against: tuple[str, ...],
    multi: bool,
    dry_run: bool,
    ready_timeout: str,
    set_flags: tuple[str, ...],
    pin: tuple[str, ...],
    workspace_root: str | None,
    command: tuple[str, ...],
):
    """Bring an ephemeral release up, suppressing the permanent peer(s) it
    conflicts with; optionally run COMMAND, then restore the peer(s).

    The suppression invariant is recorded on the live peer workloads, so
    `tiller reconcile-exclusions` restores them even if this process is killed.

        tiller stage apps/llm/staging --against apps/llm -- ./burn_in_checks.sh
    """
    ws_root = _resolve_workspace_root(workspace_root)
    rc = stage(
        target,
        against=list(against) or None,
        workspace_root=ws_root,
        multi=multi,
        dry_run=dry_run,
        command=list(command) or None,
        ready_timeout=ready_timeout,
        inputs=_merge_inputs(set_flags, ()),
        pins=_parse_pins(pin),
        log=lambda m: click.echo(m, err=True),
    )
    raise SystemExit(rc)


@main.command(name="reconcile-exclusions")
@click.option("--namespace", "namespace", default=None, help="Limit to one namespace (default: all).")
@click.option("--dry-run", "dry_run", is_flag=True)
def reconcile_exclusions_cmd(namespace: str | None, dry_run: bool):
    """Restore any peer whose suppressing ephemeral release is gone or whose TTL
    expired. The crash-safe backstop to `tiller stage`; run it on a CronJob."""
    reconcile(namespace, dry_run=dry_run, log=lambda m: click.echo(m, err=True))
