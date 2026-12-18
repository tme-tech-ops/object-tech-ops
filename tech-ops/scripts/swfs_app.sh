#!/bin/sh
# create and update for install_app.
#
# create runs ~/install-seaweedfs for the Install Task, with the deployment's
# settings in the environment, and records what runs in the swfs_facts runtime
# property, which the update logic (update_logic.py, on the orchestrator)
# compares with each update.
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
# update runs only when update_logic.py found work: a new SeaweedFS or Caddy
# image, a new installer, or no recorded state yet. In this order, it:
#   1. checks, changing nothing: SeaweedFS runs, and the installer is v1.5.0 or
#      later;
#   2. when an image changes, checks the disk, and that the new images can be
#      had: pulled online, or in the offline package airgapped;
#   3. re-runs the installer with every setting, which keeps the S3 keys, data,
#      CA and password, and recreates the containers whose image changed;
#   4. checks that both containers run the requested images, and records the
#      state again.
# When nothing but the record is missing, it only records the state.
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
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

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

# bare <image>: without a registry host or Docker Hub's library/. In registry
# mode the containers run the registry's copy of the form's image
# (reg.lab:5000/library/caddy:2.11.9 for caddy:2.11.9). update_logic.py has the same.
bare() {
    ref=$1
    case "$ref" in
        */*)
            first=${ref%%/*}
            case "$first" in *.*|*:*|localhost) ref=${ref#*/} ;; esac ;;
    esac
    printf '%s' "${ref#library/}"
}
live_image() { sudo docker inspect -f '{{.Config.Image}}' "$1" 2>/dev/null; }
# json_text: a value for a JSON string. Image references and URLs carry no control characters.
json_text() { printf '%s' "$1" | sed 's/[\\"]/\\&/g'; }

workflow="$(ctx workflow-id 2>/dev/null || echo unknown)"
op=$(ctx operation name 2>/dev/null); op=${op##*.}
task="${RUN_ARG:-install}"
installer_version() { sed -n 's/^SCRIPT_VERSION=//p' ~/install-seaweedfs 2>/dev/null | tr -d '"' | head -n 1; }
installer=$(installer_version)
offline_mode=$(lower "${OFFLINE_MODE:-false}")
reg_url="${REG_URL:-}"
[ "$reg_url" = "None" ] && reg_url=""
# The checksum of the installer install_app last ran, so an update knows when
# Script URL brought a new one.
marker=/opt/seaweedfs/.object-tech-ops

installer_sum() { sha256sum ~/install-seaweedfs 2>/dev/null | awk '{ print $1 }'; }

# record_facts: what runs, for update_logic.py. Only for a deployment that installed SeaweedFS.
record_facts() {
    url=""
    [ "$offline_mode" = "true" ] || url="${SCRIPT_URL:-}"
    [ "$url" = "None" ] && url=""
    facts=$(printf '{"swfs_image": "%s", "caddy_image": "%s", "installer_version": "%s", "installer_url": "%s", "offline_mode": %s}' \
        "$(json_text "$(live_image seaweed-mini)")" "$(json_text "$(live_image seaweed-caddy)")" \
        "$(json_text "$(installer_version)")" "$(json_text "$url")" \
        "$([ "$offline_mode" = "true" ] && echo true || echo false)")
    ctx instance runtime-properties swfs_facts "@${facts}"
}

write_marker() {
    printf 'INSTALLER_SHA256=%s\n' "$(installer_sum)" | sudo tee "$marker" >/dev/null && sudo chmod 600 "$marker"
}

# check_package: airgapped without a registry, the images can only come from the
# offline package. Its list is checked first: the installer doesn't compare, and
# would stop half-way.
check_package() {
    { [ "$offline_mode" = "true" ] && [ "$task" = "install" ] && [ -z "$reg_url" ] && [ -f ~/swfs-save-version.txt ]; } \
        || return 0
    set_images="${SWFS_IMAGE:-} ${CADDY_IMAGE:-}"
    if [ "$(lower "${ENABLE_MONITORING:-false}")" = "true" ]; then
        set_images="${set_images} ${LOKI_IMAGE:-} ${GRAFANA_IMAGE:-} ${PROMETHEUS_EXT_IMAGE:-}"
    fi
    missing=""
    for image in $set_images; do
        grep -Fxq "$image" ~/swfs-save-version.txt || sudo docker image inspect "$image" >/dev/null 2>&1 \
            || missing="${missing} ${image}"
    done
    if [ -n "$missing" ]; then
        held=$(grep -v '^#' ~/swfs-save-version.txt | grep . | tr '\n' ' ')
        fail "The offline package doesn't hold:${missing}. It holds: ${held% }. Nothing was changed. Save a new package with these settings, or enter the package's images in the form."
    fi
}

# run_installer: the Install Task with every setting, as on install.
run_installer() {
    case "$task" in
        install) set -- install ;;
        "install push") set -- install push ;;
        save) set -- save ;;
        push) set -- push ;;
        *) fail "Unknown Install Task '${task}'." ;;
    esac

    # The installer refuses -registry with save. install and install push use the
    # registry for the images; push needs it.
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
    if [ "$offline_mode" != "true" ] && [ "$task" != "push" ]; then
        SWFS_FORCE_ONLINE=true
        export SWFS_FORCE_ONLINE
    fi

    cd ~ || fail "No home directory."
    [ -x ./install-seaweedfs ] || fail "~/install-seaweedfs is missing: env_precheck didn't put it there."

    check_package

    if ! at_least "$installer" 1.4.0; then
        case "${SWFS_PASSWORD:-}" in
            *[\$\"\\\#[:space:]*?[]*|*:)
                fail "The SeaweedFS Password has \$, a double quote, a backslash, #, a space, *, ?, [ or a colon at the end, which installer ${installer:-(unknown version)} changes on its way to the Admin UI or Grafana. Installer v1.4.0 and later take them: save the airgapped package with it, or use a password without them." ;;
        esac
    fi
    log "Running: install-seaweedfs ${shown}"
    sudo -E ./install-seaweedfs "$@"
}

