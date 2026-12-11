"""Public packaging guards (all test content is synthetic)."""
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "apps" / "windows" / "scripts" / "scan_public_source.py"
spec = importlib.util.spec_from_file_location("public_scan", SCRIPT)
scan_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan_module)


class PublicPackagingTests(unittest.TestCase):
    def test_scan_reports_location_without_echoing_content(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            root = pathlib.Path(raw)
            (root / "synthetic.json").write_text('api_key = "' + 'x' * 32 + '"', encoding="utf-8")
            result = scan_module.scan(root, staged=True)
        self.assertEqual(result["finding_count"], 1)
        self.assertEqual(result["findings"][0]["category"], "credential-like-literal")
        self.assertNotIn("x" * 32, str(result))

    def test_official_service_addresses_are_not_identity_leaks(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            root = pathlib.Path(raw)
            (root / "service.py").write_text('endpoint = "https://eastus.api.cognitive.' + 'microsoft.com"', encoding="utf-8")
            result = scan_module.scan(root, staged=True)
        self.assertEqual(result["finding_count"], 0)

    def test_scan_catches_personal_paths_and_cloud_sync_roots(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            root = pathlib.Path(raw)
            (root / "leak.txt").write_text(
                "path = '" + "/" + "Users/personalsample/Documents/notes'\n"
                "sync = '" + "One" + "Drive-Personal/Vault'\n",
                encoding="utf-8",
            )
            result = scan_module.scan(root, staged=True)
        self.assertEqual(result["finding_count"], 2)
        self.assertTrue(all(f["category"] == "private-identifier" for f in result["findings"]))
        self.assertNotIn("personalsample", str(result))

    def test_installer_uses_required_python_and_includes_new_source(self):
        script = (ROOT / "apps" / "windows" / "scripts" / "build_installer.ps1").read_text(encoding="utf-8")
        self.assertIn("py -3.12 -m unittest discover -s tests", script)
        self.assertIn("py -3.12 -m pip download", script)
        self.assertIn("ls-files --cached --others --exclude-standard", script)


if __name__ == "__main__":
    unittest.main()
