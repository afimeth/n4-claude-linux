#!/usr/bin/python3
"""Live end-to-end test of n4-computer on a KDE Plasma Wayland desktop (run it ON the test machine).

  /usr/bin/python3 live_kde.py [--bin PATH] [--out DIR] [--keep]

Opens a harness-owned GTK4 probe window (a plain TextView that logs every event and dumps its state every 50 ms),
drives it ONLY through the n4-computer MCP server over stdio, exactly like Claude Desktop would, and checks each
action against the probe's own view of the world (cursor offset, selection, scroll offset, shortcut log, saved file).
Every keyboard action is guarded: if the probe window is not the active window, the test aborts before sending.
At the end the probe is closed, the pointer goes back where it was and the clipboard is restored.
Needs: kdotool, the gui-harness gtkprobe.py, a running KWin session. Exit code 0 = all checks passed.
"""
import argparse, base64, io, json, os, pathlib, re, subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument('--bin', default=str(HERE.parent / 'bin' / 'n4-computer'))
ap.add_argument('--probe', default=os.path.expanduser('~/.local/share/new4/gui-harness/gtkprobe.py'))
ap.add_argument('--out', default=None)
ap.add_argument('--keep', action='store_true', help='leave the probe window open')
A = ap.parse_args()

RUN = pathlib.Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
ENV = dict(os.environ, KDE_SESSION_VERSION='6', XDG_RUNTIME_DIR=str(RUN))
ENV['PATH'] = ':'.join(p for p in ENV.get('PATH', '/usr/bin').split(':') if '.venv' not in p) or '/usr/bin'
ENV.pop('VIRTUAL_ENV', None)
OUT = pathlib.Path(A.out or tempfile.mkdtemp(prefix='n4cl-live-'))
OUT.mkdir(parents=True, exist_ok=True)
RESULTS = []


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    log(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail else ''))
    return ok


def sh(*argv, check_rc=False, timeout=10, input=None):
    r = subprocess.run([str(a) for a in argv], capture_output=True, text=True, timeout=timeout, env=ENV, input=input)
    if check_rc and r.returncode: raise RuntimeError(f'{argv[0]}: {r.stderr.strip()}')
    return r.stdout.strip()


def kd(*args):
    return sh('kdotool', *args)


# ---------------------------------------------------------------- snapshot (restored at the end)
def telemetry():
    try: return json.loads((RUN / 'new4-kwin-pointer.json').read_text())
    except (OSError, ValueError): return None


def mouse_location():
    m = re.search(r'x:(-?\d+) y:(-?\d+)', kd('getmouselocation'))
    return (int(m[1]), int(m[2])) if m else None


start_ptr = mouse_location()
clip = subprocess.run(['wl-paste', '-n'], capture_output=True, env=ENV, timeout=3)
start_clip = clip.stdout if clip.returncode == 0 else None
log(f'snapshot: pointer={start_ptr} clipboard={"%d bytes" % len(start_clip) if start_clip is not None else "empty"}')

# ---------------------------------------------------------------- probe window
INIT = 'alfa bravo charlie delta echo foxtrot golf hotel\nfoxtrot golf hotel india juliet\n' + ''.join(
    f'satır {i} — kaydırma testi için dolgu metni\n' for i in range(1, 61))
(OUT / 'init.txt').write_text(INIT, encoding='utf-8')
LOGP, STATEP, SAVEP = OUT / 'probe-log.jsonl', OUT / 'probe-state.json', OUT / 'probe-save.txt'
probe = subprocess.Popen(['/usr/bin/python3', A.probe, 'n4cl-live-probe', LOGP, STATEP, SAVEP, OUT / 'init.txt'],
                         env=dict(ENV, GDK_BACKEND='wayland'), stdout=subprocess.DEVNULL, stderr=open(OUT / 'probe.err', 'w'),
                         start_new_session=True)


