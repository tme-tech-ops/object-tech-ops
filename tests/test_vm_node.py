"""vm_node.py: which Endpoint the proxy uses, with the platform's services faked,
and that every node that connects to the VM looks it up first.

Run from the repo root: python3 -m unittest discover -s tests
"""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tech-ops/scripts/vm_node.py"
ENDPOINTS = {"TAG1": "id-1", "TAG2": "id-2"}


def vm(tag, state="running", ref="vm_ref1"):
    return {"state": state, "extra": {"ece_ref_name": ref, "parent_id": tag}}


def run(stored="id-1", vms=(), compute_down=False, inventory_down=False):
    """Runs the script; returns (the target it stored, the log)."""
    log = []
    ctx = mock.Mock()
    ctx.instance.runtime_properties = {"proxy_target_id": "id-from-an-earlier-run"}
    ctx.logger.info.side_effect = ctx.logger.warning.side_effect = log.append

    def get(url, timeout):
        if ("/compute/" in url and compute_down) or ("/endpoints" in url and inventory_down):
            raise requests.ConnectionError("down")
        response = mock.Mock()
        if "/compute/" in url:
            response.json.return_value = {"results": list(vms)}
        else:
            tag = url.split("external_id=")[1].split("&")[0]
            response.json.return_value = [{"id": ENDPOINTS[tag]}] if tag in ENDPOINTS else []
        return response

    modules = {"dell": types.SimpleNamespace(ctx=ctx),
               "dell.state": types.SimpleNamespace(ctx_parameters={"vm_ref": "vm_ref1", "stored_target_id": stored})}
    with mock.patch.dict(sys.modules, modules), mock.patch("requests.get", get), mock.patch("time.sleep"):
        exec(compile(SCRIPT.read_text(), SCRIPT, "exec"), {"__name__": "__main__"})
    return ctx.instance.runtime_properties["proxy_target_id"], "\n".join(log)


class LookupTests(unittest.TestCase):
    def test_moved(self):
        target, log = run(vms=[vm("TAG2")])
        self.assertEqual("id-2", target)
        self.assertIn("it has moved", log)

    def test_not_moved(self):
        target, log = run(vms=[vm("TAG1")])
        self.assertEqual("id-1", target)
        self.assertNotIn("moved", log)

    def test_prefers_the_running_record_and_ignores_other_vms(self):
        target, _ = run(vms=[vm("TAG9", ref="vm_ref10"), vm("TAG1", state="stopped"), vm("TAG2")])
        self.assertEqual("id-2", target)

    def test_uses_the_stored_node_when_the_lookup_fails(self):
        for failure in ({"compute_down": True}, {"vms": []}, {"vms": [vm(None)]},
                        {"vms": [vm("TAG2")], "inventory_down": True}, {"vms": [vm("TAG9")]}):
            with self.subTest(**failure):
                target, log = run(**failure)
                self.assertEqual("id-1", target)
                self.assertIn("Using the one stored", log)


class BlueprintTests(unittest.TestCase):
    before = {"create": "precreate", "start": "precreate", "update": "preupdate", "stop": "prestop"}

    def test_every_connection_is_looked_up_first(self):
        nodes = yaml.safe_load((ROOT / "tech-ops/definitions.yaml").read_text())["node_templates"]
        checked = 0
        for name, node in nodes.items():
            ops = node["interfaces"]["dell.interfaces.lifecycle"]
            for op, body in ops.items():
                if body["implementation"].startswith("fabric."):
                    with self.subTest(node=name, op=op):
                        self.assertEqual({"get_attribute": ["SELF", "proxy_target_id"]},
                                         body["inputs"]["proxy_settings"]["target_id"])
                        self.assertEqual("tech-ops/scripts/vm_node.py", ops[self.before[op]]["implementation"])
                    checked += 1
        # vm_info start and update; create and update of env_precheck, install_app and env_postcheck; install_app stop
        self.assertEqual(9, checked)


if __name__ == "__main__":
    unittest.main()