installs() { [ "$task" = "install" ] || [ "$task" = "install push" ]; }

# ---------------------------------------------------------------- create
if [ "$op" != "update" ]; then
    if [ "${workflow}" != "install" ] && sudo test -f /opt/seaweedfs/.install-state \
            && sudo docker ps --format '{{.Names}}' 2>/dev/null | grep -qx seaweed-mini; then
        if [ "$task" = "save" ] || [ "$task" = "push" ] || ! mount_dead; then
            log "SeaweedFS is installed and running: keeping it and its S3 keys (${workflow} workflow)."
            # A reinstall after a failed upgrade ("Run automatic reinstall") lands here. Keeping
            # SeaweedFS is right, but reporting success would end the update as done on the old image.
            if [ "$workflow" = "update" ] && installs; then
                have=$(bare "$(live_image seaweed-mini)"); want=$(bare "${SWFS_IMAGE:-}")
                have_c=$(bare "$(live_image seaweed-caddy)"); want_c=$(bare "${CADDY_IMAGE:-}")
                if [ "$have" != "$want" ] || [ "$have_c" != "$want_c" ]; then
                    record_facts || true
                    fail "The update asks for ${want} and ${want_c}, and SeaweedFS still runs ${have} and ${have_c}: a reinstall keeps a running SeaweedFS as it is and doesn't upgrade it. Nothing was changed. Run the same update again once the cause above is fixed."
                fi
            fi
            if installs; then
                record_facts || warn "SeaweedFS runs, but its state couldn't be recorded. The next update records it."
            fi
            exit 0
        fi
        if ! at_least "$installer" 1.4.1; then
            warn "SeaweedFS is running, but the mount behind SMB and NFS is dead. Installer ${installer:-(unknown version)} on this VM can't repair it (v1.4.1 and later can), so SeaweedFS stays as it is. Restart the VM to bring SMB and NFS back."
            exit 0
        fi
        log "SeaweedFS is running, but the mount behind SMB and NFS is dead: running the installer, which repairs it and keeps the S3 keys."
    fi
    run_installer || fail "install-seaweedfs failed. Its output is above."
    if installs; then
        write_marker || warn "Couldn't write ${marker}."
        record_facts || warn "SeaweedFS is installed, but its state couldn't be recorded. The next update records it."
    fi
    exit 0
fi

# ---------------------------------------------------------------- update
if ! installs; then
    log "Install Task ${task}: there's no SeaweedFS to update."
    exit 0
fi

