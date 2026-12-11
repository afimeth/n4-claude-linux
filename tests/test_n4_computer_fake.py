#!/usr/bin/env python3
"""Protocol + mapping tests for n4-computer in N4C_FAKE mode (no real input is ever sent)."""
import base64, io, json, os, pathlib, subprocess, sys, tempfile, unittest

BIN = pathlib.Path(__file__).resolve().parent.parent / 'bin' / 'n4-computer'


class Server:
    def __init__(self, env_extra=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = pathlib.Path(self.tmp.name) / 'fake.jsonl'
        self.runtime = pathlib.Path(self.tmp.name) / 'run'; self.runtime.mkdir(mode=0o700)
        env = {**os.environ, 'N4C_FAKE': '1', 'N4C_FAKE_LOG': str(self.log), 'N4C_SETTLE_MS': '0',
               'XDG_RUNTIME_DIR': str(self.runtime), 'XDG_STATE_HOME': str(pathlib.Path(self.tmp.name) / 'state'), **(env_extra or {})}
        self.p = subprocess.Popen([sys.executable, str(BIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.n = 0

    def req(self, method, params=None):
        self.n += 1
        self.p.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': self.n, 'method': method, 'params': params or {}}) + '\n').encode())
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        r = json.loads(line)
        assert r['id'] == self.n, r
        return r

    def call(self, action, **args):
        return self.req('tools/call', {'name': action, 'arguments': args})['result']

    def events(self):
        if not self.log.exists(): return []
        return [json.loads(l) for l in self.log.read_text().splitlines()]

    def close(self):
        self.p.stdin.close(); self.p.wait(5)
        self.p.stdout.close(); self.p.stderr.close(); self.tmp.cleanup()


class T(unittest.TestCase):
    def setUp(self): self.s = Server()
    def tearDown(self): self.s.close()

    def test_handshake(self):
        r = self.s.req('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '0'}})
        self.assertEqual(r['result']['protocolVersion'], '2025-06-18')
        self.assertIn('tools', r['result']['capabilities'])
        self.s.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); self.s.p.stdin.flush()
        tools = self.s.req('tools/list')['result']['tools']
        names = [t['name'] for t in tools]
        self.assertEqual(len(names), 17)
        for n in ('screenshot', 'zoom', 'left_click', 'right_click', 'middle_click', 'double_click', 'triple_click', 'left_click_drag',
                  'mouse_move', 'left_mouse_down', 'left_mouse_up', 'cursor_position', 'scroll', 'type', 'key', 'hold_key', 'wait'):
            self.assertIn(n, names)
        self.assertEqual(self.s.req('tools/call', {'name': 'nope', 'arguments': {}})['result']['isError'], True)
        r = self.s.req('initialize', {'protocolVersion': '1999-01-01'})
        self.assertEqual(r['result']['protocolVersion'], '2025-11-25')
        self.assertEqual(self.s.req('nope/method')['error']['code'], -32601)

    def test_screenshot_scaling(self):
        res = self.s.call('screenshot')
        self.assertFalse(res['isError'])
        self.assertEqual([c['type'] for c in res['content']], ['text', 'image'])
        img = res['content'][1]
        self.assertEqual(img['mimeType'], 'image/jpeg')
        from PIL import Image
        im = Image.open(io.BytesIO(base64.b64decode(img['data'])))
        self.assertEqual(im.size, (1456, 819))       # same budget as Claude Desktop: 28 px tiles, <= 1568 tiles
        self.assertIn('scale 1.319', res['content'][0]['text'])

    def test_click_maps_coordinates(self):
        self.s.call('screenshot')
        res = self.s.call('left_click', coordinate=[728, 409.5], screenshot=False)
        self.assertFalse(res['isError'], res)
        ev = self.s.events()
        moves = [e for e in ev if e.get('worker') == 'move']
        self.assertEqual((moves[-1]['x'], moves[-1]['y']), (960, 540))
        keys = [e['ev'] for e in ev if 'ev' in e]
        self.assertEqual(keys, [[1, 0x110, 1], [1, 0x110, 0]])

    def test_out_of_bounds(self):
        self.s.call('screenshot')
        res = self.s.call('left_click', coordinate=[1456, 10])
        self.assertTrue(res['isError']); self.assertIn('outside the screenshot', res['content'][0]['text'])

    def test_double_click_and_modifiers(self):
        self.s.call('screenshot')
        self.s.call('double_click', coordinate=[10, 10], text='shift', screenshot=False)
        keys = [e['ev'] for e in self.s.events() if 'ev' in e]
        self.assertEqual(keys[0], [1, 42, 1]); self.assertEqual(keys[-1], [1, 42, 0])
        self.assertEqual(sum(1 for k in keys if k == [1, 0x110, 1]), 2)

    def test_key_combos(self):
        res = self.s.call('key', text='ctrl+shift+Escape Return F5 ctrl++', screenshot=False)
        rep = self.s.call('key', text='Down', repeat=3, screenshot=False)
        self.assertIn('x3', rep['content'][0]['text'])
        self.assertFalse(res['isError'], res)
        keys = [tuple(e['ev']) for e in self.s.events() if 'ev' in e]
        downs = [k[1] for k in keys if k[0] == 1 and k[2] == 1]
        self.assertEqual(downs[:3], [29, 42, 1]); self.assertIn(28, downs); self.assertIn(63, downs)
        bad = self.s.call('key', text='hyper+x', screenshot=False)
        self.assertTrue(bad['isError'])
        self.assertEqual([k for k in keys if k[2] == 1].count((1, 28, 1)), 1)   # nothing extra sent by the bad combo
        self.assertEqual([k for k in keys if k == (1, 108, 1)].__len__(), 3)

    def test_type_splits_newlines(self):
        res = self.s.call('type', text='Merhaba dünya\nikinci satır\tson', screenshot=False)
        self.assertFalse(res['isError'], res)
        ev = self.s.events()
        typed = [e['type'] for e in ev if 'type' in e]
        self.assertEqual(typed, ['Merhaba dünya', 'ikinci satır', 'son'])
        keys = [e['ev'] for e in ev if 'ev' in e]
        self.assertIn([1, 28, 1], keys); self.assertIn([1, 15, 1], keys)

    def test_scroll_and_drag(self):
        self.s.call('screenshot')
        self.s.call('scroll', coordinate=[100, 100], scroll_direction='down', scroll_amount=2, screenshot=False)
        self.s.call('left_click_drag', start_coordinate=[10, 10], coordinate=[200, 100], screenshot=False)
        ev = self.s.events()
        wheel = [e['ev'] for e in ev if 'ev' in e and e['ev'][0] == 2]
        self.assertEqual(wheel, [[2, 8, -1], [2, 8, -1]])
        moves = [(e['x'], e['y']) for e in ev if e.get('worker') == 'move']
        f = 1920 / 1456
        self.assertEqual(moves[-2:], [(round(10 * f), round(10 * 1080 / 819)), (round(200 * f), round(100 * 1080 / 819))])

    def test_zoom_and_cursor(self):
        self.s.call('screenshot')
        res = self.s.call('zoom', region=[500, 280, 780, 440])
        self.assertFalse(res['isError'], res)
        res = self.s.call('cursor_position')
        self.assertIn('Cursor at', res['content'][0]['text'])

    def test_pause_blocks_input(self):
        (self.s.runtime / 'n4-computer.paused').write_text('1')
        res = self.s.call('left_click', coordinate=[1, 1])
        self.assertTrue(res['isError']); self.assertIn('PAUSED', res['content'][0]['text'])
        self.assertFalse(self.s.call('screenshot')['isError'])        # looking is still allowed
        self.assertEqual([e for e in self.s.events() if 'ev' in e], [])

    def test_audit_never_logs_typed_text(self):
        self.s.call('type', text='gizli-parola-123', screenshot=False)
        audit = (pathlib.Path(self.s.tmp.name) / 'state' / 'n4-computer' / 'actions.jsonl').read_text()
        self.assertNotIn('gizli', audit); self.assertIn('"text_len": 16', audit)


if __name__ == '__main__':
    unittest.main(verbosity=2)
