#!/usr/bin/env python3
"""Offline tests for n4-computer's in-action guards (review round 1, 2026-12-08): focus re-checked per combo and per
text line, pause / owner keys honoured in the middle of an action, held buttons released on pause, no failed result
for an action that ran, drag ends validated before pressing, same-spot pointer moves delivered, clipboard restore.

Nothing reaches a desktop: runtime dir is a temp dir, uinput/ydotool/kdotool/notify/lock paths are patched to
recorders, and a tiny simulated KWin turns the recorded key stream into focus changes."""
import importlib.machinery, importlib.util, os, pathlib, subprocess, tempfile, threading, time, unittest

RT = tempfile.mkdtemp(prefix='n4c-guard-')
os.environ.update({
    'XDG_RUNTIME_DIR': RT, 'N4C_FAKE': '1', 'N4C_FAKE_LOG': os.path.join(RT, 'fake.log'),
    'YDOTOOL_SOCKET': os.path.join(RT, 'no-such.sock'), 'N4C_KEYBOARD': 'ydotool', 'N4C_POINTER': 'relative',
    'N4C_KDOTOOL': '/bin/false', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/nonexistent-bus',
    'WAYLAND_DISPLAY': 'no-such-wayland', 'N4C_CLICK_GAP_MS': '0', 'N4C_SETTLE_MS': '0',
})
for k in ('N4C_KEYS_IN_TERMINALS', 'N4C_BLIND_KEYS', 'N4C_FOCUS_GUARD'): os.environ.pop(k, None)

BIN = pathlib.Path(__file__).resolve().parent.parent / 'bin' / 'n4-computer'
loader = importlib.machinery.SourceFileLoader('n4computer_guard', str(BIN))
m = importlib.util.module_from_spec(importlib.util.spec_from_loader('n4computer_guard', loader)); loader.exec_module(m)
assert str(m.RUNTIME) == RT, m.RUNTIME

OUTS = [(0, 0, 1920, 1080)]
FIREFOX = ('firefox', 'page - Mozilla Firefox', [0, 0, 1920, 1080])
KONSOLE = ('org.kde.konsole', '~ : fish - Konsole', [0, 0, 1920, 1080])
QWERTY = {'a': 30, 'b': 48, 'd': 32, 'l': 38, 's': 31, 'x': 45}


class SimKWin:
    """Active window + previous; Alt+Tab activates the previous window when Alt is released."""
    def reset(self, active=FIREFOX, prev=KONSOLE, switch_on_return=False):
        self.active, self.prev, self.switch_on_return = active, prev, switch_on_return
        self.down, self.tabbed, self.delivered, self.hooks = set(), False, [], []

    def event(self, t, code, value):
        if t != m.EV_KEY: return
        if value == 1:
            self.down.add(code)
            if code == 15 and self.down & {56, 100}: self.tabbed = True
        else:
            self.down.discard(code)
        self.delivered.append((code, value, self.active[0]))
        if value == 0 and code in (56, 100) and self.tabbed:
            self.active, self.prev, self.tabbed = self.prev, self.active, False
        if value == 0 and code == 28 and self.switch_on_return:
            self.active, self.prev = self.prev, self.active
        for h in list(self.hooks): h(code, value)

    def presses_in(self, cls):
        return [c for c, v, w in self.delivered if v == 1 and w == cls]


kw = SimKWin(); kw.reset()
OWNER = {'mods': {}}
BTN = []
m.Uinput._send = lambda self, t, c, v: kw.event(t, c, v)
m.make_key_device = lambda: None
m.make_abs_pointer = lambda: None
m.Computer._notify_driving = lambda self: None
m.Computer._lock = lambda self: None
m.Computer._capslock_on = staticmethod(lambda: False)
m.focused_window = lambda: kw.active
m.outputs = lambda: OUTS
m.ModWatch.held = lambda self: dict(OWNER['mods'])
m.plan_text = lambda seg: ([e for ch in seg for e in ((QWERTY[ch], 1), (QWERTY[ch], 0))], [])
m.Computer.btn = lambda self, name, down, delay=0.0: BTN.append((name, down))
m.Computer.move = lambda self, xy, name='coordinate': self.to_cap(xy, name)
m.Computer.glide = lambda self, xy, name='coordinate', steps=12: [self._interrupt() for _ in range(steps)] and self.to_cap(xy, name)

comp = m.Computer()                    # FakeWorker, no devices, pause watcher running
m.FAKE = False                         # arm the guards; every side-effect path is patched above
comp.cap, comp.view = (1920, 1080), (1456, 819)


