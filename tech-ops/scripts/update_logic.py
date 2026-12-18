"""Update logic for object-tech-ops, run on the orchestrator (no SSH).

One script for several nodes and operations (ctx.node.id, ctx.operation.name):

- update_checks: create, check_drift, update. Reasons to refuse an update are
  reported as its drift. Its update raises with them, and so does its create,
  which is what runs when "Run automatic reinstall" reinstalls it.
- env_precheck: check_drift. Drift when Script URL changes (its update downloads
  that installer), or, airgapped, when an image changes (its update downloads
  and extracts the offline package again).
- install_app: check_drift and postupdate. Drift when SeaweedFS needs work: a
  new SeaweedFS or Caddy image, a new installer, or no recorded state yet.
- env_postcheck: check_drift. Drift whenever install_app drifts, so its update
  refreshes the capabilities after install_app's.

The desired state is the update record's old inputs, overlaid with the inputs
the update sent. That is right in preview too, where operation inputs still
hold the old values. Outside an update it's the deployment's inputs. The
recorded state is install_app's swfs_facts runtime property, which
swfs_app.sh writes on the VM after each install and update. A refused change
is never drift on install_app, and swfs_app.sh repeats the checks that matter
on the VM.

Nothing here logs the inputs: they hold the SeaweedFS password.
"""
import re

DEFAULT_SCRIPT_URL = ("https://github.com/Chubtoad5/seaweedfs-installer/releases/download/"
                      "v1.5.0/install-seaweedfs")
# An image change needs an installer that clears the mount an NFS client holds
# while seaweed-mount is recreated (seaweedfs-installer v1.5.0, S35).
MIN_UPGRADE_INSTALLER = (1, 5, 0)
DEFAULTS = {"run_arg": "install", "offline_mode": False}
INSTALL_TASKS = ("install", "install push")
# (input, form label, product, an example tag)
IMAGES = (("swfs_image", "SeaweedFS Container Image", "SeaweedFS", "4.58"),
          ("caddy_image", "Caddy Container Image", "Caddy", "2.11.9"))
APP_SETTINGS = ("swfs_image", "caddy_image", "script_url")


def version(value):
    """'4.58', '2.11.9' or 'v1.5.0' -> a tuple of ints; None if it isn't one."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})", str(value or "").strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def text(ver):
    return ".".join(str(part) for part in ver)


def bare(ref):
    """An image reference without a registry host or Docker Hub's library/, so
    'reg.lab:5000/library/caddy:2.11.3' and 'caddy:2.11.3' compare equal. In
    registry mode the containers run the registry's copy of the form's image."""
    ref = str(ref or "").strip()
    if "/" in ref:
        first, rest = ref.split("/", 1)
        if "." in first or ":" in first or first == "localhost":
            ref = rest
    if ref.startswith("library/"):
        ref = ref[len("library/"):]
    return ref


def tag(ref):
    """The tag of an image reference, or '' (no tag, or a digest)."""
    ref = bare(ref).split("@", 1)[0]
    name = ref.rsplit("/", 1)[-1]
    return name.split(":", 1)[1] if ":" in name else ""


def installer_release(url):
    """The version of a GitHub release asset URL of install-seaweedfs, or None."""
    match = re.search(r"/releases/download/(v?\d+\.\d+\.\d+)/install-seaweedfs$", str(url or ""))
    return version(match.group(1)) if match else None


def setting(values, name):
    """An input's value, with the blueprint default for a null or missing one
    (inputs hidden by only_with or exclusive_with arrive as null)."""
    value = (values or {}).get(name)
    return DEFAULTS.get(name) if value is None else value


def desired_state(deployment_inputs, record):
    """Old inputs overlaid with the inputs the update sent (new_inputs holds
    only those); the deployment's inputs when there is no update."""
    if not record:
        return dict(deployment_inputs or {})
    values = dict(record.get("old_inputs") or {})
    values.update(record.get("new_inputs") or {})
    return values


def installs(old):
    return setting(old, "run_arg") in INSTALL_TASKS


def airgapped(want):
    return bool(setting(want, "offline_mode"))


def running(facts, old, name):
    """The image that runs: the recorded one, or before anything was recorded
    (a deployment from 1.3.0.0) the stored input."""
    return (facts or {}).get(name) or setting(old, name)


