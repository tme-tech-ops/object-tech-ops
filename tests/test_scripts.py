"""Runs swfs_app.sh and env_postcheck.sh with stand-ins for ctx, sudo, docker,
findmnt, curl, df and the installer, so their paths can be checked without a VM.

Run from the repo root: python3 -m unittest discover -s tests
TEST_SHELL=bash runs the scripts in another shell than sh.
"""
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "tech-ops/scripts"

STUBS = {
    "ctx": r'''
        #!/bin/sh
        echo "$*" >> "$T/ctx.log"
        [ "$1" = "workflow-id" ] && echo "$WORKFLOW"
        [ "$1 $2" = "operation name" ] && echo "dell.interfaces.lifecycle.$OP"
        exit 0
    ''',
    # sudo: runs the command as this user. .install-state is there when $STATE is yes.
    "sudo": r'''
        #!/bin/sh
        while [ $# -gt 0 ]; do case "$1" in -E|-n) shift ;; *) break ;; esac; done
        [ "$1 $2 $3" = "test -f /opt/seaweedfs/.install-state" ] && { [ "$STATE" = yes ]; exit; }
        # The marker lives in the test folder.
        for a do
            shift
            case "$a" in /opt/seaweedfs/.object-tech-ops) a="$T/marker" ;; esac
            set -- "$@" "$a"
        done
        exec "$@"
    ''',
    "docker": r'''
        #!/bin/sh
        case "$1" in
            ps) [ "$MINI" = yes ] && echo seaweed-mini; exit 0 ;;
            image) case " $LOADED " in *" $3 "*) exit 0 ;; esac; exit 1 ;;
            info) echo /var/lib/docker; exit 0 ;;
            pull) echo "$3" >> "$T/pulls"; case " $NOPULL " in *" $3 "*) exit 1 ;; esac; exit 0 ;;
            inspect)
                case "$3" in *Config.Image*)
                    case "$4" in
                        seaweed-mini) cat "$T/live_swfs" 2>/dev/null || exit 1 ;;
                        seaweed-caddy) cat "$T/live_caddy" 2>/dev/null || exit 1 ;;
                        *) exit 1 ;;
                    esac
                    exit 0 ;;
                esac
                case "$4" in
                    seaweed-mount) [ "$MOUNT" = off ] && exit 1; [ "$MOUNT" = stopped ] && echo false || echo true ;;
                    seaweed-mini) [ "$MINI" = yes ] && echo true || echo false ;;
                    *) exit 1 ;;
                esac ;;
        esac
    ''',
    "findmnt": '#!/bin/sh\n[ "$MOUNT" = gone ] && exit 1\necho fuse.seaweedfs\n',
    "timeout": '#!/bin/sh\n[ "$MOUNT" = live ]\n',
    "sleep": '#!/bin/sh\necho x >> "$T/sleeps"\n',
    "df": '#!/bin/sh\necho "Filesystem 1024-blocks Used Available Capacity Mounted"\necho "/dev/x 1 1 ${FREE:-9999999} 1% /"\n',
    "curl": r'''
        #!/bin/sh
        echo "$*" >> "$T/curl.log"
        case "$*" in *"-K -"*) cat > /dev/null; printf 200 ;; *files.lab*) printf '%s' "${UPLOAD_CODE:-201}" ;; *http_code*) printf 401 ;; esac
    ''',
}
# The installer stand-in starts the images it's given, or fails when $INSTALL_FAILS is set.
INSTALLER = '''#!/bin/sh
SCRIPT_VERSION="%s"
echo "$*" >> "$T/installer.log"
[ -n "${INSTALL_FAILS:-}" ] && exit 1
printf '%%s' "${SWFS_IMAGE}" > "$T/live_swfs"
printf '%%s' "${CADDY_IMAGE}" > "$T/live_caddy"
exit 0
'''
PACKAGE = """# SeaweedFS Installer Save Archive
# Created: today
#
# Container images included:
chrislusf/seaweedfs:4.30
caddy:2.11.3

"""


