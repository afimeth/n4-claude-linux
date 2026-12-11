#!/usr/bin/env python3
"""Minimal MCP stdio client for testing n4-computer, locally or over ssh.

  mcp_client.py [--ssh HOST] [--remote-cmd CMD] --out DIR STEP...
STEP is a JSON object: {"tool": NAME, ...arguments}, e.g. '{"tool":"screenshot"}' or '{"tool":"left_click","coordinate":[100,200]}'.
Images are written to DIR/NN-action.png; a summary JSON line per step goes to stdout.
"""
import argparse, base64, json, pathlib, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument('--ssh'); ap.add_argument('--remote-cmd', default='~/.local/bin/n4-computer')
ap.add_argument('--cmd', default=str(pathlib.Path(__file__).resolve().parent.parent / 'bin' / 'n4-computer'))
ap.add_argument('--out', required=True); ap.add_argument('steps', nargs='*')
a = ap.parse_args()
out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
cmd = ['ssh', '-o', 'ConnectTimeout=5', a.ssh, f'bash -lc {json.dumps(a.remote_cmd)}'] if a.ssh else [a.cmd]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr)
n = 0


def rpc(method, params=None, notify=False):
    global n
    msg = {'jsonrpc': '2.0', 'method': method, 'params': params or {}}
    if not notify:
        n += 1; msg['id'] = n
    p.stdin.write((json.dumps(msg) + '\n').encode()); p.stdin.flush()
    if notify: return None
    while True:
        line = p.stdout.readline()
        if not line: raise SystemExit('server closed stdout')
        r = json.loads(line)
        if r.get('id') == n: return r


init = rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'n4-test', 'version': '0'}})
rpc('notifications/initialized', notify=True)
print(json.dumps({'init': init['result']['serverInfo'], 'protocol': init['result']['protocolVersion']}))
for i, step in enumerate(a.steps, 1):
    args = json.loads(step)
    tool = args.pop('tool')
    t0 = time.monotonic()
    r = rpc('tools/call', {'name': tool, 'arguments': args})
    res = r.get('result') or {}
    texts, imgs = [], 0
    for c in res.get('content', []):
        if c['type'] == 'text': texts.append(c['text'])
        elif c['type'] == 'image':
            imgs += 1
            ext = 'png' if c['mimeType'] == 'image/png' else 'jpg'
            (out / f'{i:02d}-{tool}-{imgs}.{ext}').write_bytes(base64.b64decode(c['data']))
    print(json.dumps({'step': i, 'tool': tool, 'args': args, 'isError': res.get('isError'), 'error': r.get('error'), 'images': imgs,
                      'ms': round((time.monotonic() - t0) * 1000), 'text': ' | '.join(texts)[:400]}, ensure_ascii=False), flush=True)
p.stdin.close(); p.wait(10)
