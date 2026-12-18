"""Tests for tech-ops/scripts/update_logic.py, without DAP.

Run from the repo root: python3 -m unittest discover -s tests
"""
import ast
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tech-ops/scripts/update_logic.py"
OLD_URL = "https://github.com/Chubtoad5/seaweedfs-installer/releases/download/v1.4.1/install-seaweedfs"


def load():
    """Everything in update_logic.py except the call to main()."""
    tree = ast.parse(SCRIPT.read_text())
    body = [node for node in tree.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call))]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), SCRIPT, "exec"), namespace)
    return namespace


L = load()


def inputs(**kwargs):
    values = {"swfs_image": "chrislusf/seaweedfs:4.54", "caddy_image": "caddy:2.11.3", "run_arg": "install",
              "offline_mode": False, "script_url": L["DEFAULT_SCRIPT_URL"], "swfs_password": "secret"}
    values.update(kwargs)
    return values


def facts(**kwargs):
    values = {"swfs_image": "chrislusf/seaweedfs:4.54", "caddy_image": "caddy:2.11.3", "installer_version": "1.5.0",
              "installer_url": L["DEFAULT_SCRIPT_URL"], "offline_mode": False}
    values.update(kwargs)
    return values


class Helpers(unittest.TestCase):
    def test_bare(self):
        for ref, want in (("reg.lab:443/library/caddy:2.11.3", "caddy:2.11.3"),
                          ("reg.lab:443/chrislusf/seaweedfs:4.54", "chrislusf/seaweedfs:4.54"),
                          ("docker.io/chrislusf/seaweedfs:4.54", "chrislusf/seaweedfs:4.54"),
                          ("localhost/caddy:2", "caddy:2"), ("chrislusf/seaweedfs:4.54", "chrislusf/seaweedfs:4.54"),
                          ("caddy:2.11.3", "caddy:2.11.3")):
            self.assertEqual(want, L["bare"](ref))

    def test_tag_and_version(self):
        self.assertEqual((4, 58), L["version"](L["tag"]("chrislusf/seaweedfs:4.58")))
        self.assertEqual((2, 11, 9), L["version"](L["tag"]("reg.lab:443/library/caddy:2.11.9")))
        self.assertIsNone(L["version"](L["tag"]("chrislusf/seaweedfs:latest")))
        self.assertIsNone(L["version"](L["tag"]("chrislusf/seaweedfs")))
        self.assertIsNone(L["version"](L["tag"]("chrislusf/seaweedfs@sha256:abc")))
        self.assertLess(L["version"]("4.9"), L["version"]("4.58"))


class Refusals(unittest.TestCase):
    def refused(self, want, old=None, recorded="default"):
        return L["refusals"](want, old or inputs(), facts() if recorded == "default" else recorded)

    def test_nothing_changes(self):
        self.assertEqual([], self.refused(inputs()))

    def test_upgrades_pass(self):
        self.assertEqual([], self.refused(inputs(swfs_image="chrislusf/seaweedfs:4.58", caddy_image="caddy:2.11.9")))

    def test_lower_versions(self):
        for name, image, product in (("swfs_image", "chrislusf/seaweedfs:4.30", "SeaweedFS 4.54 is running"),
                                     ("caddy_image", "caddy:2.11.2", "Caddy 2.11.3 is running")):
            with self.subTest(name=name):
                reasons = self.refused(inputs(**{name: image}))
                self.assertEqual(1, len(reasons))
                self.assertIn(product, reasons[0])
                self.assertIn("older", reasons[0])

    def test_running_version_comes_from_the_record(self):
        # The stored input says 4.58 (a failed update keeps it), the VM runs 4.54: 4.54 is no downgrade.
        reasons = self.refused(inputs(), old=inputs(swfs_image="chrislusf/seaweedfs:4.58"))
        self.assertEqual([], reasons)

    def test_without_a_record_the_stored_input_counts(self):
        self.assertIn("older", self.refused(inputs(swfs_image="chrislusf/seaweedfs:4.30"), recorded=None)[0])

    def test_tag_that_is_not_a_version(self):
        for image in ("chrislusf/seaweedfs:latest", "chrislusf/seaweedfs", "chrislusf/seaweedfs@sha256:abc"):
            with self.subTest(image=image):
                self.assertIn("has no version tag", self.refused(inputs(swfs_image=image))[0])

    def test_running_latest_can_move_to_a_version(self):
        self.assertEqual([], self.refused(inputs(swfs_image="chrislusf/seaweedfs:4.58"),
                                          recorded=facts(swfs_image="chrislusf/seaweedfs:latest")))

    def test_registry_copy_is_the_same_image(self):
        self.assertEqual([], self.refused(inputs(), recorded=facts(swfs_image="reg.lab:443/chrislusf/seaweedfs:4.54",
                                                                   caddy_image="reg.lab:443/library/caddy:2.11.3")))

    def test_save_and_push_deployments(self):
        for task in ("save", "push"):
            with self.subTest(task=task):
                old = inputs(run_arg=task)
                reasons = L["refusals"](inputs(run_arg=task, swfs_image="chrislusf/seaweedfs:4.58"), old, None)
                self.assertIn("didn't install SeaweedFS", reasons[0])
                self.assertEqual([], L["refusals"](inputs(run_arg=task), old, None))

    def test_upgrade_with_an_old_recorded_installer(self):
        reasons = self.refused(inputs(swfs_image="chrislusf/seaweedfs:4.58"), recorded=facts(installer_version="1.4.1"))
        self.assertIn("needs SeaweedFS installer v1.5.0", reasons[0])

    def test_upgrade_with_the_default_script_url_in_the_same_update(self):
        recorded = facts(installer_version="1.4.1", installer_url=OLD_URL)
        self.assertEqual([], self.refused(inputs(swfs_image="chrislusf/seaweedfs:4.58"),
                                          old=inputs(script_url=OLD_URL), recorded=recorded))

    def test_script_url_to_an_older_installer(self):
        reasons = self.refused(inputs(script_url=OLD_URL))
        self.assertIn("an update runs only v1.5.0 or later", reasons[0])

    def test_airgapped_leaves_the_installer_to_the_vm(self):
        recorded = facts(installer_version="1.4.1", installer_url="", offline_mode=True)
        self.assertEqual([], self.refused(inputs(offline_mode=True, swfs_image="chrislusf/seaweedfs:4.58"),
                                          old=inputs(offline_mode=True), recorded=recorded))