class ScriptCase(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)
        (self.t / "bin").mkdir()
        (self.t / "home").mkdir()
        for name, body in STUBS.items():
            path = self.t / "bin" / name
            path.write_text(textwrap.dedent(body).lstrip())
            path.chmod(0o755)
        self.installer("1.5.0")

    def installer(self, version):
        path = self.t / "home/install-seaweedfs"
        path.write_text(INSTALLER % version)
        path.chmod(0o755)

    def package(self, text=PACKAGE):
        (self.t / "home/swfs-save-version.txt").write_text(text)

    def run_script(self, name, **values):
        script = self.t / name
        shutil.copy(SCRIPTS / name, script)
        env_file = self.t / f"env-{name}"
        env_file.write_text("export SWFS_PASSWORD='secret'\n")
        settings = {"PATH": f"{self.t / 'bin'}:{os.environ['PATH']}", "HOME": str(self.t / "home"), "T": str(self.t),
                    "WORKFLOW": "install", "OP": "create", "STATE": "no", "MINI": "no", "MOUNT": "live", "LOADED": "",
                    "RUN_ARG": "install", "OFFLINE_MODE": "False", "ENABLE_MONITORING": "False", "REG_URL": "",
                    "SWFS_IMAGE": "chrislusf/seaweedfs:4.54", "CADDY_IMAGE": "caddy:2.11.3",
                    "LOKI_IMAGE": "grafana/loki:3.4.2", "SWFS_USER": "admin", "SWFS_PASSWORD": "secret"}
        settings.update(values)
        done = subprocess.run([os.environ.get("TEST_SHELL", "sh"), str(script)], env=settings,
                              capture_output=True, text=True, timeout=60)
        self.assertFalse(env_file.exists(), "the env file must be deleted")
        return done.returncode

    def log(self, name):
        path = self.t / name
        return path.read_text() if path.exists() else ""


class InstallTests(ScriptCase):
    def install(self, **values):
        return self.run_script("swfs_app.sh", **values)

    def heal(self, **values):
        return self.install(**{"WORKFLOW": "heal", "STATE": "yes", "MINI": "yes", **values})

    def test_install(self):
        self.assertEqual(0, self.install())
        self.assertEqual("install\n", self.log("installer.log"))

    def test_running_seaweedfs_is_kept(self):
        for mount in ("live", "off"):
            with self.subTest(mount=mount):
                self.assertEqual(0, self.heal(MOUNT=mount))
                self.assertIn("keeping it and its S3 keys", self.log("ctx.log"))
                self.assertEqual("", self.log("installer.log"))
                self.assertEqual("", self.log("sleeps"))

    def test_dead_mount_runs_the_installer(self):
        for mount in ("dead", "stopped", "gone"):
            for version in ("1.4.1", "1.5.0"):
                with self.subTest(mount=mount, version=version):
                    self.setUp()
                    self.installer(version)
                    self.assertEqual(0, self.heal(MOUNT=mount))
                    self.assertEqual("install\n", self.log("installer.log"))

    def test_dead_mount_with_an_installer_that_cannot_repair_it(self):
        for version in ("1.0.0", "1.3.0", "1.4.0", ""):
            with self.subTest(version=version):
                self.setUp()
                self.installer(version)
                self.assertEqual(0, self.heal(MOUNT="dead"))
                self.assertIn("Restart the VM", self.log("ctx.log"))
                self.assertEqual("", self.log("installer.log"))

    def test_save_and_push_leave_a_dead_mount_alone(self):
        for task in ("save", "push"):
            with self.subTest(task=task):
                self.assertEqual(0, self.heal(MOUNT="dead", RUN_ARG=task))
                self.assertEqual("", self.log("installer.log"))

    def test_seaweedfs_down_runs_the_installer(self):
        self.assertEqual(0, self.heal(MINI="no"))
        self.assertEqual("install\n", self.log("installer.log"))

    def test_package_without_the_image_is_refused(self):
        self.package()
        self.assertEqual(1, self.install(OFFLINE_MODE="True"))
        self.assertIn("doesn't hold: chrislusf/seaweedfs:4.54. It holds: chrislusf/seaweedfs:4.30 caddy:2.11.3. Nothing",
                      self.log("ctx.log"))
        self.assertEqual("", self.log("installer.log"))

    def test_package_without_monitoring_is_refused(self):
        self.package()
        self.assertEqual(1, self.install(OFFLINE_MODE="True", SWFS_IMAGE="chrislusf/seaweedfs:4.30",
                                         ENABLE_MONITORING="True"))
        self.assertIn("doesn't hold: grafana/loki:3.4.2.", self.log("ctx.log"))

    def test_package_accepted(self):
        self.package()
        for values in ({"SWFS_IMAGE": "chrislusf/seaweedfs:4.30"}, {"LOADED": "chrislusf/seaweedfs:4.54"},
                       {"REG_URL": "reg.lab:443", "REG_USER": "u", "REG_PASS": "p"}):
            with self.subTest(**values):
                self.assertEqual(0, self.install(OFFLINE_MODE="True", **values), self.log("ctx.log"))

    def test_online_ignores_a_package_list(self):
        self.package()
        self.assertEqual(0, self.install())