class Base(unittest.TestCase):
    def setUp(self):
        kw.reset(); OWNER['mods'] = {}; BTN.clear(); comp.held.clear()
        m.PAUSE_FILE.unlink(missing_ok=True)
        comp.screenshot = lambda: [{'type': 'text', 'text': '[shot]'}]

    def tearDown(self):
        m.PAUSE_FILE.unlink(missing_ok=True)

    def balanced(self):
        """Every key we pressed was released again."""
        down = set()
        for c, v, _w in kw.delivered:
            (down.add if v == 1 else down.discard)(c)
        return not down


class FocusPerCombo(Base):
    def test_switch_then_keys_refused(self):
        for spec in ('alt+Tab shift+Insert Return', 'alt+Tab l s Return', 'meta+d l s Return'):
            kw.reset()
            with self.assertRaises(m.ToolError, msg=spec) as cm:
                comp.run({'action': 'key', 'text': spec, 'screenshot': False})
            self.assertIn('last one', str(cm.exception))
            self.assertEqual(kw.presses_in('org.kde.konsole'), [], spec)
            self.assertTrue(self.balanced(), spec)

    def test_switch_alone_and_separate_calls(self):
        comp.run({'action': 'key', 'text': 'alt+Tab', 'screenshot': False})
        self.assertEqual(kw.active, KONSOLE)
        with self.assertRaises(m.ToolError):                       # now a terminal has focus: click-only
            comp.run({'action': 'key', 'text': 'l', 'screenshot': False})

    def test_enter_that_moves_focus_stops_the_rest(self):
        kw.reset(switch_on_return=True)
        with self.assertRaises(m.ToolError) as cm:
            comp.run({'action': 'type', 'text': 'ab\nls\n', 'screenshot': False})
        self.assertIn('terminal', str(cm.exception))
        self.assertEqual(kw.presses_in('org.kde.konsole'), [])
        self.assertEqual(kw.presses_in('firefox'), [30, 48, 28])

    def test_focus_lost_between_check_and_send(self):
        """The owner's own Alt+Tab lands while we wait for their modifier to come up."""
        OWNER['mods'] = {'AT Translated Set 2 keyboard': [56]}
        def owner_lets_go():
            time.sleep(0.2); kw.active, kw.prev = KONSOLE, FIREFOX; OWNER['mods'] = {}
        threading.Thread(target=owner_lets_go).start()
        with self.assertRaises(m.ToolError):
            comp.run({'action': 'key', 'text': 'l s Return', 'screenshot': False})
        self.assertEqual(kw.presses_in('org.kde.konsole'), [])


class MidAction(Base):
    def test_pause_mid_type(self):
        def pause_after(code, value, n=[0]):
            n[0] += value == 1
            if n[0] == 20: m.PAUSE_FILE.write_text('x')
        kw.hooks.append(pause_after)
        with self.assertRaises(m.ToolError) as cm:
            comp.run({'action': 'type', 'text': 'x' * 300, 'screenshot': False})
        self.assertIn('PAUSED', str(cm.exception))
        self.assertLess(len(kw.presses_in('firefox')), 25)
        self.assertTrue(self.balanced())

    def test_pause_mid_key_repeat(self):
        def pause_after(code, value, n=[0]):
            n[0] += value == 1
            if n[0] == 5: m.PAUSE_FILE.write_text('x')
        kw.hooks.append(pause_after)
        with self.assertRaises(m.ToolError):
            comp.run({'action': 'key', 'text': 'a', 'repeat': 100, 'screenshot': False})
        self.assertLess(len(kw.presses_in('firefox')), 8)

    def test_pause_mid_hold_key(self):
        threading.Timer(0.3, lambda: m.PAUSE_FILE.write_text('x')).start()
        t0 = time.monotonic()
        with self.assertRaises(m.ToolError):
            comp.run({'action': 'hold_key', 'text': 'a', 'duration': 5, 'screenshot': False})
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertTrue(self.balanced())

    def test_owner_modifier_mid_type(self):
        def owner_presses(code, value, n=[0]):
            n[0] += value == 1
            if n[0] == 30: OWNER['mods'] = {'AT Translated Set 2 keyboard': [29]}
        kw.hooks.append(owner_presses)
        with self.assertRaises(m.ToolError) as cm:
            comp.run({'action': 'type', 'text': 'x' * 300, 'screenshot': False})
        self.assertIn('owner pressed', str(cm.exception))
        self.assertLess(len(kw.presses_in('firefox')), 45)
        self.assertTrue(self.balanced())


