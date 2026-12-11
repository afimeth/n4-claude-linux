#!/usr/bin/python3
"""Live end-to-end test of n4-dikte on a KDE Plasma Wayland desktop (run it ON the test machine).

  /usr/bin/python3 live_dikte.py --wav speech.wav --expect "dikte testidir" [--out DIR]

The microphone is replaced by a PipeWire null sink (the daemon records its monitor, N4_DIKTE_SOURCE=sink:...), the
speech is a WAV played into that sink, and a uinput test keyboard presses the keys. The daemon is the real one
(evdev push-to-talk, kglobalaccel shortcut, UNIX socket, whisper over HTTP, keymap typer); the transcript must arrive
typed into a harness-owned GTK probe window. Every key the test sends is guarded: the probe must be the active window.
Cleanup: daemon stopped, kglobalaccel entries unregistered, null sink unloaded, probe closed, clipboard restored.
"""
import argparse, json, os, pathlib, re, signal, socket, subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument('--bin', default=str(HERE.parent / 'bin'))
ap.add_argument('--probe', default=os.path.expanduser('~/.local/share/new4/gui-harness/gtkprobe.py'))
ap.add_argument('--wav', required=True)
ap.add_argument('--expect', required=True, help='a phrase the transcript must contain (case-insensitive)')
ap.add_argument('--out', default=None)
A = ap.parse_args()

RUN = pathlib.Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
ENV = dict(os.environ, KDE_SESSION_VERSION='6', XDG_RUNTIME_DIR=str(RUN))
ENV['PATH'] = ':'.join(p for p in ENV.get('PATH', '/usr/bin').split(':') if '.venv' not in p) or '/usr/bin'
ENV.pop('VIRTUAL_ENV', None)
OUT = pathlib.Path(A.out or tempfile.mkdtemp(prefix='n4dikte-live-')); OUT.mkdir(parents=True, exist_ok=True)
SINK = 'n4dikte_test'
RESULTS = []


def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    log(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail else ''))
    return ok


def sh(*argv, timeout=15):
    r = subprocess.run([str(a) for a in argv], capture_output=True, text=True, timeout=timeout, env=ENV)
    return r.stdout.strip()


def kd(*args): return sh('kdotool', *args)


# ---------------------------------------------------------------- snapshot
clip = subprocess.run(['wl-paste', '-n'], capture_output=True, env=ENV, timeout=3)
start_clip = clip.stdout if clip.returncode == 0 else None
default_sink = sh('pactl', 'get-default-sink')
hb = RUN / 'n4-computer.active'; paused = RUN / 'n4-computer.paused'
hb_existed = hb.exists()
log(f'snapshot: default sink {default_sink}; clipboard {len(start_clip) if start_clip is not None else 0} bytes')