class UpdateTests(ScriptCase):
    """install_app's update: runs only when update_logic.py found work."""

    def setUp(self):
        super().setUp()
        self.running("chrislusf/seaweedfs:4.54", "caddy:2.11.3")

    def running(self, swfs, caddy):
        (self.t / "live_swfs").write_text(swfs)
        (self.t / "live_caddy").write_text(caddy)

    def marker(self):
        """A marker for the installer that's there now: the last run used it."""
        import hashlib
        digest = hashlib.sha256((self.t / "home/install-seaweedfs").read_bytes()).hexdigest()
        (self.t / "marker").write_text(f"INSTALLER_SHA256={digest}\n")

    def update(self, **values):
        return self.run_script("swfs_app.sh", **{"WORKFLOW": "update", "OP": "update", "STATE": "yes",
                                                 "MINI": "yes", **values})

    def facts(self):
        lines = [line for line in self.log("ctx.log").splitlines() if line.startswith("instance runtime-properties swfs_facts")]
        return lines[-1] if lines else ""

    def test_nothing_to_do_but_record(self):
        self.assertEqual(0, self.update())
        self.assertEqual("", self.log("installer.log"))
        self.assertIn('"swfs_image": "chrislusf/seaweedfs:4.54"', self.facts())
        self.assertIn('"installer_version": "1.5.0"', self.facts())
        self.assertTrue((self.t / "marker").exists())

    def test_upgrade(self):
        self.marker()
        code = self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.58", CADDY_IMAGE="caddy:2.11.9")
        self.assertEqual(0, code, self.log("ctx.log"))
        self.assertEqual("chrislusf/seaweedfs:4.58\ncaddy:2.11.9\n", self.log("pulls"))
        self.assertEqual("install\n", self.log("installer.log"))
        self.assertIn("Upgrading SeaweedFS chrislusf/seaweedfs:4.54 -> chrislusf/seaweedfs:4.58, Caddy caddy:2.11.3 -> caddy:2.11.9",
                      self.log("ctx.log"))
        self.assertIn('"swfs_image": "chrislusf/seaweedfs:4.58", "caddy_image": "caddy:2.11.9"', self.facts())

    def test_only_the_changed_image_is_pulled(self):
        self.marker()
        self.assertEqual(0, self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.58"))
        self.assertEqual("chrislusf/seaweedfs:4.58\n", self.log("pulls"))

    def test_a_tag_that_cannot_be_pulled_changes_nothing(self):
        self.marker()
        self.assertEqual(1, self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.99", NOPULL="chrislusf/seaweedfs:4.99"))
        self.assertIn("Couldn't pull chrislusf/seaweedfs:4.99", self.log("ctx.log"))
        self.assertIn("Nothing was changed", self.log("ctx.log"))
        self.assertEqual("", self.log("installer.log"))

    def test_too_little_disk_changes_nothing(self):
        self.marker()
        self.assertEqual(1, self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.58", FREE="1048576"))
        self.assertIn("needs 2 GB free", self.log("ctx.log"))
        self.assertEqual("", self.log("pulls") + self.log("installer.log"))

    def test_an_old_installer_changes_nothing(self):
        for version in ("1.4.1", ""):
            with self.subTest(version=version):
                self.setUp()
                self.installer(version)
                self.assertEqual(1, self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.58"))
                self.assertIn("needs v1.5.0 or later", self.log("ctx.log"))
                self.assertEqual("", self.log("installer.log"))

    def test_seaweedfs_down_changes_nothing(self):
        self.assertEqual(1, self.update(MINI="no", SWFS_IMAGE="chrislusf/seaweedfs:4.58"))
        self.assertIn("SeaweedFS isn't running", self.log("ctx.log"))
        self.assertEqual("", self.log("installer.log"))

    def test_a_new_installer_runs_once(self):
        self.marker()
        self.installer("1.5.1")
        self.assertEqual(0, self.update())
        self.assertEqual("install\n", self.log("installer.log"))
        self.assertEqual("", self.log("pulls"))

    def test_installer_failure(self):
        self.marker()
        self.assertEqual(1, self.update(SWFS_IMAGE="chrislusf/seaweedfs:4.58", INSTALL_FAILS="1"))
        self.assertIn("run the same update again", self.log("ctx.log"))

    def test_registry_copy_counts_as_the_same_image(self):
        self.running("reg.lab:443/chrislusf/seaweedfs:4.54", "reg.lab:443/library/caddy:2.11.3")
        self.marker()
        self.assertEqual(0, self.update(REG_URL="reg.lab:443", REG_USER="u", REG_PASS="p"))
        self.assertEqual("", self.log("installer.log"))

    def test_registry_upgrade_pulls_nothing_itself(self):
        self.running("reg.lab:443/chrislusf/seaweedfs:4.54", "reg.lab:443/library/caddy:2.11.3")
        self.marker()
        self.assertEqual(0, self.update(REG_URL="reg.lab:443", REG_USER="u", REG_PASS="p", RUN_ARG="install push",
                                        SWFS_IMAGE="chrislusf/seaweedfs:4.58"), self.log("ctx.log"))
        self.assertEqual("", self.log("pulls"))
        self.assertEqual("install push -registry reg.lab:443 u p\n", self.log("installer.log"))

    def test_airgapped_package_must_hold_the_new_image(self):
        self.marker()
        self.package()
        self.assertEqual(1, self.update(OFFLINE_MODE="True", SWFS_IMAGE="chrislusf/seaweedfs:4.58"))
        self.assertIn("doesn't hold: chrislusf/seaweedfs:4.58", self.log("ctx.log"))
        self.assertEqual("", self.log("pulls") + self.log("installer.log"))

    def test_airgapped_upgrade(self):
        self.marker()
        self.package(PACKAGE.replace("4.30", "4.58"))
        self.assertEqual(0, self.update(OFFLINE_MODE="True", SWFS_IMAGE="chrislusf/seaweedfs:4.58"), self.log("ctx.log"))
        self.assertEqual("", self.log("pulls"))
        self.assertEqual("install\n", self.log("installer.log"))

    def test_save_deployment_has_nothing_to_update(self):
        self.assertEqual(0, self.update(RUN_ARG="save", SWFS_IMAGE="chrislusf/seaweedfs:4.58"))
        self.assertEqual("", self.log("installer.log"))

    def test_reinstall_after_a_failed_upgrade_fails_the_update(self):
        code = self.run_script("swfs_app.sh", WORKFLOW="update", OP="create", STATE="yes", MINI="yes",
                               SWFS_IMAGE="chrislusf/seaweedfs:4.58")
        self.assertEqual(1, code)
        self.assertIn("a reinstall keeps a running SeaweedFS as it is", self.log("ctx.log"))
        self.assertEqual("", self.log("installer.log"))

    def test_reinstall_during_an_update_with_the_same_images(self):
        code = self.run_script("swfs_app.sh", WORKFLOW="update", OP="create", STATE="yes", MINI="yes")
        self.assertEqual(0, code)
        self.assertIn("keeping it and its S3 keys", self.log("ctx.log"))
        self.assertIn("swfs_facts", self.log("ctx.log"))


class PostcheckTests(ScriptCase):
    def capability(self, name):
        key = f"instance runtime-properties capabilities.{name} "
        return [line[len(key):] for line in self.log("ctx.log").splitlines() if line.startswith(key)][-1]

    def test_only_save_publishes_and_uploads_the_package(self):
        upload = {"UPLOAD_OFFLINE_PACKAGE": "True", "UPLOAD_BASE_URL": "https://files.lab/up/",
                  "UPLOAD_OFFLINE_PACKAGE_USER": "u", "UPLOAD_OFFLINE_PACKAGE_PASSWORD": "p"}
        for task in ("install", "install push", "push", "save"):
            for settings in ({}, upload):
                with self.subTest(task=task, upload=bool(settings)):
                    self.setUp()
                    package = self.t / "home/swfs-save.tar.gz"
                    package.write_text("x")
                    self.assertEqual(0, self.run_script("env_postcheck.sh", RUN_ARG=task, **settings))
                    name = self.capability("offline_package_name")
                    if task != "save":
                        self.assertEqual("N/A", name)
                    else:
                        self.assertTrue(name.endswith("swfs-save.tar.gz"))
                    moved = task == "save" and bool(settings)
                    self.assertEqual(moved, not package.exists())
                    self.assertEqual(moved, "files.lab" in self.log("curl.log"))
                    self.assertEqual(str(moved).lower(), self.capability("offline_package_uploaded"))

    def test_upload_needs_a_2xx_answer(self):
        upload = {"UPLOAD_OFFLINE_PACKAGE": "True", "UPLOAD_BASE_URL": "https://files.lab/up/",
                  "UPLOAD_OFFLINE_PACKAGE_USER": "u", "UPLOAD_OFFLINE_PACKAGE_PASSWORD": "p"}
        for code in ("302", "401", "404", "000"):
            with self.subTest(code=code):
                self.setUp()
                (self.t / "home/swfs-save.tar.gz").write_text("x")
                self.assertNotEqual(0, self.run_script("env_postcheck.sh", RUN_ARG="save", UPLOAD_CODE=code, **upload))
                self.assertIn(f"answered HTTP {code}", self.log("ctx.log"))
                self.assertTrue((self.t / "home/swfs-save.tar.gz").exists())
        # Install again, with the server fixed: it uploads the same package.
        self.assertEqual(0, self.run_script("env_postcheck.sh", RUN_ARG="save", **upload))
        self.assertEqual("true", self.capability("offline_package_uploaded"))

    def test_credentials_published(self):
        self.run_script("env_postcheck.sh", MINI="yes")
        self.assertEqual('@"secret"', self.capability("swfs_password"))


if __name__ == "__main__":
    unittest.main()