class Buttons(Base):
    def test_left_mouse_up_allowed_while_paused(self):
        comp.held.add('left'); m.PAUSE_FILE.write_text('x')
        out = comp.run({'action': 'left_mouse_up'})
        self.assertIn('Released', out[0]['text'])
        self.assertIn(('left', False), BTN); self.assertNotIn('left', comp.held)

    def test_other_input_refused_while_paused(self):
        m.PAUSE_FILE.write_text('x')
        with self.assertRaises(m.ToolError): comp.run({'action': 'left_click', 'coordinate': [10, 10]})
        self.assertEqual(BTN, [])

    def test_pause_watcher_releases_a_held_button(self):
        comp.held.add('left'); m.PAUSE_FILE.write_text('x')
        end = time.monotonic() + 2
        while 'left' in comp.held and time.monotonic() < end: time.sleep(0.05)
        self.assertNotIn('left', comp.held); self.assertIn(('left', False), BTN)

    def test_pause_during_custom_drag_glide_releases(self):
        """Paused while left_mouse_up glides to its end point: the button still comes up, and Claude is told."""
        comp.held.add('left')
        def glide(self, xy, name='coordinate', steps=12):
            m.PAUSE_FILE.write_text('x'); self._interrupt()
        m.Computer.glide, orig = glide, m.Computer.glide
        try:
            with self.assertRaises(m.ToolError) as cm:
                comp.run({'action': 'left_mouse_up', 'coordinate': [100, 100]})
            self.assertIn('PAUSED', str(cm.exception))
        finally:
            m.Computer.glide = orig
        self.assertIn(('left', False), BTN); self.assertNotIn('left', comp.held)

    def test_drag_with_bad_end_presses_nothing(self):
        with self.assertRaises(m.ToolError) as cm:
            comp.run({'action': 'left_click_drag', 'start_coordinate': [10, 10], 'coordinate': [5000, 10]})
        self.assertIn('coordinate', str(cm.exception)); self.assertEqual(BTN, [])

    def test_screenshot_failure_does_not_fail_the_action(self):
        def boom(): raise m.ToolError('capture backend went away')
        comp.screenshot = boom
        out = comp.run({'action': 'left_click', 'coordinate': [10, 10]})
        self.assertTrue(out[0]['text'].startswith('OK'))
        self.assertIn('follow-up screenshot failed', out[0]['text'])
        self.assertEqual(BTN, [('left', True), ('left', False)])


class Pointer(unittest.TestCase):
    def test_same_spot_twice_is_still_delivered(self):
        class E: EV_ABS, ABS_X, ABS_Y = 3, 0, 1
        state, delivered = {0: 0, 1: 0}, []
        class UI:                                   # kernel input core: a repeated ABS value is dropped
            def write(self, t, c, v):
                if state[c] != v: state[c] = v; delivered.append((c, v))
            def syn(self): pass
        ap = m.AbsPointer.__new__(m.AbsPointer); ap.e, ap.ui = E, UI()
        ap.move(500, 300, 1920, 1080); n = len(delivered)
        ap.move(500, 300, 1920, 1080)
        self.assertGreater(len(delivered), n)                       # something reached libinput again
        self.assertEqual((state[0], state[1]), (ap.last[0], ap.last[1]))   # and it ends exactly on target


class Protocol(unittest.TestCase):
    def test_non_object_requests(self):
        for msg in ([1, 2], 'x', 3, None):
            r = m.handle(msg)
            self.assertEqual(r['error']['code'], -32600, msg)
        r = m.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': [1]})
        self.assertIn('tools', r['result'])


class Clipboard(Base):
    def run_paste(self, types, payload=b'old'):
        calls = []
        def fake_run(cmd, input=None, **k):
            calls.append((cmd, input))
            out = ''
            if cmd[:2] == ['wl-paste', '--list-types']: out = types
            elif cmd[0] == 'wl-paste': out = payload
            return subprocess.CompletedProcess(cmd, 0 if (out or cmd[0] == 'wl-copy') else 1,
                                               out if isinstance(out, (str, bytes)) else '', b'')
        orig = m.subprocess.run; m.subprocess.run = fake_run
        try: comp._paste('😀')
        finally: m.subprocess.run = orig
        return [c for c in calls if c[0][0] == 'wl-copy']

    def test_secret_is_cleared_not_republished(self):
        copies = self.run_paste('text/plain;charset=utf-8\nx-kde-passwordManagerHint\n')
        restores = copies[2:]
        self.assertTrue(restores and all('--clear' in c[0] for c in restores), restores)

    def test_image_restored_with_its_type(self):
        copies = self.run_paste('image/png\ntext/plain\n', payload=b'\x89PNG...')
        self.assertIn((['wl-copy', '--type', 'image/png'], b'\x89PNG...'), copies[2:])

    def test_text_restored(self):
        copies = self.run_paste('text/plain;charset=utf-8\nUTF8_STRING\n', payload=b'hello')
        self.assertIn((['wl-copy', '--type', 'text/plain;charset=utf-8'], b'hello'), copies[2:])


if __name__ == '__main__':
    unittest.main(verbosity=2)