cleanup = []
try:
    # ------------------------------------------------------------ fake microphone
    mod = sh('pactl', 'load-module', 'module-null-sink', f'sink_name={SINK}', 'sink_properties=device.description=n4dikte-test')
    cleanup.append(lambda: sh('pactl', 'unload-module', mod))
    time.sleep(0.5)
    if sh('pactl', 'get-default-sink') != default_sink:
        sh('pactl', 'set-default-sink', default_sink)
    check('null sink loaded, default sink unchanged', mod.isdigit() and sh('pactl', 'get-default-sink') == default_sink, f'module {mod}')

    def speak():
        """Play the speech WAV into the fake mic; blocks until it has played."""
        subprocess.run(['pw-play', '--target', SINK, A.wav], env=ENV, timeout=120, check=True)

    # ------------------------------------------------------------ test keyboard (created before the daemon scans)
    from evdev import UInput, ecodes as e
    KEYS = [e.KEY_RIGHTCTRL, e.KEY_LEFTCTRL, e.KEY_LEFTMETA, e.KEY_SPACE, e.KEY_ESC, e.KEY_C, e.KEY_S, e.KEY_A, e.KEY_BACKSPACE]
    kbd = UInput({e.EV_KEY: KEYS}, name='n4-dikte test keyboard', vendor=0x4e34, product=0x0002)
    cleanup.append(kbd.close)
    time.sleep(0.6)
    node = None                                   # kbd.device is None when the node is not readable: find it in sysfs
    for _ in range(20):
        for ev in pathlib.Path('/sys/class/input').glob('event*'):
            try:
                if (ev / 'device' / 'name').read_text().strip() == 'n4-dikte test keyboard': node = f'/dev/input/{ev.name}'
            except OSError: pass
        if node: break
        time.sleep(0.1)
    if not node: raise SystemExit('test keyboard node not found')
    if not os.access(node, os.R_OK):
        # no uaccess rule on this machine: let the daemon read ONLY this throwaway device (the ACL dies with it)
        r = subprocess.run(['sudo', '-n', 'setfacl', '-m', f'u:{os.getuid()}:r', node], capture_output=True, text=True)
        log(f'test keyboard {node}: granted read ACL to this user only', '' if r.returncode == 0 else f'(failed: {r.stderr.strip()})')

    def key(code, down):
        kbd.write(e.EV_KEY, code, 1 if down else 0); kbd.syn()

    def tap(code, hold=0.05):
        key(code, True); time.sleep(hold); key(code, False)

    # ------------------------------------------------------------ probe window (receives the typing)
    LOGP, STATEP, SAVEP = OUT / 'probe-log.jsonl', OUT / 'probe-state.json', OUT / 'probe-save.txt'
    probe = subprocess.Popen(['/usr/bin/python3', A.probe, 'n4dikte-live-probe', LOGP, STATEP, SAVEP, '-'],
                             env=dict(ENV, GDK_BACKEND='wayland'), stdout=subprocess.DEVNULL, stderr=open(OUT / 'probe.err', 'w'),
                             start_new_session=True)
    cleanup.append(lambda: (probe.terminate(), probe.wait(5)))

    def state():
        for _ in range(20):
            try: return json.loads(STATEP.read_text())
            except (OSError, ValueError): time.sleep(0.05)
        raise RuntimeError('probe state unreadable')

    wid = None
    for _ in range(80):
        ids = [l for l in kd('search', '--all', '--pid', probe.pid, '.*').splitlines() if l.startswith('{')]
        ids = [i for i in ids if kd('getwindowpid', i) == str(probe.pid) and kd('getwindowclassname', i) != 'gplasma']
        if ids: wid = ids[0]; break
        time.sleep(0.25)
    if not wid: raise SystemExit('probe window did not appear')
    assert re.fullmatch(r'\{[0-9a-f-]{36}\}', wid)
    kd('kwinscript', '--inline', 'const w = workspace.windowList().find(w => w.internalId == "%s");'
       'if (w && w.normalWindow && w.resourceClass != "gplasma") w.frameGeometry = {x: 300, y: 160, width: 1000, height: 640};' % wid)
    time.sleep(0.6)

    def guard():
        act = kd('getactivewindow')
        if act != wid or not state()['active']:
            raise SystemExit(f'ABORT: active window is {act} ({kd("getwindowname", act)}), not the probe; no key sent')

    def probe_text():
        """Ctrl+S in the probe writes its buffer byte-exact; returns it."""
        guard()
        before = SAVEP.stat().st_mtime_ns if SAVEP.exists() else 0
        key(e.KEY_LEFTCTRL, True); tap(e.KEY_S); key(e.KEY_LEFTCTRL, False)
        for _ in range(60):
            if SAVEP.exists() and SAVEP.stat().st_mtime_ns != before: break
            time.sleep(0.05)
        return SAVEP.read_text(encoding='utf-8') if SAVEP.exists() else ''

    def clear_probe():
        guard()
        key(e.KEY_LEFTCTRL, True); tap(e.KEY_A); key(e.KEY_LEFTCTRL, False); tap(e.KEY_BACKSPACE)
        for _ in range(40):
            if state()['chars'] == 0: return
            time.sleep(0.05)

    def wait_typed(timeout=40):
        """Wait until the probe's text stops growing after something arrived."""
        end = time.monotonic() + timeout; last, stable = -1, 0
        while time.monotonic() < end:
            n = state()['chars']
            if n > 0 and n == last:
                stable += 1
                if stable >= 10: return n         # 10 x 0.1 s unchanged
            else:
                stable = 0
            last = n; time.sleep(0.1)
        return state()['chars']

    # ------------------------------------------------------------ the daemon
    dlog = open(OUT / 'daemon.log', 'w')
    denv = dict(ENV, N4_DIKTE_SOURCE=f'sink:{SINK}', N4_DIKTE_SOUNDS='0', N4_DIKTE_COMPUTER=str(pathlib.Path(A.bin) / 'n4-computer'))
    daemon = subprocess.Popen(['/usr/bin/python3', str(pathlib.Path(A.bin) / 'n4-dikte'), 'daemon'], env=denv,
                              stdout=dlog, stderr=subprocess.STDOUT, start_new_session=True)

    def stop_daemon():
        if daemon.poll() is None:
            daemon.send_signal(signal.SIGTERM)
            try: daemon.wait(8)
            except subprocess.TimeoutExpired: daemon.kill()
    cleanup.append(stop_daemon)
    for comp, act in (('n4-dikte', 'push-to-talk'), ('n4-dikte', 'computer-pause')):
        cleanup.append(lambda c=comp, a=act: sh('gdbus', 'call', '--session', '-d', 'org.kde.kglobalaccel', '-o', '/kglobalaccel',
                                                '-m', 'org.kde.KGlobalAccel.unregister', c, a))

    def ctl(cmd):
        s = socket.socket(socket.AF_UNIX); s.settimeout(5)
        s.connect(str(RUN / 'n4-dikte.sock')); s.sendall((cmd + '\n').encode())
        data = s.recv(65536).decode(); s.close()
        return data.strip()

    for _ in range(100):
        if (RUN / 'n4-dikte.sock').exists():
            try:
                st = ctl('status'); break
            except OSError: pass
        time.sleep(0.1)
    else:
        raise SystemExit('daemon did not come up; see ' + str(OUT / 'daemon.log'))
    time.sleep(1.0)
    check('daemon up, socket answers status', st, st[:160])
    dl = (OUT / 'daemon.log').read_text()
    reg = [l for l in dl.splitlines() if 'shortcut push-to-talk' in l]
    check('daemon registered the KDE shortcut (kglobalaccel)', reg and 'NONE' not in reg[-1], reg[-1][:140] if reg else dl[-200:])
    check('daemon watches the test keyboard', 'n4-dikte test keyboard' in dl, '')

    want = A.expect.lower()

    # ------------------------------------------------------------ A. hold Right Ctrl = talk
    clear_probe(); guard()
    key(e.KEY_RIGHTCTRL, True); time.sleep(0.1)
    speak(); time.sleep(0.4)
    key(e.KEY_RIGHTCTRL, False)
    t_rel = time.monotonic()
    n = wait_typed()
    t_done = time.monotonic() - t_rel - 1.0         # minus the stability window
    txt = probe_text()
    check('hold Right Ctrl: transcript typed into the focused window', want in txt.lower(), f'{n} chars, ~{t_done:.1f} s after release: {txt[:90]!r}')
    check('transcript ends with the suffix space', txt.endswith(' '), repr(txt[-10:]))

    # ------------------------------------------------------------ B. double-tap = hands-free, tap again = done
    clear_probe(); guard()
    tap(e.KEY_RIGHTCTRL); time.sleep(0.08); tap(e.KEY_RIGHTCTRL)
    time.sleep(0.3)
    stB = ctl('status')
    speak(); time.sleep(0.4)
    guard(); tap(e.KEY_RIGHTCTRL)
    n = wait_typed(); txt = probe_text()
    check('double-tap latches hands-free mode', 'latched' in stB or 'recording' in stB, stB[:120])
    check('hands-free: tap again types the transcript', want in txt.lower(), f'{n} chars: {txt[:80]!r}')

    # ------------------------------------------------------------ C. a chord (Right Ctrl + C) aborts
    clear_probe(); guard()
    key(e.KEY_RIGHTCTRL, True); time.sleep(0.5)
    tap(e.KEY_C); time.sleep(0.2)
    key(e.KEY_RIGHTCTRL, False)
    time.sleep(3.0)
    check('chord Right Ctrl+C aborts: nothing typed', state()['chars'] == 0, f'chars={state()["chars"]}; {ctl("status")[:80]}')

    # ------------------------------------------------------------ D. KDE shortcut Meta+Space (kglobalaccel press/release)
    clear_probe(); guard()
    key(e.KEY_LEFTMETA, True); key(e.KEY_SPACE, True); time.sleep(0.1)
    speak(); time.sleep(0.4)
    key(e.KEY_SPACE, False); key(e.KEY_LEFTMETA, False)
    n = wait_typed(); txt = probe_text()
    check('hold Meta+Space (kglobalaccel): transcript typed', want in txt.lower(), f'{n} chars: {txt[:80]!r}')

    # ------------------------------------------------------------ E. silence: nothing typed
    clear_probe(); guard()
    key(e.KEY_RIGHTCTRL, True); time.sleep(2.0); key(e.KEY_RIGHTCTRL, False)
    time.sleep(4.0)
    check('2 s of silence types nothing', state()['chars'] == 0, f'chars={state()["chars"]}')

    # ------------------------------------------------------------ F. triple Esc pauses computer use (only while it is active)
    hb.touch(); paused.unlink(missing_ok=True)
    guard()
    for _ in range(3): tap(e.KEY_ESC); time.sleep(0.12)
    for _ in range(30):
        if paused.exists(): break
        time.sleep(0.1)
    check('triple Esc while computer use is active -> paused', paused.exists())
    sh('/usr/bin/python3', pathlib.Path(A.bin) / 'n4-computer', 'resume')
    check('n4-computer resume clears it', not paused.exists())
    os.utime(hb, (time.time() - 600, time.time() - 600))      # computer use idle for 10 min
    for _ in range(3): tap(e.KEY_ESC); time.sleep(0.12)
    time.sleep(1.0)
    check('triple Esc with computer use idle does nothing', not paused.exists())

    # ------------------------------------------------------------ G. socket control: toggle on/off
    clear_probe(); guard()
    r1 = ctl('toggle'); time.sleep(0.2)
    speak(); time.sleep(0.4)
    guard(); r2 = ctl('toggle')
    n = wait_typed(); txt = probe_text()
    check('socket toggle on/off dictates', want in txt.lower(), f'{r1[:40]} / {r2[:40]} -> {txt[:60]!r}')
finally:
    for f in reversed(cleanup):
        try: f()
        except Exception as ex: log('cleanup:', ex)
    if not hb_existed: hb.unlink(missing_ok=True)
    paused.unlink(missing_ok=True)
    now = subprocess.run(['wl-paste', '-n'], capture_output=True, env=ENV, timeout=3)
    if (now.stdout if now.returncode == 0 else None) != start_clip and start_clip is not None:
        subprocess.run(['wl-copy'], input=start_clip, env=ENV, timeout=3); log('clipboard restored by the test')
    left = sh('pactl', 'list', 'short', 'modules')
    log('null sink gone' if SINK not in left else 'WARNING: null sink still loaded', '| default sink', sh('pactl', 'get-default-sink'))

fails = [n for n, ok, _ in RESULTS if not ok]
log(f'{len(RESULTS) - len(fails)}/{len(RESULTS)} passed; artifacts in {OUT}')
for n in fails: log('  failed:', n)
sys.exit(1 if fails else 0)