def state():
    for _ in range(20):
        try: return json.loads(STATEP.read_text())
        except (OSError, ValueError): time.sleep(0.05)
    raise RuntimeError('probe state unreadable')


def wait_state(pred, timeout=3.0):
    end = time.monotonic() + timeout; s = None
    while time.monotonic() < end:
        s = state()
        if pred(s): return s
        time.sleep(0.05)
    return s


def events(kind=None, since=0.0):
    if not LOGP.exists(): return []
    ev = [json.loads(l) for l in LOGP.read_text().splitlines() if l.strip()]
    return [e for e in ev if (kind is None or e['kind'] == kind) and e['t'] >= since]


wid = None
for _ in range(80):
    ids = [l for l in kd('search', '--all', '--pid', probe.pid, '.*').splitlines() if l.startswith('{')]
    ids = [i for i in ids if kd('getwindowpid', i) == str(probe.pid) and kd('getwindowclassname', i) != 'gplasma']
    if ids: wid = ids[0]; break
    time.sleep(0.25)
if not wid: sys.exit('probe window did not appear')
# one frameGeometry assignment (kdotool windowmove is broken on KWin 6.8)
assert re.fullmatch(r'\{[0-9a-f-]{36}\}', wid)
kd('kwinscript', '--inline', 'const w = workspace.windowList().find(w => w.internalId == "%s");'
   'if (w && w.normalWindow && w.resourceClass != "gplasma") w.frameGeometry = {x: 300, y: 160, width: 1000, height: 640};' % wid)
time.sleep(0.6)
log('probe window', wid, kd('getwindowgeometry', wid).replace('\n', ' '))

# ---------------------------------------------------------------- MCP client
srv = subprocess.Popen(['/usr/bin/python3', A.bin], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=open(OUT / 'server.err', 'w'), env=ENV)
_n = 0


def rpc(method, params=None):
    global _n
    _n += 1
    srv.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': _n, 'method': method, 'params': params or {}}) + '\n').encode())
    srv.stdin.flush()
    while True:
        line = srv.stdout.readline()
        if not line: raise RuntimeError('server closed stdout (see server.err)')
        r = json.loads(line)
        if r.get('id') == _n: return r


def call(tool, **args):
    t0 = time.monotonic()
    r = rpc('tools/call', {'name': tool, 'arguments': args})['result']
    ms = round((time.monotonic() - t0) * 1000)
    text = ' | '.join(c['text'] for c in r['content'] if c['type'] == 'text')
    for i, c in enumerate(c for c in r['content'] if c['type'] == 'image'):
        (OUT / f'{_n:03d}-{tool}-{i}.jpg').write_bytes(base64.b64decode(c['data']))
    if r.get('isError'): log(f'  {tool} -> ERROR {text}')
    return r, text, ms


init = rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'live_kde', 'version': '1'}})
srv.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); srv.stdin.flush()
check('initialize', init['result']['serverInfo']['name'] == 'n4-computer', init['result']['serverInfo'])
r, text, ms = call('screenshot')
m = re.search(r'Screenshot (\d+)x(\d+) px .*screen (\d+)x(\d+)', text)
check('screenshot', not r.get('isError') and m, f'{ms} ms: {text[:110]}')
VW, VH, SW, SH = map(int, m.groups())
FX, FY = VW / SW, VH / SH


def view(gx, gy):
    """Global screen point -> screenshot coordinates (exact floats, so the server maps back to the same pixel)."""
    return [gx * FX, gy * FY]


# calibrate window coords <-> global coords through the probe's own pointer report
offs = []
for gx, gy in ((640, 400), (900, 560)):
    call('mouse_move', coordinate=view(gx, gy), screenshot=False)
    s = wait_state(lambda s: s['pointer'][0] is not None and abs(s['pointer'][0] - (gx - 300)) < 60)
    offs.append((round(gx - s['pointer'][0]), round(gy - s['pointer'][1])))
