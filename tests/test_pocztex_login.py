"""Pocztex: a rejected login explains itself instead of dumping the page.

Runs without Home Assistant: ``api_pocztex`` is loaded inside a stub package
whose ``api_helpers`` only needs to exist.
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "polish_shipment_tracking"


def _load_api_pocztex():
    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ModuleNotFoundError:
            sys.modules["aiohttp"] = types.ModuleType("aiohttp")
    pkg_name = "pst_pocztex_pkg"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(COMPONENT)]
        sys.modules[pkg_name] = pkg
        helpers = types.ModuleType(pkg_name + ".api_helpers")
        helpers.request_json = None
        sys.modules[pkg_name + ".api_helpers"] = helpers
    spec = importlib.util.spec_from_file_location(pkg_name + ".api_pocztex", COMPONENT / "api_pocztex.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Shape of the Keycloak login page Pocztex renders again after a bad password.
REJECTED_PAGE = """
<form id="kc-form-login" action="https://idm.pocztex.pl/x">
  <span id="input-error" class="pf-c-form__helper-text" aria-live="polite">
      Nieprawid&#322;owa nazwa u&#380;ytkownika lub has&#322;o.
  </span>
</form>
"""

FEEDBACK_PAGE = '<div><span class="kc-feedback-text">Konto jest <b>zablokowane</b></span></div>'


class PocztexLoginErrorTests(unittest.TestCase):
    def setUp(self):
        self.module = _load_api_pocztex()
        self.api = self.module.PocztexApi(None)

    def test_reads_the_input_error(self):
        self.assertEqual(
            self.api._parse_login_error(REJECTED_PAGE),
            "Nieprawidłowa nazwa użytkownika lub hasło.",
        )

    def test_reads_the_feedback_text(self):
        self.assertEqual(self.api._parse_login_error(FEEDBACK_PAGE), "Konto jest zablokowane")

    def test_no_error_on_an_unrelated_page(self):
        self.assertIsNone(self.api._parse_login_error("<html><body>Hello</body></html>"))
        self.assertIsNone(self.api._parse_login_error(""))

    def test_auth_error_type_exists(self):
        self.assertTrue(issubclass(self.module.PocztexAuthError, Exception))


if __name__ == "__main__":
    unittest.main()