class Drift(unittest.TestCase):
    def test_nothing(self):
        self.assertEqual({}, L["install_drift"](inputs(), inputs(), facts()))
        self.assertEqual({}, L["precheck_drift"](inputs(), inputs(), facts()))

    def test_no_record(self):
        self.assertEqual(["state"], list(L["install_drift"](inputs(), inputs(), None)))

    def test_no_record_and_an_upgrade(self):
        found = L["install_drift"](inputs(swfs_image="chrislusf/seaweedfs:4.58"), inputs(), None)
        self.assertEqual({"state", "swfs_image"}, set(found))

    def test_upgrade(self):
        found = L["install_drift"](inputs(caddy_image="caddy:2.11.9"), inputs(), facts())
        self.assertEqual({"caddy_image": "caddy:2.11.3 -> caddy:2.11.9"}, found)

    def test_refused_change_is_no_drift(self):
        for want in (inputs(swfs_image="chrislusf/seaweedfs:4.30"), inputs(swfs_image="chrislusf/seaweedfs:latest")):
            self.assertEqual({}, L["install_drift"](want, inputs(), facts()))
            self.assertEqual({}, L["precheck_drift"](want, inputs(), facts()))

    def test_new_installer(self):
        url = L["DEFAULT_SCRIPT_URL"].replace("v1.5.0", "v1.5.1")
        self.assertEqual(["installer"], list(L["install_drift"](inputs(script_url=url), inputs(), facts())))
        self.assertEqual(["script_url"], list(L["precheck_drift"](inputs(script_url=url), inputs(), facts())))

    def test_airgapped_upgrade_downloads_the_package(self):
        want = inputs(offline_mode=True, swfs_image="chrislusf/seaweedfs:4.58")
        old = inputs(offline_mode=True)
        self.assertEqual(["offline_package"], list(L["precheck_drift"](want, old, facts(offline_mode=True))))
        self.assertEqual({}, L["precheck_drift"](old, old, facts(offline_mode=True)))

    def test_save_deployment_never_drifts(self):
        old = inputs(run_arg="save")
        self.assertEqual({}, L["install_drift"](inputs(run_arg="save"), old, None))
        self.assertEqual({}, L["precheck_drift"](inputs(run_arg="save"), old, None))

    def test_warning_names_the_upgrade(self):
        said = L["warnings"](inputs(swfs_image="chrislusf/seaweedfs:4.58"), inputs(), facts())
        self.assertIn("Upgrading chrislusf/seaweedfs:4.54 -> chrislusf/seaweedfs:4.58", said[0])
        self.assertEqual([], L["warnings"](inputs(), inputs(), facts()))


class Postupdate(unittest.TestCase):
    def test_as_requested(self):
        self.assertEqual([], L["postupdate_problems"](inputs(), inputs(), facts()))

    def test_registry_copy(self):
        self.assertEqual([], L["postupdate_problems"](inputs(), inputs(), facts(caddy_image="reg.lab:443/library/caddy:2.11.3")))

    def test_old_image_still_runs(self):
        problems = L["postupdate_problems"](inputs(swfs_image="chrislusf/seaweedfs:4.58"), inputs(), facts())
        self.assertIn("SeaweedFS runs chrislusf/seaweedfs:4.54, not chrislusf/seaweedfs:4.58.", problems[0])

    def test_no_record(self):
        self.assertIn("didn't record", L["postupdate_problems"](inputs(), inputs(), None)[0])


class Blueprint(unittest.TestCase):
    def test_wiring(self):
        nodes = yaml.safe_load((ROOT / "tech-ops/definitions.yaml").read_text())["node_templates"]
        for name in ("update_checks", "env_precheck", "install_app", "env_postcheck"):
            with self.subTest(node=name):
                ops = nodes[name]["interfaces"]["dell.interfaces.lifecycle"]
                self.assertEqual("tech-ops/scripts/update_logic.py", ops["check_drift"]["implementation"])
                self.assertIn("update", ops)
        ops = nodes["install_app"]["interfaces"]["dell.interfaces.lifecycle"]
        self.assertEqual("tech-ops/scripts/update_logic.py", ops["postupdate"]["implementation"])
        self.assertEqual(ops["create"], ops["update"])

    def test_only_these_inputs_can_change(self):
        found = yaml.safe_load((ROOT / "tech-ops/inputs.yaml").read_text())["inputs"]
        updatable = sorted(name for name, spec in found.items() if spec.get("allow_update", True))
        self.assertEqual(["caddy_image", "offline_binary_secret", "script_url", "swfs_image"], updatable)

    def test_defaults_are_versions(self):
        found = yaml.safe_load((ROOT / "tech-ops/inputs.yaml").read_text())["inputs"]
        self.assertTrue(L["version"](L["tag"](found["swfs_image"]["default"])))
        self.assertTrue(L["version"](L["tag"](found["caddy_image"]["default"])))
        self.assertEqual(L["DEFAULT_SCRIPT_URL"], found["script_url"]["default"])


if __name__ == "__main__":
    unittest.main()