check('pointer calibration consistent', offs[0] == offs[1], f'offsets {offs}')
OFF = offs[0]


def text_xy(line, col, frac=0.5):
    s = state(); g = s['geo']
    return OFF[0] + g['x0'] + (col + frac) * g['cw'], OFF[1] + g['y0'] + (line + 0.5) * g['lh']


def guard():
    """Refuse to send keys unless the probe is the active window."""
    act = kd('getactivewindow')
    if act != wid or not state()['active']:
        raise SystemExit(f'ABORT: active window is {act} ({kd("getwindowname", act)}), not the probe; nothing was typed')


# ---------------------------------------------------------------- 1. absolute pointer accuracy
errs = []
for gx, gy in ((420, 230), (777, 333), (1001, 601), (1288, 777), (555, 700)):
    r, text, ms = call('mouse_move', coordinate=view(gx, gy), screenshot=False)
    time.sleep(0.15)
    loc = mouse_location(); tel = telemetry()
    s = wait_state(lambda s: s['pointer'][0] is not None and abs(s['pointer'][0] + OFF[0] - gx) < 2)
    errs.append(max(abs(loc[0] - gx), abs(loc[1] - gy), abs(s['pointer'][0] + OFF[0] - gx), abs(s['pointer'][1] + OFF[1] - gy)))
check('abs pointer lands on the exact pixel (kdotool + probe)', max(errs) <= 1, f'max error {max(errs)} px over {len(errs)} targets')
r, text, ms = call('cursor_position')
cm = re.search(r'\((\-?[\d.]+), (\-?[\d.]+)\)', text) or re.search(r'(\-?[\d.]+)\s*,\s*(\-?[\d.]+)', text)
if cm:
    cx, cy = float(cm[1]), float(cm[2])
    check('cursor_position reports the last target in screenshot space', abs(cx - 555 * FX) <= 1.5 and abs(cy - 700 * FY) <= 1.5,
          f'{text}  expected ({555 * FX:.1f}, {700 * FY:.1f})')
else:
    check('cursor_position parses', False, text)

# ---------------------------------------------------------------- 2. clicks
x, y = text_xy(0, 11, 0.2)
call('left_click', coordinate=view(x, y), screenshot=False)
s = wait_state(lambda s: s['cursor'] == 11)
check('left_click puts the caret before "charlie"', s['cursor'] == 11, f'cursor={s["cursor"]}')
x, y = text_xy(0, 26)
call('left_click', coordinate=view(x, y), screenshot=False)
call('left_click', coordinate=view(x, y), screenshot=False)
s = wait_state(lambda s: s['sel'] != '', timeout=1.0)
check('two separate left_clicks on one word do not merge into a double click', s['sel'] == '', repr(s['sel']))
x, y = text_xy(0, 21)
call('double_click', coordinate=view(x, y), screenshot=False)
s = wait_state(lambda s: s['sel'] == 'delta')
check('double_click selects the word "delta"', s['sel'] == 'delta', repr(s['sel']))
x, y = text_xy(1, 10)
call('triple_click', coordinate=view(x, y), screenshot=False)
s = wait_state(lambda s: s['sel'].startswith('foxtrot golf hotel india juliet'))
check('triple_click selects the line', s['sel'].rstrip('\n') == 'foxtrot golf hotel india juliet', repr(s['sel']))
x0, y0 = text_xy(0, 5, 0.15); x1, y1 = text_xy(0, 24, 0.15)
call('left_click_drag', start_coordinate=view(x0, y0), coordinate=view(x1, y1), screenshot=False)
s = wait_state(lambda s: s['sel'] == 'bravo charlie delta')
check('left_click_drag selects "bravo charlie delta"', s['sel'] == 'bravo charlie delta', repr(s['sel']))
x0, y0 = text_xy(1, 0, 0.15); x1, y1 = text_xy(1, 7, 0.15)
call('left_mouse_down', coordinate=view(x0, y0), screenshot=False)
call('mouse_move', coordinate=view(x1, y1), screenshot=False)
call('left_mouse_up', screenshot=False)
s = wait_state(lambda s: s['sel'] == 'foxtrot')
check('left_mouse_down + mouse_move + left_mouse_up selects "foxtrot"', s['sel'] == 'foxtrot', repr(s['sel']))
t0 = time.time()
x, y = text_xy(3, 5)
call('right_click', coordinate=view(x, y), screenshot=False)
time.sleep(0.4)
rc = [e for e in events('press', t0) if e.get('button') == 3]
r, text, ms = call('screenshot')            # visual record of the context menu
guard()
call('key', text='Escape', screenshot=False)
check('right_click reaches the window as button 3', rc, f'{len(rc)} press events')
t0 = time.time()
call('middle_click', coordinate=view(*text_xy(5, 3)), screenshot=False)
time.sleep(0.3)
check('middle_click reaches the window as button 2', [e for e in events('press', t0) if e.get('button') == 2])
t0 = time.time()
call('left_click', coordinate=view(*text_xy(2, 3)), text='shift', screenshot=False)
s = wait_state(lambda s: s['sel'] != '')
check('left_click with text="shift" extends the selection', s['sel'] != '', f'{len(s["sel"])} chars selected')

