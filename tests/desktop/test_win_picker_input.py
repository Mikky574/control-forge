"""Regression checks for the reserved Windows picker gesture and its target."""
import ctypes
from contextlib import nullcontext
from ctypes import wintypes
import os
import unittest
from unittest.mock import Mock, patch

if os.name == "nt":
    from control_forge.desktop import win_picker_input as picker
    from control_forge.desktop.win_bg_driver import UIABackgroundDriver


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
        uia.element_in_window_at_point.return_value = None
        hit = picker.DesktopHit(30, 40, 51, 50, 401)
        bounds = {"left": 10, "top": 10, "right": 80, "bottom": 90, "width": 70, "height": 80}
        with patch.object(picker, "_get_window_rect", return_value=bounds), \
                patch.object(picker, "_get_class_name", return_value="Fixture"):
            info = picker.element_at_hit(uia, hit)
        self.assertEqual(info["hitSource"], "win32-window")
        self.assertEqual(info["nativeHwnd"], 51)
        self.assertEqual(info["rect"], bounds)

    def test_chrome_renderer_area_is_excluded_but_toolbar_can_use_win(self):
        def enumerate_children(_root, callback, _data):
            callback(51, 0)

        with patch.object(picker, "_get_class_name", side_effect={50: "Chrome_WidgetWin_1", 51: "Chrome_RenderWidgetHostHWND"}.get), \
                patch.object(picker, "get_process_name", return_value="chrome.exe"), \
                patch.object(picker, "_get_window_rect", return_value={"left": 0, "top": 100, "right": 500, "bottom": 700}), \
                patch.object(picker, "physical_coordinates", side_effect=nullcontext), \
                patch.object(picker.user32, "IsWindowVisible", return_value=True), \
                patch.object(picker.user32, "EnumChildWindows", side_effect=enumerate_children):
            self.assertTrue(picker._is_web_surface(51, 50, 401, 50, 120))
            self.assertTrue(picker._is_web_surface(50, 50, 401, 50, 120))
            self.assertFalse(picker._is_web_surface(50, 50, 401, 50, 45))

    def test_native_browser_dialog_keeps_its_own_route(self):
        with patch.object(picker, "_get_class_name", return_value="#32770"), \
                patch.object(picker, "get_process_name", return_value="msedge.exe"):
            self.assertFalse(picker._is_web_surface(52, 52, 401, 30, 40))

    def test_chromium_renderers_in_desktop_apps_can_be_picked(self):
        for app in ("QQ.exe", "ChatGPT.exe", "AnotherElectronApp.exe"):
            with self.subTest(app=app), \
                    patch.object(picker.user32, "WindowFromPhysicalPoint", return_value=51), \
                    patch.object(picker.user32, "GetAncestor", return_value=50), \
                    patch.object(picker, "window_pid", return_value=401), \
                    patch.object(picker, "get_process_name", return_value=app), \
                    patch.object(picker, "_get_class_name",
                                 side_effect={50:"Chrome_WidgetWin_1", 51:"Chrome_RenderWidgetHostHWND"}.get):
                self.assertEqual(picker.hit_at(30, 40), picker.DesktopHit(30, 40, 51, 50, 401))

    def test_uia_refines_container_hit_for_hover_and_annotation(self):
        hit = picker.DesktopHit(30, 40, 51, 50, 401)
        bounds = {"left":0, "top":0, "right":100, "bottom":100}
        uia = Mock()
        uia.element_from_point.return_value = {
            "pid":401, "nativeHwnd":0, "rect":bounds, "controlTypeName":"Pane",
        }
        edit = {"controlTypeName":"Edit", "name":"Search"}
        uia.element_in_window_at_point.return_value = edit
        for preview in (False, True):
            self.assertEqual(picker.element_at_hit(uia, hit, preview=preview), edit)
            uia.element_in_window_at_point.assert_called_with(50, 30, 40, bounds, preview=preview)

    def test_container_fallback_refuses_overlapping_and_duplicate_targets(self):
        def element(left, top, right, bottom):
            return {"rect":{"left":left, "top":top, "right":right, "bottom":bottom,
                            "width":right-left, "height":bottom-top}}

        container = element(0, 0, 120, 120)["rect"]
        parent, child = element(10, 10, 100, 100), element(20, 20, 60, 60)
        overlapping = element(30, 30, 70, 70)
        hit = UIABackgroundDriver._narrowest_hit
        self.assertEqual(hit([(1,parent),(2,child)], 35, 35, container), (2,child))
        self.assertIsNone(hit([(1,parent),(2,child),(3,overlapping)], 35, 35, container))
        self.assertIsNone(hit([(1,parent),(2,child),(3,child)], 35, 35, container))
