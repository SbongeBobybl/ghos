"""Permission-aware browser launch contracts; never launch a real user browser."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from scripts.browser_launcher import open_browser, last_browser_error

URL="http://127.0.0.1:8123/#/overview"
class WindowsBrowserTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base=Path(self.folder.name)
        for name,value in (("sys.platform","win32"),("current_process_elevated",False),
                           ("current_process_integrity_rid",0x2000),
                           ("runtime_data_dir",self.base),("separate_profile_allowed",True)):
            holder=patch("scripts.browser_launcher."+name,value) if name=="sys.platform" else patch("scripts.browser_launcher."+name,return_value=value)
            holder.start();self.addCleanup(holder.stop)

    def test_absolute_own_profile_and_no_shared_fallback(self):
        proc=MagicMock();proc.wait.side_effect=subprocess.TimeoutExpired("edge",0.7)
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[("edge",self.base/"msedge.exe")]),patch(
                "scripts.browser_launcher.subprocess.Popen",return_value=proc) as spawn,patch(
                "scripts.browser_launcher.webbrowser.open") as shared,patch("scripts.browser_launcher.os.startfile",create=True) as shell:
            self.assertTrue(open_browser(URL));self.assertIsNone(last_browser_error())
            args=spawn.call_args.args[0]
            self.assertIn("--user-data-dir="+str((self.base/"browser/edge").resolve()),args)
            self.assertEqual(args[-1],URL)
            self.assertFalse(spawn.call_args.kwargs["shell"])
            self.assertNotIn("--no-sandbox",args)
            self.assertNotIn("--disable-web-security",args)
            shared.assert_not_called();shell.assert_not_called()

    def test_elevated_and_unknown_tokens_do_not_launch(self):
        for elevation in (True,None):
            with patch("scripts.browser_launcher.current_process_elevated",return_value=elevation),patch(
                    "scripts.browser_launcher.subprocess.Popen") as spawn:
                self.assertFalse(open_browser(URL));self.assertTrue(last_browser_error())
                spawn.assert_not_called()

    def test_mandatory_profile_policy_respected(self):
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[("edge",self.base/"msedge.exe")]),patch(
                "scripts.browser_launcher.separate_profile_allowed",return_value=False),patch(
                "scripts.browser_launcher.subprocess.Popen") as spawn:
            self.assertFalse(open_browser(URL));self.assertIn("策略",last_browser_error())
            spawn.assert_not_called()

    def test_low_high_and_unknown_integrity_do_not_launch(self):
        for integrity in (None, 0, 0x1000, 0x3000, 0x4000):
            with self.subTest(integrity=integrity), patch(
                    "scripts.browser_launcher.current_process_integrity_rid", return_value=integrity), patch(
                    "scripts.browser_launcher.subprocess.Popen") as spawn, patch(
                    "scripts.browser_launcher.webbrowser.open") as shared:
                self.assertFalse(open_browser(URL))
                self.assertIn("复制地址", last_browser_error())
                spawn.assert_not_called();shared.assert_not_called()

    def test_failed_launch_does_not_use_shell_or_runas(self):
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[("edge",self.base/"msedge.exe")]),patch(
                "scripts.browser_launcher.subprocess.Popen",side_effect=OSError(740,"elevation required")),patch(
                "scripts.browser_launcher.os.startfile",create=True) as shell,patch("scripts.browser_launcher.webbrowser.open") as shared:
            self.assertFalse(open_browser(URL));self.assertTrue(last_browser_error())
            shell.assert_not_called();shared.assert_not_called()

    def test_existing_dedicated_instance_accepts_request(self):
        proc=MagicMock();proc.wait.return_value=0
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[("edge",self.base/"msedge.exe")]),patch(
                "scripts.browser_launcher.subprocess.Popen",return_value=proc):
            self.assertTrue(open_browser(URL))

    def test_available_chrome_after_edge_rejects_launch(self):
        edge=MagicMock();edge.wait.return_value=1
        chrome=MagicMock();chrome.wait.return_value=0
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[("edge",self.base/"msedge.exe"),("chrome",self.base/"chrome.exe")]),patch(
                "scripts.browser_launcher.subprocess.Popen",side_effect=[edge,chrome]) as spawn:
            self.assertTrue(open_browser(URL))
            self.assertIn("--user-data-dir="+str((self.base/"browser/chrome").resolve()),spawn.call_args.args[0])

    def test_no_browser_returns_actionable_error(self):
        with patch("scripts.browser_launcher.installed_windows_browsers",return_value=[]):
            self.assertFalse(open_browser(URL));self.assertIn("复制地址",last_browser_error())

    def test_desktop_copy_control_and_honest_server_state(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('text="复制地址"',source)
        self.assertIn('status.set("平台服务已启动")',source)
        self.assertIn('self.browser_error = last_browser_error()',source)

if __name__=="__main__":unittest.main()
