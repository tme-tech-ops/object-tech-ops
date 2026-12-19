# Changelog for object-tech-ops

All notable changes to this blueprint are recorded here. The version is also
the catalog revision to upload the blueprint as.

## 1.4.0.0 - 2026-12-19

An update can upgrade a running SeaweedFS and Caddy in place. Same input and
capability names as 1.3.0.0, except two hidden inputs that were removed. Updating a
1.3.0.0 deployment to it with the same images changes nothing on the VM.

- Added: **SeaweedFS Container Image**, **Caddy Container Image**, **Script URL** and
  **Offline Binary Configuration Secret** can change in an update. A newer image tag
  upgrades SeaweedFS or Caddy in place and keeps the data, the S3 keys, the Caddy CA
  and the SMB and NFS shares. The new images are pulled before anything restarts, and
  the update checks that both containers run the new images afterwards.
- Added: the update refuses, before it changes anything, a lower version, a tag that
  isn't a version (such as `latest`), an image change on a `save` or `push` deployment,
  an image change with an installer older than `v1.5.0`, and a Script URL older than
  `v1.5.0`. Preview lists the change or the reason it would be refused.
- Added: an airgapped deployment upgrades from a new offline package, selected by a
  new Offline Binary Configuration Secret in the same update. The update stops before
  it changes anything when the package doesn't hold the images asked for.
- Added: the deployment records the images and installer the VM runs (`swfs_facts`),
  and an update compares the request with them, not with the form.
- Fixed: in an update that changes an image, a reinstall used to keep the running
  SeaweedFS and report success. It now stops with "Nothing was changed".
- Fixed: a `save` with **Upload save package** reported the package as uploaded
  (`offline_package_uploaded: true`) when the file server answered with a redirect
  or a 401, so nothing was stored; an airgapped install from that URL then failed
  with "not in gzip format". The upload now needs a 2xx answer, or the deployment
  fails and names the HTTP code. The package keeps its name on the VM, so running
  Install again after fixing the Upload URL secret uploads it.
- Changed: new deployments install SeaweedFS 4.58 (was 4.54) and Caddy 2.11.9 (was
  2.11.3), with the same installer, `v1.5.0`.
- Removed: the hidden inputs `offline_binary_url` and `offline_binary_access_user`. The
  offline package's URL and user are read from the Offline Binary Configuration Secret
  directly.
- Changed: `tech-ops/scripts/swfs_install.sh` is now `swfs_app.sh` and handles both
  install and update; `no_drift.py` is replaced by `update_logic.py`.

## 1.3.0.0 - 2026-12-14

VMs that move between the nodes of a DDPC cluster, SeaweedFS 4.54, and any
SeaweedFS password. Same input and capability names as 1.2.1.0. Updating a 1.2.1.0
deployment to it changes nothing on the VM. Includes the changes of 1.2.2.0, which
was never released.

- Fixed: after the VM moved to another node, updating, reinstalling, healing or
  uninstalling failed ("Error reading SSH protocol banner"), because the node
  stored at install was used. Every step that connects to the VM now looks up the
  node first (`tech-ops/scripts/vm_node.py`). If that fails, the stored node is
  used, with a warning.
- Changed: new deployments install SeaweedFS 4.54 (was 4.30) with
  seaweedfs-installer `v1.5.0`. Existing ones keep their image and installer.
- Fixed, through the installer: SMB and NFS come back after a Docker restart, and
  a `push` no longer restarts Docker to trust a registry.
- Fixed: only a `save` deployment publishes, renames and uploads the offline
  package. An `install` on the same VM used to take the other deployment's.
- Fixed: a Heal (with Force reinstall) or reinstall of `install_app` repairs SMB
  and NFS when SeaweedFS runs but the mount behind them is dead. It needs installer
  `v1.4.1` or later on the VM. With an older one, nothing changes and the log says
  to restart the VM.
- Changed: an airgapped install without a registry stops before it installs
  anything when the offline package doesn't hold the images in the form, and names
  the ones it holds. A package saved with an earlier version holds another
  SeaweedFS than this version's default.
