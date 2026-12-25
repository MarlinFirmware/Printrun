"""Test suite for the handling of host action commands sent by the firmware."""
# How to run the tests (requires Python 3.11+):
#   python3 -m unittest discover tests

# Standard libraries:
import unittest
from unittest import mock

# 3rd Party/Custom libraries:
from printrun import gcoder
from printrun import printcore
from printrun.utils import parse_host_action

try:
    from printrun.pronterface import PronterWindow
except ImportError:  # wxPython is not installed
    PronterWindow = None


class TestParseHostAction(unittest.TestCase):
    """Checks for utils.parse_host_action"""

    def test_actions(self):
        """Test the accepted formats"""
        for line, expected in (
                ("// action:pause", ("pause", "")),
                ("//action:pause", ("pause", "")),
                ("//action:paused", ("paused", "")),
                ("//action:pause filament_runout 0",
                 ("pause", "filament_runout 0")),
                ("//action:prompt_begin Nozzle Parked",
                 ("prompt_begin", "Nozzle Parked")),
                ("//action:notification Time: 1:23",
                 ("notification", "Time: 1:23"))):
            with self.subTest(line):
                self.assertEqual(parse_host_action(line), expected)

    def test_not_actions(self):
        """Test lines that aren't action commands"""
        for line in ("", "ok", "//", "// a comment", "//action:",
                     "// about action:pause", "echo://action:pause", "!! halt"):
            with self.subTest(line):
                self.assertIsNone(parse_host_action(line))


class TestResumeWithoutRestore(unittest.TestCase):
    """Checks for printcore.resume(restore = False)"""

    def resume(self, **kwargs):
        """Resume a paused core and return the commands it sent"""
        core = printcore.printcore()
        core.online = True
        core.printing = True
        core.mainqueue = gcoder.GCode(["G1 X1"])
        core.print_thread = mock.Mock()
        core.pause()
        self.assertTrue(core.paused)
        with mock.patch.object(core, "_print"), \
                mock.patch.object(core, "send_now") as send_now:
            core.resume(**kwargs)
        self.assertFalse(core.paused)
        self.assertTrue(core.printing)
        return [call.args[0] for call in send_now.mock_calls]

    def test_restore(self):
        """Test that the position is restored by default"""
        self.assertIn("G90", self.resume())

    def test_no_restore(self):
        """Test that nothing is sent when not restoring"""
        self.assertEqual(self.resume(restore = False), [])


@unittest.skipIf(PronterWindow is None, "requires wxPython")
class TestPronterfaceActions(unittest.TestCase):
    """Checks for the response of Pronterface to action commands"""

    def setUp(self):
        # Run the handlers right away, as there is no GUI event loop
        self.enterContext(mock.patch("wx.CallAfter",
                                     lambda func, *args: func(*args)))
        self.window = mock.Mock(paused = False, paused_by_firmware = False,
                                sdprinting = False, extra_print_time = 0,
                                starttime = 0)
        self.window.settings.display_progress_on_printer = True
        self.window.p.printing = True
        for name in ("pause", "host_pause", "host_resume", "host_cancel",
                     "firmware_paused", "firmware_resumed", "recvcb_actions"):
            method = getattr(PronterWindow, name).__get__(self.window)
            setattr(self.window, name, method)

    def receive(self, *lines):
        """Receive some lines and return whether all of them were handled"""
        return all([self.window.recvcb_actions(line) for line in lines])

    def test_requests(self):
        """Test that requests run the pause and resume of the host"""
        for line in ("//action:pause", "// action:pause", "//action:cancel",
                     "//action:pause filament_runout 0", "!!", "!! Halted"):
            with self.subTest(line):
                self.window.p.reset_mock()
                self.assertTrue(self.receive(line))
                self.window.p.pause.assert_called_once_with()
                self.window.p.runSmallScript.assert_called_once()
                self.assertTrue(self.receive("//action:resume"))
                self.window.p.resume.assert_called_once_with()

    def test_repeated_requests(self):
        """Test that a repeated request doesn't undo the first one"""
        # Handle the actions only after all of them were received
        pending = []
        with mock.patch("wx.CallAfter", lambda *args: pending.append(args)):
            self.receive("//action:pause", "//action:pause")
        for func, *args in pending:
            func(*args)
        self.assertTrue(self.window.paused)

    def test_reports(self):
        """Test that nothing is sent when the firmware reports a pause"""
        self.assertTrue(self.receive("//action:paused filament_runout 0",
                                     "//action:paused"))
        self.window.p.pause.assert_called_once_with()
        self.assertTrue(self.window.paused)
        self.assertTrue(self.receive("//action:resumed"))
        self.window.p.resume.assert_called_once_with(restore = False)
        self.assertFalse(self.window.paused)
        self.window.p.send_now.assert_not_called()
        self.window.p.runSmallScript.assert_not_called()

    def test_reports_sd(self):
        """Test that SD prints are neither paused nor resumed by the host"""
        self.window.sdprinting = True
        self.window.p.printing = False
        self.receive("//action:paused")
        self.assertTrue(self.window.paused)
        self.receive("//action:resumed")
        self.assertFalse(self.window.paused)
        self.window.p.pause.assert_not_called()
        self.window.p.resume.assert_not_called()
        self.window.p.send_now.assert_not_called()

    def test_requests_sd(self):
        """Test that SD prints are paused with M25, but not once canceled"""
        self.window.settings.display_progress_on_printer = False
        self.window.sdprinting = True
        self.window.p.printing = False
        self.receive("//action:pause")
        self.window.p.send_now.assert_called_once_with("M25")
        self.window.paused = False
        self.window.p.reset_mock()
        self.receive("//action:cancel")
        self.assertTrue(self.window.paused)
        self.window.p.send_now.assert_not_called()

    def test_reports_idle(self):
        """Test that reports are ignored when not printing"""
        self.window.p.printing = False
        self.receive("//action:paused")
        self.assertFalse(self.window.paused)

    def test_resumed_after_host_pause(self):
        """Test that `resumed` doesn't end a pause made by the user"""
        self.window.pause()
        self.receive("//action:paused", "//action:resumed")
        self.assertTrue(self.window.paused)
        self.window.p.resume.assert_not_called()

    def test_disconnect(self):
        """Test the `disconnect` action"""
        self.assertTrue(self.receive("//action:disconnect"))
        self.window.disconnect.assert_called_once_with()

    def test_unknown(self):
        """Test that other lines are left to be shown in the console"""
        self.assertFalse(self.receive("//action:prompt_begin Paused"))
        self.assertFalse(self.receive("ok"))
