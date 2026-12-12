"""Regression checks for the reserved Windows picker gesture and its target."""
import ctypes
from ctypes import wintypes
import os
import unittest
from unittest.mock import Mock, patch

if os.name == "nt":
    from control_forge.desktop import win_picker_input as picker


@unittest.skipUnless(os.name == "nt", "Windows desktop picker")
class WindowsPickerInputTests(unittest.TestCase):
    def test_only_reserved_gesture_consumes_mouse_and_keeps_down_point(self):
        mouse = object.__new__(picker.WinAltRightClick)
        mouse._handle = None
        mouse._consume_up = False
        mouse._on_pick = Mock(return_value=True)
        mouse._can_pick = Mock(return_value=True)
        pressed = wintypes.POINT(30, 40)
        hit = picker.DesktopHit(30, 40, 51, 50, 401)
        with patch.object(picker, "is_key_pressed", side_effect=[False, True, True]), \
                patch.object(picker, "hit_at", side_effect=[None, hit]) as hit_at, \
                patch.object(picker.user32, "CallNextHookEx", return_value=91):
            self.assertEqual(mouse._receive(0, 0x0200, ctypes.addressof(pressed)), 91)  # WM_MOUSEMOVE
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONDOWN, ctypes.addressof(pressed)), 91)
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONUP, 0), 91)
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONDOWN, ctypes.addressof(pressed)), 91)
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONDOWN, ctypes.addressof(pressed)), 1)
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONUP, 0), 1)
            self.assertEqual(mouse._receive(0, picker.WM_RBUTTONUP, 0), 91)
        self.assertEqual(hit_at.call_count, 2)
        mouse._on_pick.assert_called_once_with(hit)

    def test_picker_process_is_excluded_before_element_lookup(self):
        with patch.object(picker.user32, "WindowFromPhysicalPoint", return_value=51), \
                patch.object(picker.user32, "GetAncestor", return_value=50), \
                patch.object(picker, "window_pid", return_value=os.getpid()):
            self.assertIsNone(picker.hit_at(30, 40))

    def test_unknown_uia_surface_falls_back_to_the_native_hit_bounds(self):
        uia = Mock()
        uia.element_from_point.return_value = None
        hit = picker.DesktopHit(30, 40, 51, 50, 401)
        bounds = {"left": 10, "top": 10, "right": 80, "bottom": 90, "width": 70, "height": 80}
        with patch.object(picker, "_get_window_rect", return_value=bounds), \
                patch.object(picker, "_get_class_name", return_value="Fixture"):
            info = picker.element_at_hit(uia, hit)
        self.assertEqual(info["hitSource"], "win32-window")
        self.assertEqual(info["nativeHwnd"], 51)
        self.assertEqual(info["rect"], bounds)