# ---------------------------------------------------------------- 3. scroll
call('left_click', coordinate=view(*text_xy(0, 0, 0.1)), screenshot=False)
v0 = state()['vadj']
cx, cy = text_xy(10, 20)
call('scroll', coordinate=view(cx, cy), scroll_direction='down', scroll_amount=3, screenshot=False)
s = wait_state(lambda s: s['vadj'] > v0 + 100)
check('scroll down 3 notches', s['vadj'] > v0 + 100, f'vadj {v0} -> {s["vadj"]}')
v1 = s['vadj']
call('scroll', coordinate=view(cx, cy), scroll_direction='up', scroll_amount=3, screenshot=False)
s = wait_state(lambda s: s['vadj'] < v1 - 100)
check('scroll up 3 notches', s['vadj'] < v1 - 100, f'vadj {v1} -> {s["vadj"]}')
t0 = time.time()
call('scroll', coordinate=view(cx, cy), scroll_direction='right', scroll_amount=2, screenshot=False)
time.sleep(0.4)
hs = [e for e in events('scroll', t0) if e.get('dx', 0) > 0]
check('scroll right reaches the window as horizontal wheel', hs, f'{len(hs)} events')
call('scroll', coordinate=view(cx, cy), scroll_direction='left', scroll_amount=2, screenshot=False)

# ---------------------------------------------------------------- 4. keys (TR-Q aware)
guard()
for combo, want in (('ctrl+i', 'ctrl+i'), ('ctrl+shift+i', 'ctrl+shift+i'), ('ctrl+t', 'ctrl+t'), ('ctrl+shift+t', 'ctrl+shift+t')):
    t0 = time.time()
    call('key', text=combo, screenshot=False)
    time.sleep(0.25)
    got = [e['name'] for e in events('shortcut', t0)]
    check(f'key "{combo}" fires the {want} shortcut', want in got, f'shortcuts seen: {got}')
call('left_click', coordinate=view(*text_xy(0, 0, 0.1)), screenshot=False)
guard()
r, text, ms = call('key', text='Down', repeat=3, screenshot=False)
s = wait_state(lambda s: s['cursor'] == INIT.index('satır 2'))
check('key Down repeat=3 moves three lines', s['cursor'] == INIT.index('satır 2'), f'cursor={s["cursor"]} want {INIT.index("satır 2")}')
t0 = time.time()
r, text, ms = call('hold_key', text='shift', duration=0.4, screenshot=False)
time.sleep(0.2)
check('hold_key shift for 0.4 s', not r.get('isError') and ms >= 380, f'{ms} ms')

