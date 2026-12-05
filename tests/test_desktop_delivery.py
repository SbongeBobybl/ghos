"""Pure delivery contracts; no formal server import or database mutation."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from backend.attribution import DEVELOPMENT_NOTICE, project_attribution
from backend.runtime_paths import RESOURCE_ROOT, runtime_data_dir
from scripts.browser_launcher import open_browser, wait_until_ready

ROOT=Path(__file__).resolve().parents[1]
class DeliveryTests(unittest.TestCase):
    def test_source_default_is_unchanged(self):
        with patch.dict(os.environ,{},clear=True),patch.object(sys,"frozen",False,create=True):
            self.assertEqual(runtime_data_dir(),RESOURCE_ROOT/"var")

    def test_frozen_data_survives_extraction_and_accepts_explicit_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ,{"LOCALAPPDATA":folder},clear=True),patch.object(sys,"frozen",True,create=True):
                self.assertEqual(runtime_data_dir(),Path(folder)/"GHOS/var")
                os.environ["HGP_DATA_DIR"]=str(Path(folder)/"isolated")
                self.assertEqual(runtime_data_dir(),(Path(folder)/"isolated").resolve())

    def test_attribution_is_discreet_and_consistent(self):
        about=project_attribution()
        self.assertEqual(about["development_notice"],DEVELOPMENT_NOTICE)
        self.assertEqual(about["development_lead"],"刘博远")
        index=(ROOT/"static/index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="author" content="刘博远">',index)
        self.assertIn(DEVELOPMENT_NOTICE,index)
        version=(ROOT/"packaging/windows_version_info.txt").read_text(encoding="utf-8")
        self.assertIn(DEVELOPMENT_NOTICE,version)

    def test_ready_checks_service_and_own_instance(self):
        data=b'{"ok":true,"service":"hydrogen-grid-platform","launch_instance":"own"}'
        with patch("scripts.browser_launcher.urllib.request.build_opener") as opener:
            opener.return_value.open.return_value=io.BytesIO(data)
            self.assertTrue(wait_until_ready(8123,instance="own",timeout=1))
            self.assertEqual(opener.return_value.open.call_args.args[0],
                "http://127.0.0.1:8123/api/runtime/health")
        with patch("scripts.browser_launcher.urllib.request.build_opener") as opener,patch(
            "scripts.browser_launcher.time.monotonic",side_effect=[0,0,2]),patch("scripts.browser_launcher.time.sleep"):
            opener.return_value.open.return_value=io.BytesIO(data)
            self.assertFalse(wait_until_ready(8123,instance="other",timeout=1))

    def test_non_windows_browser_and_loopback_validation(self):
        url="http://127.0.0.1:8123/#/overview"
        with patch("scripts.browser_launcher.sys.platform","linux"),patch("scripts.browser_launcher.webbrowser.open",return_value=False),patch(
            "scripts.browser_launcher.os.startfile",create=True) as start:
            self.assertFalse(open_browser(url))
            start.assert_not_called()
        for url in ("http://example.com:80","https://127.0.0.1:80","file:///private","http://user:password@127.0.0.1:8123"):
            with self.assertRaises(ValueError):open_browser(url)

    def test_browser_success_does_not_open_twice(self):
        with patch("scripts.browser_launcher.sys.platform","linux"),patch("scripts.browser_launcher.webbrowser.open",return_value=True) as opened,patch(
            "scripts.browser_launcher.os.startfile",create=True) as start:
            self.assertTrue(open_browser("http://127.0.0.1:8123/#/overview"))
            opened.assert_called_once();start.assert_not_called()

    def test_timeout_does_not_open_unready_page(self):
        with patch("scripts.browser_launcher.urllib.request.build_opener") as opener:
            self.assertFalse(wait_until_ready(8123,timeout=0))
            opener.return_value.open.assert_not_called()
        helper=(ROOT/"scripts/open_when_ready.py").read_text()
        self.assertIn("if not wait_until_ready(port):",helper)
        self.assertNotIn("webbrowser.open(url)",helper)

    def test_bundle_contains_required_assets_and_not_private_state(self):
        spec=(ROOT/"packaging/ghos.spec").read_text()
        self.assertIn('root/"static"',spec)
        self.assertIn("hydrogen_grid_engine.exe",spec)
        self.assertNotIn('root/"var"',spec)
        self.assertNotIn('str(root),',spec)
        self.assertIn('"torch"',spec);self.assertIn('"highspy"',spec)
        batch=(ROOT/"scripts/windows/launch_platform.bat").read_text()
        self.assertIn('scripts\\desktop_launcher.py --port "%PORT%"',batch)
        self.assertNotIn('start "" /b',batch)

    def test_native_wrapper_is_confined_and_integrity_checked(self):
        wrapper=(ROOT/"packaging/Bootstrap.cs").read_text(encoding="utf-8")
        self.assertIn(DEVELOPMENT_NOTICE,wrapper)
        self.assertIn('target.StartsWith(prefix,StringComparison.OrdinalIgnoreCase)',wrapper)
        self.assertIn('Hash(stream)!=PayloadInfo.Sha256',wrapper)
        self.assertIn('FileMode.CreateNew',wrapper)
        self.assertIn('Verify(stage,expected)',wrapper)
        self.assertIn('Verify(target,expected)',wrapper)
        self.assertIn('OperationCanceledException',wrapper)
        self.assertIn('ReportFailure(error)',wrapper)
        self.assertIn('catch(UnauthorizedAccessException)',wrapper)
        self.assertNotIn('Registry.',wrapper)
        builder=(ROOT/"packaging/build_native_single.py").read_text(encoding="utf-8")
        self.assertIn('Private state in payload',builder)
        self.assertIn('GHOS.files.tsv',builder)

    def test_portable_root_is_explicit_and_shared_with_child(self):
        wrapper=(ROOT/"packaging/Bootstrap.cs").read_text(encoding="utf-8")
        paths=(ROOT/"packaging/StartupPaths.cs").read_text(encoding="utf-8")
        self.assertIn('info.EnvironmentVariables["HGP_DATA_DIR"]=Path.Combine(UserRoot,"var")',wrapper)
        self.assertIn('StartupPaths.Resolve(preferred,!Quiet',wrapper)
        self.assertNotIn('GetEnvironmentVariable("LOCALAPPDATA")',wrapper)
        self.assertIn('"GHOS-data"',paths)
        self.assertIn('FileMode.CreateNew',paths)
        self.assertIn('if(created) File.Delete(probe)',paths)
        self.assertIn('chooseFolder(current,error)',paths)
        self.assertIn('if(!interactive) throw',paths)

if __name__=="__main__":unittest.main()
