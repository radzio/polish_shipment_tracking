"""Coordinator paths that must not hide a departure from the lifecycle check.

Runs without Home Assistant: the methods are lifted out of coordinator.py
and run against small fakes.
"""

import ast
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking"
DOMAIN = "polish_shipment_tracking"


def _load_helpers():
    pkg_name = "pst_departures_helpers_pkg"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(COMPONENT)]
        sys.modules[pkg_name] = pkg
        const = types.ModuleType(pkg_name + ".const")
        const.DOMAIN = DOMAIN
        sys.modules[pkg_name + ".const"] = const
    spec = importlib.util.spec_from_file_location(pkg_name + ".helpers", COMPONENT / "helpers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HELPERS = _load_helpers()


class FakeCoordinator:
    """Stands in for ShipmentCoordinator (isinstance checks use this class)."""

    def __init__(self, courier, data=None, hass=None):
        self.courier = courier
        self.data = data
        self.hass = hass
        self._suppressed_ids = set()
        self._missing_parcel_counts = {}
        self.pushed = None

    def async_set_updated_data(self, data):
        self.pushed = data
        self.data = data


def _methods(*names):
    tree = ast.parse((COMPONENT / "coordinator.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ShipmentCoordinator")
    nodes = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in nodes:
        node.decorator_list = []
    scope = {
        "DOMAIN": DOMAIN,
        "DATA_FOLLOWED": "followed",
        "DATA_IGNORED": "ignored",
        "ShipmentCoordinator": FakeCoordinator,
        "InPostAuthError": type("InPostAuthError", (Exception,), {}),
        "get_parcel_id": HELPERS.get_parcel_id,
        "is_delivered": HELPERS.is_delivered,
        "_LOGGER": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "coordinator.py", "exec"), scope)
    for name in names:
        setattr(FakeCoordinator, name, scope[name])
    return scope


class Followed:
    def __init__(self, numbers):
        self._numbers = set(numbers)

    def follow(self, entry_id, number):
        new = number not in self._numbers
        self._numbers.add(number)
        return new

    def unfollow(self, entry_id, number):
        self._numbers.discard(number)

    def numbers(self, entry_id):
        return sorted(self._numbers)


class FollowedInPostTests(unittest.TestCase):
    def test_delivered_followed_parcel_reaches_the_lifecycle_check(self):
        _methods("_fetch_followed_inpost_parcels")
        followed = Followed(["X"])
        hass = types.SimpleNamespace(data={DOMAIN: {"followed": followed}})
        coordinator = FakeCoordinator("inpost", data=[{"shipmentNumber": "X", "status": "OUT_FOR_DELIVERY"}], hass=hass)
        coordinator.entry = types.SimpleNamespace(entry_id="e")

        async def get_parcel(number):
            return {"shipmentNumber": number, "status": "DELIVERED"}

        coordinator.api = types.SimpleNamespace(get_parcel=get_parcel)
        extra = asyncio.run(coordinator._fetch_followed_inpost_parcels(set()))

        self.assertEqual([p["status"] for p in extra], ["DELIVERED"])
        self.assertEqual(followed.numbers("e"), [])
        events, retained, _ = HELPERS.reconcile_departed_parcels(coordinator.data, extra, "inpost", {})
        self.assertEqual(events[0][0], "shipment_status_changed")
        self.assertEqual(events[0][1]["new_status_key"], "delivered")
        self.assertEqual(retained, [])


class AllegroRededupTests(unittest.TestCase):
    def setUp(self):
        _methods("rededup_from_cache", "_dedup_allegro_against_couriers", "_filter_active_parcels", "_suppress")
        self.domain = {}
        self.hass = types.SimpleNamespace(data={DOMAIN: self.domain})

    def _allegro(self, data, raw):
        coordinator = FakeCoordinator("allegro", data=data, hass=self.hass)
        coordinator._allegro_raw_packages = raw
        self.domain["allegro"] = coordinator
        return coordinator

    def test_parcel_in_its_grace_poll_survives_a_rededup(self):
        kept = {"waybill": "A1", "delivery": {"status": "IN_TRANSIT"}}
        allegro = self._allegro(data=[kept], raw=[])
        allegro._missing_parcel_counts = {"A1": 1}

        allegro.rededup_from_cache()

        self.assertIn(kept, allegro.data)

    def test_parcel_the_carrier_already_finished_stays_hidden(self):
        carrier = FakeCoordinator("inpost", data=[{"shipmentNumber": "X1", "status": "READY_TO_PICKUP"}], hass=self.hass)
        self.domain["inpost"] = carrier
        stale_copy = {"waybill": "X1", "delivery": {"status": "AVAILABLE_FOR_PICKUP"}}
        allegro = self._allegro(data=[], raw=[stale_copy])

        allegro.rededup_from_cache()
        self.assertEqual(allegro.data, [])

        # The carrier reports the pickup and drops the parcel before Allegro does.
        carrier.data = []
        allegro.rededup_from_cache()
        self.assertEqual(allegro.data, [])


if __name__ == "__main__":
    unittest.main()
