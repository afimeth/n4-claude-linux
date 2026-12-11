#!/usr/bin/env python3
"""State-machine tests for n4-dikte with fake recorder / whisper / typer (no audio, no input, no network)."""
import importlib.machinery, importlib.util, os, pathlib, sys, tempfile, threading, time, types, unittest

BIN = pathlib.Path(__file__).resolve().parent.parent / 'bin' / 'n4-dikte'
os.environ['XDG_RUNTIME_DIR'] = tempfile.mkdtemp()
os.environ['N4_DIKTE_SOUNDS'] = '0'
loader = importlib.machinery.SourceFileLoader('n4dikte', str(BIN))
spec = importlib.util.spec_from_loader('n4dikte', loader)
m = importlib.util.module_from_spec(spec); loader.exec_module(m)
REAL_TYPE_TEXT = m.type_text
m.subprocess.Popen = lambda *a, **k: None          # no real notify-send from computer_pause() in tests


class FakeRec:
    def __init__(self): self.p = None; self.t0 = 0; self.starts = 0; self.stops = 0
    def start(self): self.p = True; self.t0 = time.monotonic(); self.starts += 1
    def stop(self):
        dur = time.monotonic() - self.t0; self.p = None; self.stops += 1
        n = int(m.RATE * max(dur, 0))
        import array, math
        pcm = array.array('h', [int(8000 * math.sin(i / 7)) for i in range(n)]).tobytes()   # loud tone = "speech"
        return pcm, dur
    @property
    def active(self): return self.p is not None


class FakeFb:
    def __init__(self): self.nid = None; self.events = []
    def beep(self, name): self.events.append(('beep', name))
    def notify(self, title, *a, **k): self.events.append(('notify', title)); self.nid = 1
    def done(self, title, *a, **k): self.events.append(('done', title)); self.nid = None


