import importlib.util
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
LOADER = SourceFileLoader("legacy_targets", str(ROOT / "targets"))
SPEC = importlib.util.spec_from_loader("legacy_targets", LOADER)
if SPEC is None:
    raise RuntimeError("could not load the legacy targets wrapper")
legacy_targets = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(legacy_targets)


class LegacyTargetCliTests(unittest.TestCase):
    def test_get_target_ips_uses_the_existing_scoped_target_list_route(self):
        response = Mock()
        response.json.return_value = [{"ips": [{"ip": "192.0.2.44"}]}]
        with (
            patch.object(legacy_targets, "get_headers", return_value={"Authorization": "Bearer test"}),
            patch.object(legacy_targets.requests, "get", return_value=response) as get,
        ):
            self.assertEqual(legacy_targets.get_target_ips("example.test"), ["192.0.2.44"])
        get.assert_called_once_with(
            f"{legacy_targets.BASE_URL}/targets/",
            params={"address": "example.test"},
            headers={"Authorization": "Bearer test"},
            timeout=(3.05, 10),
        )


if __name__ == "__main__":
    unittest.main()
