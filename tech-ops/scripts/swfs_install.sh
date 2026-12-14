#!/bin/sh
# create for install_app: runs ~/install-seaweedfs for the Install Task, with
# the deployment's settings in the environment.
#
# Outside the install workflow (a reinstall during an update, a reinstall list,
# Heal) an installed, running SeaweedFS is kept as it is. On a VM that 1.2.0.0
# installed, ~/install-seaweedfs is installer v1.0.0, and a re-run would issue
# new random S3 keys and lock out S3 clients. v1.1.0 and later keep the keys,
# and v1.3.0 leaves Samba and NFS running when a run changes nothing.
# One exception: when the mount behind SMB and NFS is dead, a deployment that
# installed SeaweedFS runs installer v1.4.1 or later again: it repairs the mount
# and keeps the S3 keys.
#
# Installer v1.4.0 passes any SWFS_PASSWORD whole. An older installer on the VM
# (an airgapped package saved before v1.4.0, or a copy another deployment left)
# still changes some characters on their way to the Admin UI, Grafana and the
# compose files, so the password is checked against that installer's version.
set -u
# The fabric plugin leaves the settings in an env file on the VM. It holds passwords.
rm -f "$(dirname "$0")/env-$(basename "$0")"

log() { ctx logger info "$1"; }
warn() { ctx logger warning "$1"; }
fail() { ctx logger error "$1"; exit 1; }
# at_least <version> <minimum>: true when the dotted version is at least the minimum.
at_least() {
    [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" = "$2" ]
}

# mount_live: SMB and NFS are off (no seaweed-mount container), or their mount answers.
mount_live() {
    running=$(sudo docker inspect --format '{{.State.Running}}' seaweed-mount 2>/dev/null) || return 0
    [ "$running" = "true" ] && findmnt -n -o FSTYPE /mnt/seaweed 2>/dev/null | grep -q '^fuse' \
        && sudo timeout 10 stat -f /mnt/seaweed >/dev/null 2>&1
}
# mount_dead: still not live after a minute. It can take that long after the VM starts.
mount_dead() {
    n=0
    while [ "$n" -lt 6 ]; do
        mount_live && return 1
        n=$((n + 1))
        sleep 10
    done
    ! mount_live
}

workflow="$(ctx workflow-id 2>/dev/null || echo unknown)"
task="${RUN_ARG:-install}"
installer=$(sed -n 's/^SCRIPT_VERSION=//p' ~/install-seaweedfs 2>/dev/null | tr -d '"' | head -n 1)

if [ "${workflow}" != "install" ] && sudo test -f /opt/seaweedfs/.install-state \
        && sudo docker ps --format '{{.Names}}' 2>/dev/null | grep -qx seaweed-mini; then
    if [ "$task" = "save" ] || [ "$task" = "push" ] || ! mount_dead; then
        log "SeaweedFS is installed and running: keeping it and its S3 keys (${workflow} workflow)."
        exit 0
    fi
    if ! at_least "$installer" 1.4.1; then
        warn "SeaweedFS is running, but the mount behind SMB and NFS is dead. Installer ${installer:-(unknown version)} on this VM can't repair it (v1.4.1 and later can), so SeaweedFS stays as it is. Restart the VM to bring SMB and NFS back."
        exit 0
    fi
    log "SeaweedFS is running, but the mount behind SMB and NFS is dead: running the installer, which repairs it and keeps the S3 keys."
fi

case "$task" in
    install) set -- install ;;
    "install push") set -- install push ;;
    save) set -- save ;;
    push) set -- push ;;
    *) fail "Unknown Install Task '${task}'." ;;
esac

# The installer refuses -registry with save. install and install push use the
# registry for the images; push needs it.
reg_url="${REG_URL:-}"
[ "$reg_url" = "None" ] && reg_url=""
shown="$*"
if [ -n "$reg_url" ] && [ "$task" != "save" ]; then
    [ -n "${REG_USER:-}" ] && [ -n "${REG_PASS:-}" ] \
        || fail "Registry URL is set, but the Registry Authentication Secret gave no username or password."
    set -- "$@" -registry "$reg_url" "$REG_USER" "$REG_PASS"
    shown="${shown} -registry ${reg_url} ${REG_USER} ****"
elif [ -n "$reg_url" ]; then
    log "Install Task save doesn't use the registry: Registry URL is ignored."
fi
case "$task" in
    push|"install push")
        [ -n "$reg_url" ] || fail "Install Task '${task}' needs Registry URL and the Registry Authentication Secret."
        ;;
esac

# Online, ignore a swfs-save-version.txt that an earlier save left in the home
# directory: it would switch the installer to the offline package. push keeps
# the installer's detection, so it pushes a save bundle's images when one is there.
offline_mode=$(printf '%s' "${OFFLINE_MODE:-false}" | tr '[:upper:]' '[:lower:]')
if [ "$offline_mode" != "true" ] && [ "$task" != "push" ]; then
    SWFS_FORCE_ONLINE=true
    export SWFS_FORCE_ONLINE
fi

cd ~ || fail "No home directory."
[ -x ./install-seaweedfs ] || fail "~/install-seaweedfs is missing: env_precheck didn't put it there."

# Airgapped without a registry, the images can only come from the offline package.
# Its list is checked first: the installer doesn't compare, and would stop half-way.
if [ "$offline_mode" = "true" ] && [ "$task" = "install" ] && [ -z "$reg_url" ] && [ -f swfs-save-version.txt ]; then
    set_images="${SWFS_IMAGE:-} ${CADDY_IMAGE:-}"
    if [ "$(printf '%s' "${ENABLE_MONITORING:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; then
        set_images="${set_images} ${LOKI_IMAGE:-} ${GRAFANA_IMAGE:-} ${PROMETHEUS_EXT_IMAGE:-}"
    fi
    missing=""
    for image in $set_images; do
        grep -Fxq "$image" swfs-save-version.txt || sudo docker image inspect "$image" >/dev/null 2>&1 \
            || missing="${missing} ${image}"
    done
    if [ -n "$missing" ]; then
        held=$(grep -v '^#' swfs-save-version.txt | grep . | tr '\n' ' ')
        fail "The offline package doesn't hold:${missing}. It holds: ${held% }. Nothing was installed. Save a new package with these settings, or enter the package's images in the form."
    fi
fi

if ! at_least "$installer" 1.4.0; then
    case "${SWFS_PASSWORD:-}" in
        *[\$\"\\\#[:space:]*?[]*|*:)
            fail "The SeaweedFS Password has \$, a double quote, a backslash, #, a space, *, ?, [ or a colon at the end, which installer ${installer:-(unknown version)} changes on its way to the Admin UI or Grafana. Installer v1.4.0 and later take them: save the airgapped package with it, or use a password without them." ;;
    esac
fi
log "Running: install-seaweedfs ${shown}"
sudo -E ./install-seaweedfs "$@"