class T(unittest.TestCase):
    def setUp(self):
        self.typed = []
        m.prewarm = lambda: None
        m.active_window_id = lambda: None
        m.transcribe = lambda wav, **k: ('merhaba dünya', 'turkish')
        m.type_text = lambda text: self.typed.append(text) or 'fake'
        self.clip = []
        m.to_clipboard = lambda text: self.clip.append(text) or True
        self.d = m.Dikte(); self.d.rec = FakeRec(); self.d.fb = FakeFb()

    def wait_idle(self, timeout=3):
        end = time.monotonic() + timeout
        while self.d.state != 'idle' and time.monotonic() < end: time.sleep(0.01)

    def test_hold_dictates(self):
        self.d.ptt_press(); time.sleep(0.6); self.d.ptt_release(); self.wait_idle()
        self.assertEqual(self.typed, ['merhaba dünya '])
        self.assertIn(('beep', 'start'), self.d.fb.events)

    def test_single_tap_does_nothing(self):
        self.d.ptt_press(); time.sleep(0.05); self.d.ptt_release()
        time.sleep(0.6)
        self.assertEqual(self.d.state, 'idle'); self.assertEqual(self.typed, [])
        self.assertNotIn(('beep', 'start'), self.d.fb.events)     # silent: no beep for a plain tap

    def test_double_tap_latches_then_press_finishes(self):
        for _ in range(2):
            self.d.ptt_press(); time.sleep(0.05); self.d.ptt_release(); time.sleep(0.05)
        self.assertEqual(self.d.state, 'latched')
        time.sleep(0.6)
        self.d.ptt_press(); time.sleep(0.05); self.d.ptt_release(); self.wait_idle()
        self.assertEqual(self.typed, ['merhaba dünya '])

    def test_chord_aborts(self):
        self.d.ptt_press(); time.sleep(0.1); self.d.ptt_abort(); self.d.ptt_release()
        time.sleep(0.4)
        self.assertEqual(self.d.state, 'idle'); self.assertEqual(self.typed, [])

    def test_short_hold_after_announce_threshold_is_dictation(self):
        self.d.ptt_press(); time.sleep(0.45); self.d.ptt_release(); self.wait_idle()
        self.assertEqual(len(self.typed), 1)

    def test_hallucination_filter(self):
        self.assertEqual(m.clean(' Altyazı M.K.\n'), '')
        self.assertEqual(m.clean('İzlediğiniz için teşekkürler.'), '')
        self.assertEqual(m.clean('[BLANK_AUDIO]'), '')
        self.assertEqual(m.clean('- Merhaba (müzik) dünya'), 'Merhaba dünya')
        self.assertEqual(m.clean('Altyazı konusunu konuşalım'), 'Altyazı konusunu konuşalım')
        self.assertEqual(m.clean('Codex ile sunucu üzerinde test yaptık'), 'Codex ile sunucu üzerinde test yaptık')
        # VAD on (default): silence never reaches whisper, so these are real speech and are kept
        self.assertEqual(m.clean(' 3, 2, 1'), '3, 2, 1')
        self.assertEqual(m.clean(' Thank you.'), 'Thank you.')
        self.assertEqual(m.clean('Codex'), 'Codex')
        # VAD off (server without -vm): noise comes back as counting / leaked prompt words / "thank you"
        m.VAD['on'] = False
        try:
            self.assertEqual(m.clean(' 4, Claude, Codex, Plasma, Wayland'), '')
            self.assertEqual(m.clean(' 3, 2, 1'), '')
            self.assertEqual(m.clean(' Thank you.'), '')
            self.assertEqual(m.clean('Codex ile sunucu üzerinde test yaptık'), 'Codex ile sunucu üzerinde test yaptık')
        finally:
            m.VAD['on'] = True

    def test_evdev_sequences(self):
        calls = []
        fake = types.SimpleNamespace(ptt_press=lambda: calls.append('press'), ptt_release=lambda: calls.append('release'),
                                     ptt_abort=lambda: calls.append('abort'))
        ev = m.EvdevHotkeys.__new__(m.EvdevHotkeys)
        from evdev import ecodes
        ev.ec = ecodes; ev.key = ecodes.KEY_RIGHTCTRL; ev.dikte = fake
        ev.devs = {}; ev.down = set(); ev.trigger_down = False; ev.chord = False; ev.esc = []
        # plain hold
        ev.on_key(ecodes.KEY_RIGHTCTRL, 1); ev.on_key(ecodes.KEY_RIGHTCTRL, 2); ev.on_key(ecodes.KEY_RIGHTCTRL, 0)
        # RightCtrl + C = shortcut -> abort, no release
        ev.on_key(ecodes.KEY_RIGHTCTRL, 1); ev.on_key(ecodes.KEY_C, 1); ev.on_key(ecodes.KEY_C, 0); ev.on_key(ecodes.KEY_RIGHTCTRL, 0)
        # Shift held first, then RightCtrl: not ours at all
        ev.on_key(ecodes.KEY_LEFTSHIFT, 1); ev.on_key(ecodes.KEY_RIGHTCTRL, 1); ev.on_key(ecodes.KEY_RIGHTCTRL, 0); ev.on_key(ecodes.KEY_LEFTSHIFT, 0)
        self.assertEqual(calls, ['press', 'release', 'press', 'abort'])


    # ---- review round 1 (2026-12-08)
    def hold(self, secs=0.6):
        self.d.ptt_press(); time.sleep(secs); self.d.ptt_release()

    def test_cancel_while_transcribing_drops_the_text(self):
        m.transcribe = lambda wav, **k: (time.sleep(0.4), ('merhaba dünya', 'turkish'))[1]
        self.hold(); time.sleep(0.1)
        self.assertEqual(self.d.state, 'transcribing')
        self.d.cancel(); self.wait_idle()
        self.assertEqual(self.typed, []); self.assertEqual(self.clip, [])
        self.assertEqual(self.d.last['method'], 'cancelled')

    def test_focus_moved_while_whisper_worked_goes_to_clipboard(self):
        ids = iter(['{win-a}', '{win-b}'])
        m.active_window_id = lambda: next(ids, '{win-b}')
        self.hold(); self.wait_idle()
        self.assertEqual(self.typed, []); self.assertEqual(self.clip, ['merhaba dünya'])

    def test_same_window_types(self):
        m.active_window_id = lambda: '{win-a}'
        self.hold(); self.wait_idle()
        self.assertEqual(self.typed, ['merhaba dünya ']); self.assertEqual(self.clip, [])

    def test_watchdog_never_types_blind(self):
        old = m.MAX_S; m.MAX_S = 0.5
        try:
            for _ in range(2):                               # double-tap: hands-free, then never finished
                self.d.ptt_press(); time.sleep(0.05); self.d.ptt_release(); time.sleep(0.05)
            self.assertEqual(self.d.state, 'latched')
            time.sleep(0.8); self.wait_idle()
        finally:
            m.MAX_S = old
        self.assertEqual(self.typed, []); self.assertEqual(self.clip, ['merhaba dünya'])

    def test_typing_failure_keeps_the_transcript(self):
        def broken(text): raise RuntimeError('uinput gone')
        m.type_text = broken
        self.hold(); self.wait_idle()
        self.assertEqual(self.clip, ['merhaba dünya'])

    def test_key_pressed_while_typing_stops_and_keeps_the_rest(self):
        class Interrupted(Exception): pass
        ev = types.SimpleNamespace(down=set(), trigger_down=False, devs={'kbd': 1})
        sent = []
        class Engine:
            def type_text(self, chunk, abort=None):
                if abort and abort(): raise Interrupted()
                sent.append(chunk); ev.down.add(30)          # the owner hits a key right after the first word
                return ['native-keycode']
        old = (m.EVDEV, dict(m._engine), m.DRY)
        m.EVDEV = ev; m._engine.update({'c': Engine(), 'failed': False, 'mod': types.SimpleNamespace(Interrupted=Interrupted)})
        m.DRY = False
        try:
            with self.assertRaises(m.KeptOnClipboard):
                REAL_TYPE_TEXT('merhaba güzel dünya ')
        finally:
            m.EVDEV, m.DRY = old[0], old[2]; m._engine.clear(); m._engine.update(old[1])
        self.assertEqual(sent, ['merhaba ']); self.assertEqual(self.clip, ['güzel dünya '])

    def test_trigger_key_counts_as_a_touch(self):
        old = m.EVDEV
        try:
            m.EVDEV = types.SimpleNamespace(down=set(), trigger_down=True, devs={})
            self.assertTrue(m.keyboard_touched())
            m.EVDEV = types.SimpleNamespace(down=set(), trigger_down=False, devs={})
            self.assertFalse(m.keyboard_touched())
        finally:
            m.EVDEV = old

    def test_kill_switch_only_pauses(self):
        f = m.RUNTIME / 'n4-computer.paused'; f.unlink(missing_ok=True)
        m.computer_pause(); self.assertTrue(f.exists())
        m.computer_pause(); self.assertTrue(f.exists())          # pressed twice in a panic: still paused
        f.unlink()

    def test_esc_cancels_while_transcribing(self):
        from evdev import ecodes
        calls = []
        fake = types.SimpleNamespace(state='transcribing', cancel=lambda: calls.append('cancel'))
        ev = m.EvdevHotkeys.__new__(m.EvdevHotkeys)
        ev.ec = ecodes; ev.key = ecodes.KEY_RIGHTCTRL; ev.dikte = fake
        ev.devs = {}; ev.down = set(); ev.trigger_down = False; ev.chord = False; ev.esc = []
        ev.on_key(ecodes.KEY_ESC, 1); ev.on_key(ecodes.KEY_ESC, 0)
        fake.state = 'typing'
        ev.on_key(ecodes.KEY_ESC, 1); ev.on_key(ecodes.KEY_ESC, 0)
        self.assertEqual(calls, ['cancel'])

    def test_vad_off_filter_still_strict(self):
        m.VAD['on'] = False
        try: self.assertEqual(m.clean('Thank you.'), '')
        finally: m.VAD['on'] = True

if __name__ == '__main__':
    unittest.main(verbosity=2)