# ---------------------------------------------------------------- 5. typing (Turkish + symbols + newline/tab + emoji fallback)
guard()
call('key', text='ctrl+a', screenshot=False)
s = wait_state(lambda s: s['sel'] and len(s['sel']) == s['chars'])
check('ctrl+a selects everything', s['sel'] and len(s['sel']) == s['chars'], f'{len(s["sel"])} of {s["chars"]}')
TEXT = ('Merhaba dünya: ğüşıöç İĞÜŞÖÇ @#{}[]|\\~ \'tek\' "çift" <>%&*()=?_-+;:,.!$^`\n'
        'İkinci satır\tsekme ve son: Iı İi')
guard()
r, text, ms = call('type', text=TEXT, screenshot=False)
check('type Turkish text (keycode path)', not r.get('isError'), f'{ms} ms, {text[:80]}')
guard()
r, text, ms = call('type', text=' emoji: 🙂 ✓', screenshot=False)
check('type emoji (clipboard fallback)', not r.get('isError') and 'clipboard' in text, f'{ms} ms, {text[:90]}')
time.sleep(0.6)
guard()
t0 = time.time()
call('key', text='ctrl+s', screenshot=False)
for _ in range(40):
    if events('saved', t0): break
    time.sleep(0.05)
saved = SAVEP.read_text(encoding='utf-8') if SAVEP.exists() else ''
want = TEXT + ' emoji: 🙂 ✓'
check('saved buffer is byte-exact', saved == want, 'OK' if saved == want else f'got {saved!r}')
after = subprocess.run(['wl-paste', '-n'], capture_output=True, env=ENV, timeout=3)
check('clipboard restored after the emoji paste', (after.stdout if after.returncode == 0 else None) == start_clip,
      f'{len(after.stdout) if after.returncode == 0 else 0} bytes now')

# ---------------------------------------------------------------- 6. zoom, wait, pause
r, text, ms = call('zoom', region=[a * f for a, f in zip((300, 160, 980, 540), (FX, FY, FX, FY))])
imgs = sorted(OUT.glob(f'{_n:03d}-zoom-*.jpg'))
if imgs:
    from PIL import Image
    zw, zh = Image.open(imgs[0]).size
    check('zoom returns a close-up image', not r.get('isError') and zw >= 680, f'{zw}x{zh}, {ms} ms')
else:
    check('zoom returns an image', False, text)
r, text, ms = call('wait', duration=0.5)
check('wait 0.5 s (returns a screenshot)', not r.get('isError') and ms >= 480, f'{ms} ms')
sh('/usr/bin/python3', A.bin, 'pause')
r, text, ms = call('left_click', coordinate=view(*text_xy(0, 0)), screenshot=False)
check('pause blocks input actions', r.get('isError') and 'PAUSED' in text, text[:80])
r2, text2, _ = call('screenshot')
check('pause still allows screenshots', not r2.get('isError'))
sh('/usr/bin/python3', A.bin, 'resume')
r, text, ms = call('left_click', coordinate=view(*text_xy(0, 0)), screenshot=False)
check('resume re-enables input', not r.get('isError'), text[:60])

# ---------------------------------------------------------------- 7. safety: focus guard, owner's modifiers, SIGKILL
# a terminal gets clicks but no keys (the guard refuses before anything is sent)
term = subprocess.Popen(['foot', '--title', 'n4cl-guard-term', '--app-id', 'foot'], env=ENV, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, start_new_session=True)
for _ in range(60):
    if kd('getactivewindow', 'getwindowclassname').startswith('foot'): break
    time.sleep(0.1)
r, text, ms = call('type', text='echo SHOULD-NOT-APPEAR', screenshot=False)
check('type into a terminal is refused (click-only)', r.get('isError') and 'terminal or IDE' in text, text[:100])
r, text, ms = call('key', text='alt+Tab', screenshot=False)
check('alt+Tab is allowed from a terminal (global combo)', not r.get('isError'), text[:60])
term.terminate()
try: term.wait(5)
except subprocess.TimeoutExpired: term.kill()
time.sleep(0.5)
call('left_click', coordinate=view(*text_xy(0, 0, 0.1)), screenshot=False)
wait_state(lambda s: s['active'])
guard()