- Added: unit tests (`tests/`).
- Changed: `swfs_password` takes any printable character except a single
  quote, up to 128 characters (the installer's limit). `v1.4.0` passes it whole
  to the Admin UI, the Filer, the Master, SMB, Grafana and Caddy. A single quote
  stays refused: DAP's fabric plugin passes settings on an `export` line that
  the blueprint single-quotes.
- Changed: with an installer older than `v1.4.0` on the VM (an older airgapped
  package), `install_app` refuses a password holding `$`, `"`, `\`, `#`, a
  space, `*`, `?`, `[` or a colon at the end before the installer runs, as 1.2.1.0's
  form did, because that installer changes them.
- Fixed, through the installer: a password over 72 bytes stopped the install
  ("Failed to hash SWFS_PASSWORD"), and a password of exactly `-n` or `-e`
  broke the SMB login.
- Documented: a registry username can't contain a colon or start or end with a
  space, and a registry password that starts or ends with a space needs Docker
  29.3 or later on the VM.
- Documented: a `push` leaves its registry login on the VM, and moving another VM
  onto the node during a run can break the run's connection.

## 1.2.1.0 - 2026-11-11

Moves to seaweedfs-installer `v1.3.0` and fixes what was wrong in 1.2.0.0.
Updating a 1.2.0.0 deployment to it changes nothing on the VM.

- Changed: `script_url` defaults to the installer's `v1.3.0` release asset
  instead of commit `530e0b4`. `env_precheck` checks a GitHub release asset
  against that release's `SHA256SUMS`, keeps a file that doesn't match off the
  VM, and no longer downloads with `curl -k`. With `v1.3.0`, a re-run keeps the
  S3 keys, doesn't restart Caddy, and leaves Samba and NFS running when nothing
  changed. The installer exits 0 only once Caddy serves, records its version
  in `.install-state`, keeps its compose files private, and pins the helper
  scripts it downloads to releases.
- Fixed: text values reached the scripts through an unquoted shell `export`,
  so `$`, backticks, `\` and spaces in a password or other value were changed or
  broke the command. They are now single-quoted. The SeaweedFS password, user
  names, host names, Filer directory, buckets, cluster name, artifact URLs,
  registry URL and images are validated, and none accepts a single quote.
- Fixed: the SeaweedFS password goes into the installer's compose files, where
  `$`, `"`, `\`, `#` and a colon followed by a space or at the end change or
  cut it. The form refuses those. It also refuses a space, `*`, `?` and `[`:
  the SeaweedFS image's entrypoint passes the Admin UI password on unquoted, so
  it is split at spaces (the Admin UI then takes only the first word) and
  globbed.
- Fixed: the registry password travelled inside one command string, stored in
  `env_precheck`'s runtime properties (`install_cmd`), and a space or `*` in it
  split or expanded it. `install_app` now passes the registry user and
  password to the installer as separate, quoted arguments, and nothing stores
  them.
- Fixed: with Registry URL set, a `save` deployment failed, because the
  installer refuses `-registry` with `save`. `-registry` now goes only to
  `install`, `install push` and `push`, and `install push` or `push` without a
  registry stops with a reason.
- Fixed: the scripts left their settings, passwords included, in env files on
  the VM. Each script now deletes its env file first.
- Fixed: a failed check or install was retried for 15 minutes or more,
  re-running the installer each time. They now fail at once (exit code 1).
- Fixed: `env_postcheck` only checked that `seaweed-mini` ran, then published
  the inputs' user and password, with default ports in the URLs and no Filer
  directory. It now checks that Caddy answers on the Filer's
  `/<dir>/`, checks the credentials there, and publishes only credentials
  Caddy accepted. The URLs carry the deployment's ports, and the Filer URL ends
  in its directory.
- Fixed: a cleared optional text input could reach the installer as `None`;
  it now arrives empty, and the installer uses its default.
- Changed: online `install`, `install push` and `save` set
  `SWFS_FORCE_ONLINE=true`, so a package left in the home directory by an
  earlier `save` deployment can't switch them to the offline package.
- Changed: image defaults are `chrislusf/seaweedfs:4.30` and `caddy:2.11.3`,
  the versions the installer pins, instead of `latest`, which is still allowed.
- Fixed: texts. The README listed `vm_deployment_id` and SSH key inputs that
  don't exist, and said a re-run always issues new S3 keys. The `push` task
  doesn't push only saved images: online it pulls them from the internet. The
  registry projects it needs are now listed.
- Lint: the remaining findings are the plain-text `swfs_password` input, as in
  1.2.0.0. The linter no longer flags its uses in `definitions.yaml`, because
  they are wrapped in quotes; the input itself is still flagged.

## 1.2.0.0 - 2026-10-31

Safe deployment updates (Day-2). Works on a VM from edge-cloudinit-linux
1.0.0 or 1.2.0.0.

- Fixed: an update could delete the object store. `install_app`'s `stop` ran
  `install-seaweedfs uninstall`, and an update's automatic reinstall, a
  reinstall list or Heal runs `stop`. SeaweedFS and its data are now removed
  only when the deployment is uninstalled, and only for an `install` or
  `install push` deployment.
- Fixed: every run of the installer issued new random S3 keys, locking out
  existing S3 clients. An update no longer runs the installer, and a
  reinstall or Heal of `install_app` keeps an installed, running SeaweedFS
  instead of re-running it.
- Changed: an update never re-runs the installer. `env_precheck`,
  `install_app` and `env_postcheck` report no drift and have no update
  operation. Changed settings (images, artifacts) were dropped before they
  reached the installer anyway; every input is now locked (see "Updating a
  Deployment" in the README).
- Fixed: in airgapped mode the Install Task is hidden and arrived empty; it
  now runs `install`.
- Fixed: the install command was logged with the registry password, and the
  offline download with its password. The registry password was also passed
  unquoted.
- Changed: `script_url` defaults to a pinned installer commit instead of the
  installer's `main` branch.
- Changed: line endings are LF (they were CRLF; the fabric plugin stripped
  them before running the scripts, so nothing changes at run time).
- Changed: plugin imports moved to the entry file (fabric only; edge and
  utilities were unused); unused hidden inputs removed; every constraint has
  an error message; the port and debug inputs are validated; the version label
  is corrected. Lint: the remaining findings are the plain-text
  `swfs_password` input, left for the credentials change (secret inputs) that
  follows this release.

## 1.1.5.0

Release restructure and pinning supported plugins for DAP 2.0.0.1 / DDPC 4.2.0.0 -
untested (2026-11-01).

- On branch `ddpc-4.2.0.0-snapshot`, not on `main`: the 1.2.0.0 code for DAP
  2.0.0.1 with DDPC 4.2.0.0, not tested on that platform.
- Imports only the fabric-plugin, unchanged (no pin needed).
- Tags are now blueprint versions. Each has a GitHub release named after the DAP
  and DDPC versions it was tested on, with upload-ready zips.

## 1.0.0

Catalog revision 1.0.0, before this changelog.
