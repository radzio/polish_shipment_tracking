"""Buttons: an existing registry entry gets a runtime entity only when missing.

HA's StateMachine supports ``get`` but not ``in``; the check used ``in`` and
crashed the button platform once button registry entries stopped being
deleted on every poll.
"""

import ast
import unittest
from pathlib import Path


BUTTON_FILE = (
    Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking" / "button.py"
)


class StateMachine:
    """Like HA's: lookup by get() only."""

    def __init__(self, entity_ids):
        self._states = {entity_id: object() for entity_id in entity_ids}

    def get(self, entity_id):
        return self._states.get(entity_id)


class Registry:
    def __init__(self, owners):
        self._owners = owners

    def async_get(self, entity_id):
        owner = self._owners.get(entity_id)
        return type("Entry", (), {"config_entry_id": owner})() if owner else None


def _load():
    tree = ast.parse(BUTTON_FILE.read_text())
    node = next(n for n in tree.body if getattr(n, "name", None) == "_should_add_runtime_entity")
    module = ast.Module(body=[node], type_ignores=[])
    scope = {"HomeAssistant": object, "ConfigEntry": object}
    exec(compile(module, str(BUTTON_FILE), "exec"), scope)
    return scope["_should_add_runtime_entity"]


class RuntimeEntityTests(unittest.TestCase):
    def setUp(self):
        self.check = _load()
        self.entry = type("Entry", (), {"entry_id": "mine"})()
        self.registry = Registry({"button.a": "mine", "button.b": "other"})

    def _hass(self, *entity_ids):
        return type("Hass", (), {"states": StateMachine(entity_ids)})()

    def test_new_unique_id_is_added(self):
        self.assertTrue(self.check(self._hass(), self.registry, self.entry, None))

    def test_registered_but_not_running_is_added(self):
        self.assertTrue(self.check(self._hass(), self.registry, self.entry, "button.a"))

    def test_running_entity_is_not_added_again(self):
        self.assertFalse(self.check(self._hass("button.a"), self.registry, self.entry, "button.a"))

    def test_other_accounts_entity_is_left_alone(self):
        self.assertFalse(self.check(self._hass(), self.registry, self.entry, "button.b"))


if __name__ == "__main__":
    unittest.main()