# 1. Checks. Nothing has changed if one of them stops the update.
live_swfs=$(live_image seaweed-mini) || live_swfs=""
live_caddy=$(live_image seaweed-caddy) || live_caddy=""
if ! sudo docker ps --format '{{.Names}}' 2>/dev/null | grep -qx seaweed-mini || [ -z "$live_caddy" ]; then
    fail "SeaweedFS isn't running (seaweed-mini or seaweed-caddy is missing or stopped). Nothing was changed. A Heal with Force reinstall runs the installer and can repair it."
fi
at_least "$installer" 1.5.0 \
    || fail "This update would run SeaweedFS installer ${installer:-(unknown version)}, and an update needs v1.5.0 or later. Nothing was changed. Online, set Script URL to the installer release this blueprint version names as its default. Airgapped, save a new offline package with this blueprint version."

want_swfs=$(bare "${SWFS_IMAGE:-}")
want_caddy=$(bare "${CADDY_IMAGE:-}")
have_swfs=$(bare "$live_swfs")
have_caddy=$(bare "$live_caddy")
changes=""
[ "$want_swfs" = "$have_swfs" ] || changes="${changes}, SeaweedFS ${have_swfs} -> ${want_swfs}"
[ "$want_caddy" = "$have_caddy" ] || changes="${changes}, Caddy ${have_caddy} -> ${want_caddy}"
changes=${changes#, }
new_installer=false
if sudo test -f "$marker"; then
    [ "$(sudo sed -n 's/^INSTALLER_SHA256=//p' "$marker")" = "$(installer_sum)" ] || new_installer=true
fi

if [ -z "$changes" ] && [ "$new_installer" = false ]; then
    sudo test -f "$marker" || write_marker || fail "Couldn't write ${marker}."
    record_facts || fail "Couldn't record SeaweedFS's state."
    log "SeaweedFS runs ${have_swfs} and Caddy ${have_caddy}, as requested: the state is recorded, nothing else changed."
    exit 0
fi

# 2. Before an image change: room, and the new images.
if [ -n "$changes" ]; then
    docker_root=$(sudo docker info -f '{{.DockerRootDir}}' 2>/dev/null) || docker_root=/var/lib/docker
    free=$(df -Pk "$docker_root" 2>/dev/null | awk 'NR == 2 { print $4 }')
    case "$free" in ''|*[!0-9]*) free=0 ;; esac
    [ "$free" -ge 2097152 ] \
        || fail "Changing an image needs 2 GB free on ${docker_root}, and $((free / 1048576)) GB is free. Nothing was changed."
    if [ -n "$reg_url" ]; then
        log "The new images come from the registry ${reg_url}. With Install Task install, push them there first; install push pushes them itself."
    elif [ "$offline_mode" = "true" ]; then
        check_package
    else
        for image in "$SWFS_IMAGE" "$CADDY_IMAGE"; do
            b=$(bare "$image")
            if [ "$b" = "$have_swfs" ] || [ "$b" = "$have_caddy" ]; then
                continue
            fi
            log "Pulling ${image} before anything changes."
            sudo docker pull -q "$image" >/dev/null 2>&1 \
                || fail "Couldn't pull ${image}: check that the tag exists and that the VM reaches its registry. Nothing was changed."
        done
    fi
    log "Upgrading ${changes}. S3, the Filer, SMB and NFS pause while the containers restart. The old images stay on the VM for a rollback (README, Going back)."
else
    log "Script URL brought a new installer: running it with the deployment's settings."
fi

# 3. Every setting. The installer changes only what differs.
run_installer || fail "install-seaweedfs failed. Its output is above. The deployment still asks for ${want_swfs} and ${want_caddy}: run the same update again once the cause is fixed."

# 4. The state after the update.
write_marker || warn "Couldn't write ${marker}."
record_facts || fail "SeaweedFS was updated, but its state couldn't be recorded."
now_swfs=$(bare "$(live_image seaweed-mini)")
now_caddy=$(bare "$(live_image seaweed-caddy)")
[ "$now_swfs" = "$want_swfs" ] || fail "seaweed-mini runs ${now_swfs:-nothing} after the update, not ${want_swfs}."
[ "$now_caddy" = "$want_caddy" ] || fail "seaweed-caddy runs ${now_caddy:-nothing} after the update, not ${want_caddy}."
if ! mount_live && mount_dead; then
    fail "SeaweedFS ${now_swfs} runs, but the mount behind SMB and NFS is dead. A Heal with Force reinstall runs the installer again, which repairs it."
fi
log "SeaweedFS ${now_swfs} and Caddy ${now_caddy} are running with the deployment's settings."