# a modifier held on a real keyboard: nothing is sent
from evdev import UInput, ecodes as E
owner = UInput({E.EV_KEY: [E.KEY_LEFTSHIFT, E.KEY_A]}, name='n4cl fake owner keyboard', vendor=0x4e34, product=0x0004)
time.sleep(0.6)
onode = next((f'/dev/input/{p.name}' for p in pathlib.Path('/sys/class/input').glob('event*')
              if (p / 'device/name').exists() and (p / 'device/name').read_text().strip() == 'n4cl fake owner keyboard'), None)
if onode and not os.access(onode, os.R_OK):
    subprocess.run(['sudo', '-n', 'setfacl', '-m', f'u:{os.getuid()}:r', onode], capture_output=True)
time.sleep(5.5)                                         # ModWatch rescans every 5 s
owner.write(E.EV_KEY, E.KEY_LEFTSHIFT, 1); owner.syn()
chars0 = state()['chars']
r, text, ms = call('type', text='x', screenshot=False)
owner.write(E.EV_KEY, E.KEY_LEFTSHIFT, 0); owner.syn()
check('owner holding Shift: nothing is typed', r.get('isError') and 'holding Shift' in text and state()['chars'] == chars0, text[:100])
owner.close()

# SIGKILL in the middle of hold_key must not leave Shift pressed
k = subprocess.Popen(['/usr/bin/python3', A.bin], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV)
k.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
              b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"hold_key","arguments":{"text":"shift","duration":8,"screenshot":false}}}\n')
k.stdin.flush()
time.sleep(2.5)                                         # device created (0.4 s) and Shift is down
k.kill(); k.wait(5)
time.sleep(0.5)
guard()
call('key', text='ctrl+a', screenshot=False)
call('type', text='abc', screenshot=False)
t0 = time.time()
call('key', text='ctrl+s', screenshot=False)
for _ in range(40):
    if events('saved', t0): break
    time.sleep(0.05)
saved = SAVEP.read_text(encoding='utf-8') if SAVEP.exists() else ''
check('after SIGKILL mid-hold_key no key is stuck (types "abc", not "ABC")', saved == 'abc', repr(saved))

# ---------------------------------------------------------------- foreign input / cleanup
r, text, ms = call('screenshot')
srv.stdin.close(); srv.wait(10)
check('server exits cleanly', srv.returncode == 0, f'rc={srv.returncode}')
if not A.keep:
    probe.terminate()
    try: probe.wait(5)
    except subprocess.TimeoutExpired: probe.kill()
if start_ptr:
    # put the pointer back with a throwaway server (same mapping as above)
    p = subprocess.Popen(['/usr/bin/python3', A.bin], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV)
    msgs = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'screenshot', 'arguments': {}}},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'mouse_move', 'arguments': {
                'coordinate': view(*start_ptr), 'screenshot': False}}}]
    p.communicate(''.join(json.dumps(x) + '\n' for x in msgs).encode(), timeout=30)
    log('pointer restored to', mouse_location(), 'was', start_ptr)
now = subprocess.run(['wl-paste', '-n'], capture_output=True, env=ENV, timeout=3)
if (now.stdout if now.returncode == 0 else None) != start_clip:
    if start_clip is not None: subprocess.run(['wl-copy'], input=start_clip, env=ENV, timeout=3)
    log('clipboard restored by the test')
fails = [n for n, ok, _ in RESULTS if not ok]
log(f'{len(RESULTS) - len(fails)}/{len(RESULTS)} passed; artifacts in {OUT}')
for n in fails: log('  failed:', n)
sys.exit(1 if fails else 0)