def image_problem(want, old, facts, name, product, example):
    """Why this image can't change to the one asked, or None."""
    have, asked = running(facts, old, name), setting(want, name)
    if not asked or bare(asked) == bare(have):
        return None
    asked_version = version(tag(asked))
    if not asked_version:
        return (f"{product} image {asked} has no version tag, such as {example}. "
                "An update compares versions, so that it never goes back to an older one. Enter the version's tag.")
    have_version = version(tag(have))
    if have_version and asked_version < have_version:
        return (f"{product} {text(have_version)} is running and {asked} is older. Going back isn't done by an update "
                f"(see the README, Going back). Update again with {text(have_version)} or later.")
    return None


def image_changes(want, old, facts):
    """{input: (running, asked)} for each image this update would change, refused ones left out."""
    found = {}
    for name, _label, product, example in IMAGES:
        have, asked = running(facts, old, name), setting(want, name)
        if asked and bare(asked) != bare(have) and not image_problem(want, old, facts, name, product, example):
            found[name] = (have, asked)
    return found


def upgrade_installer(want, facts):
    """The installer version this update would run online: the Script URL's
    release when the update moves it (env_precheck downloads it before
    install_app runs), otherwise the recorded one. None when it can't be told,
    such as a URL that isn't a release asset; swfs_app.sh then checks on the VM."""
    url = setting(want, "script_url")
    if not facts:
        return installer_release(url)
    if url and url != facts.get("installer_url"):
        return installer_release(url)
    return version(facts.get("installer_version"))


def installer_moves(want, old, facts):
    url = setting(want, "script_url")
    if airgapped(want) or not url:
        return False
    before = (facts or {}).get("installer_url") or setting(old, "script_url")
    return url != before


def install_drift(want, old, facts):
    """{item: why} for what install_app's update has to do. Empty: nothing."""
    if not installs(old):
        return {}
    found = {}
    if not facts:
        found["state"] = ("not recorded yet (a deployment from an earlier version): the update records it, "
                          "and changes nothing else unless an image changes too")
    if not refusals(want, old, facts):
        for name, (have, asked) in image_changes(want, old, facts).items():
            found[name] = f"{bare(have)} -> {bare(asked)}"
        if installer_moves(want, old, facts):
            found["installer"] = "Script URL changed: the update downloads that installer and runs it"
    return found


def precheck_drift(want, old, facts):
    """env_precheck downloads the installer when Script URL changes, and
    airgapped, the offline package again when an image changes."""
    if not installs(old) or refusals(want, old, facts):
        return {}
    if airgapped(want):
        if image_changes(want, old, facts):
            return {"offline_package": "an image changes: the update downloads and extracts the offline package again"}
        return {}
    if installer_moves(want, old, facts):
        return {"script_url": "changed: the update downloads that installer"}
    return {}


def refusals(want, old, facts):
    """Reasons this update can't go ahead. Each one leaves SeaweedFS unchanged."""
    if not installs(old):
        changed = [name for name in APP_SETTINGS if setting(want, name) != setting(old, name)]
        if changed:
            return [f"This deployment's Install Task is {setting(old, 'run_arg')}: it didn't install SeaweedFS, so "
                    f"{', '.join(changed)} can't change. Create a new save deployment for a new offline package."]
        return []
    reasons = []
    for name, _label, product, example in IMAGES:
        problem = image_problem(want, old, facts, name, product, example)
        if problem:
            reasons.append(problem)
    if image_changes(want, old, facts) and not airgapped(want):
        inst = upgrade_installer(want, facts)
        if inst and inst < MIN_UPGRADE_INSTALLER:
            reasons.append(f"Changing an image needs SeaweedFS installer v{text(MIN_UPGRADE_INSTALLER)} or later, "
                           "which keeps SMB and NFS working while the containers are recreated, and this update "
                           f"would run v{text(inst)}. Set Script URL to {DEFAULT_SCRIPT_URL} (this version's "
                           "default), in this update or before it.")
    url = setting(want, "script_url")
    release = installer_release(url)
    if installer_moves(want, old, facts) and release and release < MIN_UPGRADE_INSTALLER:
        reasons.append(f"Script URL is installer v{text(release)}, and an update runs only v"
                       f"{text(MIN_UPGRADE_INSTALLER)} or later (an older one can issue new S3 keys). Use "
                       f"{DEFAULT_SCRIPT_URL}, this version's default.")
    return reasons


