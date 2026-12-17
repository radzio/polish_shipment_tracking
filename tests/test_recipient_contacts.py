"""Recipient phones/e-mails exposed for the card's contact filter (stirante#5)."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking"


def _load_helpers():
    pkg_name = "pst_recipient_helpers_pkg"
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


get_recipient_contacts = _load_helpers().get_recipient_contacts


class RecipientContactTests(unittest.TestCase):
    def test_inpost_receiver_phone_and_email(self):
        parcel = {
            "shipmentNumber": "620999665131445440852804",
            "receiver": {
                "phoneNumber": {"prefix": "+48", "value": "600 100 200"},
                "email": "Jan@Example.com",
                "name": "Jan",
            },
        }
        self.assertEqual(get_recipient_contacts(parcel), (["600100200"], ["jan@example.com"]))

    def test_tracking_numbers_outside_recipient_are_ignored(self):
        parcel = {"shipmentNumber": "600100200", "sender": {"phone": "+48 500 600 700"}}
        self.assertEqual(get_recipient_contacts(parcel), ([], []))

    def test_country_code_variants_collapse_to_nine_digits(self):
        parcel = {"recipient": {"phone": "+48600100200", "phone2": "0048 600 100 200"}}
        self.assertEqual(get_recipient_contacts(parcel), (["600100200"], []))


if __name__ == "__main__":
    unittest.main()
