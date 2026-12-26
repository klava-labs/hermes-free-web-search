import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
HERMES = importlib.util.find_spec("agent") and importlib.util.find_spec("plugins")


def _load_provider_module():
    spec = importlib.util.spec_from_file_location(
        "free_web_search", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules["free_web_search"] = package
    spec.loader.exec_module(package)
    return sys.modules["free_web_search.provider"]


@unittest.skipUnless(HERMES, "needs the Hermes source on PYTHONPATH")
class ProviderCredentialTests(unittest.TestCase):
    def test_loads_only_tavily_key_from_profile_file(self):
        _load_tavily_key = _load_provider_module()._load_tavily_key
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            credentials = home / "credentials"
            credentials.mkdir()
            secret = "test-secret-not-printed"
            (credentials / "tavily.env").write_text(
                f"TAVILY_API_KEY={secret}\nUNRELATED_SECRET=must-not-load\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"HERMES_HOME": str(home)}, clear=False):
                os.environ.pop("TAVILY_API_KEY", None)
                os.environ.pop("UNRELATED_SECRET", None)
                _load_tavily_key()
                self.assertEqual(os.environ.get("TAVILY_API_KEY"), secret)
                self.assertNotIn("UNRELATED_SECRET", os.environ)
                os.environ.pop("TAVILY_API_KEY", None)

    def test_tavily_is_never_used_without_a_key(self):
        module = _load_provider_module()
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"HERMES_HOME": td}, clear=False):
            os.environ.pop("TAVILY_API_KEY", None)
            self.assertFalse(module.KlavaWebRouterProvider()._budget_allows(1))


if __name__ == "__main__":
    unittest.main()