def warnings(want, old, facts):
    """Worth saying at the start of an update; never fails it."""
    if not installs(old) or refusals(want, old, facts):
        return []
    changes = image_changes(want, old, facts)
    if not changes:
        return []
    said = ", ".join(f"{bare(have)} -> {bare(asked)}" for have, asked in changes.values())
    return [f"Upgrading {said}. S3, the Filer, SMB and NFS pause while the containers restart (seconds). An update "
            "doesn't go back by itself: back up first (README, Upgrading SeaweedFS and Caddy)."]


def postupdate_problems(want, old, facts):
    """What install_app's update should have done and didn't."""
    if not installs(old):
        return []
    if not facts:
        return ["The update didn't record SeaweedFS's state (swfs_facts)."]
    problems = []
    for name, _label, product, example in IMAGES:
        asked, have = setting(want, name), facts.get(name)
        if asked and bare(asked) != bare(have):
            problems.append(f"{product} runs {bare(have) or 'nothing'}, not {bare(asked)}.")
    return problems


def drift(node_id, items):
    return {"resource_id": node_id, "diff_count": len(items), "diff": items} if items else None


def main():
    from dell import ctx
    from dell.exceptions import NonRecoverableError
    from dell.manager import get_rest_client

    node, op = ctx.node.id, ctx.operation.name.split(".")[-1]
    workflow = ctx.workflow_id
    if node == "update_checks" and op == "create" and workflow != "update":
        ctx.logger.info("update checks: nothing to check outside an update")
        return
    try:
        client = get_rest_client()
        record = None
        if workflow == "update":
            update_id = (client.executions.get(ctx.execution_id).parameters or {}).get("update_id")
            if update_id:
                record = client.deployment_updates.get(update_id, _include=["old_inputs", "new_inputs"])
        deployment_inputs = None
        if not record:
            deployment_inputs = client.deployments.get(ctx.deployment.id, _include=["inputs"]).inputs
        want = desired_state(deployment_inputs, record)
        old = dict(record.get("old_inputs") or {}) if record else dict(want)
        if node == "install_app":
            facts = ctx.instance.runtime_properties.get("swfs_facts")
        else:
            found = client.node_instances.list(deployment_id=ctx.deployment.id, node_id="install_app")
            facts = (found[0].runtime_properties or {}).get("swfs_facts") if found else None
        facts = dict(facts) if facts else None
    except Exception as err:  # API not reachable: don't block, swfs_app.sh checks again on the VM
        ctx.logger.warning(f"{node}: could not read this update ({err}); no change from here")
        if op == "check_drift":
            ctx.returns(None)
        return

    if node == "update_checks":
        reasons = refusals(want, old, facts)
        if op == "check_drift":
            for warning in warnings(want, old, facts):
                ctx.logger.warning(f"update checks: {warning}")
            for reason in reasons:
                ctx.logger.warning(f"update checks: {reason}")
            ctx.returns(drift(node, {f"refused_{n}": r for n, r in enumerate(reasons, 1)}))
        elif reasons:
            raise NonRecoverableError(" ".join(reasons))
        else:
            ctx.logger.info(f"update checks: {op}: passed")
        return

    if op == "check_drift":
        if node == "env_precheck":
            items = precheck_drift(want, old, facts)
        elif node == "install_app":
            items = install_drift(want, old, facts)
        elif node == "env_postcheck":
            items = ({"capabilities": "refreshed after install_app's update"}
                     if install_drift(want, old, facts) else {})
        else:
            items = {}
        for name, why in items.items():
            ctx.logger.info(f"{node}: {name}: {why}")
        ctx.returns(drift(node, items))
        return

    if node == "install_app" and op == "postupdate":
        problems = postupdate_problems(want, old, facts)
        if problems:
            raise NonRecoverableError("SeaweedFS isn't as requested after the update: " + " ".join(problems))
        ctx.logger.info("install_app: SeaweedFS is as requested")
        return

    ctx.logger.info(f"{node}: {op}: nothing to do")


main()
