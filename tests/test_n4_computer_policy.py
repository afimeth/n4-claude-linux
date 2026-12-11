#!/usr/bin/env python3
"""Unit tests for n4-computer's safety policy: which windows may receive keyboard input, which combos are refused."""
import importlib.machinery, importlib.util, os, pathlib, tempfile, unittest

BIN = pathlib.Path(__file__).resolve().parent.parent / 'bin' / 'n4-computer'
os.environ['XDG_RUNTIME_DIR'] = tempfile.mkdtemp()
for k in ('N4C_KEYS_IN_TERMINALS', 'N4C_BLIND_KEYS', 'N4C_FOCUS_GUARD'): os.environ.pop(k, None)
loader = importlib.machinery.SourceFileLoader('n4computer', str(BIN))
m = importlib.util.module_from_spec(importlib.util.spec_from_loader('n4computer', loader)); loader.exec_module(m)

OUTS = [(0, 0, 1920, 1080)]
LEFT_ALT, CTRL, SHIFT, META = 56, 29, 42, 125


class Focus(unittest.TestCase):
    def v(self, cls, geo=(100, 100, 800, 600), combos=(), cap='x'):
        return m.focus_verdict((cls, cap, list(geo)), combos, OUTS)

    def test_app_windows_are_fine(self):
        for cls in ('firefox', 'org.kde.kwrite', 'org.kde.dolphin', 'gtkprobe.py', 'chromium', 'org.kde.kate', 'Steam'):
            self.assertIsNone(self.v(cls), cls)

    def test_desktop_wallpaper_refused(self):
        self.assertIn('desktop', self.v('gplasma', (0, 0, 1920, 1080), cap=''))
        self.assertIn('desktop', self.v('plasmashell', (0, 0, 1920, 1080)))
        self.assertIn('desktop-shell popup', self.v('gplasma', (600, 300, 700, 500)))   # launcher search runs commands

    def test_terminals_and_ides_click_only(self):
        for cls in ('org.kde.konsole', 'kitty', 'Alacritty', 'foot', 'org.wezfurlong.wezterm', 'com.mitchellh.ghostty',
                    'org.gnome.Ptyxis', 'XTerm', 'code', 'codium', 'jetbrains-idea', 'dev.zed.Zed', 'org.kde.yakuake',
                    'org.kde.krunner', 'org.gnome.Console', 'cool-retro-term', 'Guake', 'xfce4-terminal', 'org.kde.kdevelop'):
            self.assertIn('terminal or IDE', self.v(cls) or '', cls)

    def test_embedded_terminal_shortcut_refused(self):
        for cls in ('org.kde.dolphin', 'org.kde.kate'):
            self.assertIn('embedded terminal', self.v(cls, combos=[([], 62)]) or '', cls)          # F4
            self.assertIn('embedded terminal', self.v(cls, combos=[([SHIFT], 62)]) or '', cls)     # shift+F4
            self.assertIsNone(self.v(cls, combos=[([CTRL], 38)]), cls)                             # ctrl+l is fine
            self.assertIsNone(self.v(cls, combos=[([LEFT_ALT], 62)]), cls)                         # alt+F4 closes it

    def test_missing_kdotool_is_named(self):
        old = m.KDOTOOL; m.KDOTOOL = None
        try: self.assertIn('kdotool is not installed', m.focus_verdict(None, (), OUTS))
        finally: m.KDOTOOL = old

    def test_claude_window_refused(self):
        self.assertIn("Claude's own window", self.v('Claude'))

    def test_unknown_focus_refused(self):
        self.assertIn('KWin is not reachable', m.focus_verdict(None, (), OUTS))

    def test_global_combos_pass_anywhere(self):
        self.assertIsNone(self.v('org.kde.konsole', combos=[([LEFT_ALT], 15)]))           # alt+Tab out of a terminal
        self.assertIsNone(self.v('gplasma', (0, 0, 1920, 1080), combos=[([], META)]))    # Meta opens the launcher
        self.assertIsNone(m.focus_verdict(None, [([META], 32)], OUTS))                    # meta+d with KWin unknown
        self.assertIsNotNone(self.v('org.kde.konsole', combos=[([], 28)]))                # Return into a terminal: no
        self.assertIsNotNone(self.v('org.kde.konsole', combos=[([LEFT_ALT], 60)]))        # alt+F2 (KRunner) is not global
        self.assertIsNotNone(self.v('org.kde.konsole', combos=[([LEFT_ALT], 62)]))        # alt+F4 closes the terminal


class Combos(unittest.TestCase):
    def refused(self, mods, code):
        with self.assertRaises(m.ToolError): m.check_combo(mods, code, 'x')

    def test_dangerous(self):
        self.refused([CTRL, LEFT_ALT], 60)          # ctrl+alt+F2: VT switch
        self.refused([CTRL, LEFT_ALT], 111)         # ctrl+alt+Delete
        self.refused([LEFT_ALT], 99)                # alt+SysRq
        self.refused([], 116)                       # power
        self.refused([], 142)                       # sleep
        self.refused([CTRL, META], 1)               # meta+ctrl+Esc: KWin Kill Window

    def test_ordinary(self):
        for mods, code in (([CTRL], 38), ([CTRL, SHIFT], 20), ([], 99), ([LEFT_ALT], 60), ([CTRL], 60), ([], 28)):
            m.check_combo(mods, code, 'x')

    def test_parse_names(self):
        self.assertEqual(m.parse_combo('ctrl+alt+F2'), ([CTRL, LEFT_ALT], 60))
        self.assertEqual(m.parse_combo('super'), ([META], None))


if __name__ == '__main__':
    unittest.main(verbosity=2)
