"""DHL status classification.

A parcel sitting ready for collection at a DHL POP point must read
``waiting_for_pickup`` — not ``exception``.

Runs without Home Assistant installed: ``helpers.py`` only imports ``const``
(pure stdlib), so it is loaded directly with a stub ``const`` module.
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking"


def _load_helpers():
    pkg_name = "pst_helpers_pkg"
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


# Live DHL payload shape for a parcel waiting at a DHL POP (Żabka): the coarse
# TT code is TT_OWL while the fine-grained timeline label says DeliveredToPoint.
READY_AT_POP = {
    "status": "TT_OWL",
    "internalStatus": "DRPDSP",
    "step": "Paczka czeka na odbiór",
    "menuTimelineLabel": {"status": "DeliveredToPoint", "label": "ShouldBeReceivedBy"},
    "timelineStep": "Delivery",
    "packageType": "DeliveryPoint",
    "dhlPointInfo": {"name": "DHL POP ŻABKA"},
}


class DhlStatusTests(unittest.TestCase):
    def setUp(self):
        self.helpers = _load_helpers()

    def test_ready_at_pop_point_is_waiting_for_pickup(self):
        raw = self.helpers.get_raw_status(READY_AT_POP, "dhl")
        key = self.helpers.normalize_status(raw, "dhl")
        self.assertEqual(key, "waiting_for_pickup", f"raw_status={raw!r}")

    def test_tt_owl_maps_to_waiting_for_pickup(self):
        self.assertEqual(self.helpers.normalize_status("TT_OWL", "dhl"), "waiting_for_pickup")

    def test_genuine_problem_tt_code_still_wins_over_timeline(self):
        # A real exception code must keep overriding a benign timeline label,
        # so the TT_OWL fix must not broaden into "timeline always wins".
        parcel = {"status": "TT_ZGN", "menuTimelineLabel": {"status": "Delivery"}}
        raw = self.helpers.get_raw_status(parcel, "dhl")
        self.assertEqual(self.helpers.normalize_status(raw, "dhl"), "exception")


if __name__ == "__main__":
    unittest.main()
