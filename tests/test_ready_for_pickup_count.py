"""Checks for normalized ready-for-pickup counts."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking"


def _load_helpers():
    # helpers.py imports only ``.const``: load it inside a stub package.
    pkg_name = "pst_ready_helpers_pkg"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(COMPONENT)]
        sys.modules[pkg_name] = pkg
        const = types.ModuleType(pkg_name + ".const")
        const.DOMAIN = "polish_shipment_tracking"
        sys.modules[pkg_name + ".const"] = const
    spec = importlib.util.spec_from_file_location(pkg_name + ".helpers", COMPONENT / "helpers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


count_ready_for_pickup = _load_helpers().count_ready_for_pickup


class ReadyForPickupCountTests(unittest.TestCase):
    def test_count_uses_normalized_pickup_status(self):
        parcels = [
            {"shipmentNumber": "ready", "status": "READY_TO_PICKUP"},
            {"shipmentNumber": "created", "status": "CONFIRMED"},
            {"shipmentNumber": "collected", "status": "COLLECTED_BY_CUSTOMER"},
        ]
        self.assertEqual(count_ready_for_pickup(parcels, "inpost"), 1)
        self.assertEqual(
            count_ready_for_pickup(
                [{"waybill": "dpd-1", "main_status": {"status": "READY_TO_PICK_UP"}}],
                "dpd",
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
