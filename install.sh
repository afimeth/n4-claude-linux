#!/usr/bin/env bash
# n4-claude-linux installer — Computer Use + dictation for Claude on Linux (KDE Plasma Wayland).
#   ./install.sh                 install binaries + dictation service + Claude Desktop MCP config
#   ./install.sh --no-desktop    skip the Claude Desktop config
#   ./install.sh --no-dikte      skip the dictation service
#   ./install.sh --uninstall     stop/disable the service, remove our MCP entries (binaries and backups stay)
# Everything it changes is backed up as *.bak-<date>-n4cl first; nothing else is touched.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
TAG=bak-$(date +%Y%m%d-%H%M%S)-n4cl
BIN=$HOME/.local/bin
UNIT_DIR=$HOME/.config/systemd/user
CLAUDE_DIR=${CLAUDE_USER_DATA_DIR:-$HOME/.config/Claude}   # Claude Desktop (CLAUDE_CONFIG_DIR is Claude Code's)
CFG=$CLAUDE_DIR/claude_desktop_config.json
DO_DESKTOP=1 DO_DIKTE=1 UNINSTALL=0
for a in "$@"; do case $a in --no-desktop) DO_DESKTOP=0;; --no-dikte) DO_DIKTE=0;; --uninstall) UNINSTALL=1;; *) echo "unknown option $a"; exit 2;; esac; done
say() { printf '\033[1m[n4cl]\033[0m %s\n' "$*"; }

backup() { [ -e "$1" ] && cp -a "$1" "$1.$TAG" && say "backup: $1.$TAG"; return 0; }

merge_cfg() {  # $1 = add|remove
  mkdir -p "$CLAUDE_DIR"; backup "$CFG"
  /usr/bin/python3 - "$CFG" "$1" "$BIN" "$(command -v kdotool || echo "$HOME/.cargo/bin/kdotool")" <<'PY'
import json, os, sys
path, mode, binp, kdotool = sys.argv[1:5]
if os.path.exists(path):
    try:
        cfg = json.load(open(path))
        if not isinstance(cfg, dict): raise ValueError('top level is not an object')
    except (OSError, ValueError) as e:
        sys.exit(f'  {path} exists but cannot be read as JSON ({e}); not touching it. Fix it or move it away, then rerun.')
else:
    cfg = {}
servers = cfg.setdefault('mcpServers', {})
# only n4-computer: the New4 Fabric already reaches Claude Desktop chat as the claude.ai connector.
# Claude Desktop starts servers with a stripped PATH, so kdotool (the window check before typing) is passed by path.
ours = {
    'n4-computer': {'command': f'{binp}/n4-computer', 'args': [], 'env': {'N4C_KDOTOOL': kdotool}},
}
for k, v in ours.items():
    old = servers.get(k)
    mine = isinstance(old, dict) and old.get('command') == v['command']     # an entry an earlier install wrote
    if mode == 'add':
        if old is not None and not mine: print(f'  keeping your existing "{k}" entry'); continue
        if mine: v = {**old, **v, 'env': {**v['env'], **(old.get('env') or {})}}   # your env overrides stay
        servers[k] = v
    elif old is None or mine:
        servers.pop(k, None)
    else:
        print(f'  "{k}" points somewhere else ({old.get("command") if isinstance(old, dict) else old}); left in place')
tmp = path + '.tmp'
with open(tmp, 'w') as f: json.dump(cfg, f, indent=2); f.write('\n')
os.chmod(tmp, 0o600); os.replace(tmp, path)
print('  mcpServers:', ', '.join(sorted(servers)))
PY
}

if [ $UNINSTALL = 1 ]; then
  systemctl --user disable --now n4-dikte.service 2>/dev/null || true
  for a in push-to-talk computer-pause; do          # free Meta+Space / Meta+Alt+Esc in KDE
    gdbus call --session -d org.kde.kglobalaccel -o /kglobalaccel -m org.kde.KGlobalAccel.unregister n4-dikte "$a" >/dev/null 2>&1 || true
  done
  if [ -e "$UNIT_DIR/n4-dikte.service" ]; then backup "$UNIT_DIR/n4-dikte.service"; rm -f "$UNIT_DIR/n4-dikte.service"; systemctl --user daemon-reload; fi
  [ -f "$CFG" ] && merge_cfg remove
  rm -f "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/n4-computer.paused"
  say "uninstalled (binaries in $BIN and backups are kept)"; exit 0
fi

say "checking prerequisites"
missing=()
for t in wl-copy wl-paste pw-record pw-play notify-send wayland-info ffmpeg; do command -v $t >/dev/null || missing+=($t); done
command -v kdotool >/dev/null || [ -x "$HOME/.cargo/bin/kdotool" ] || missing+=("kdotool (window checks before typing)")
/usr/bin/python3 -c 'import gi, PIL, evdev, xkbcommon' 2>/dev/null || missing+=(python-gobject/python-pillow/python-evdev/python-xkbcommon)
[ -x "$BIN/new4-io-worker" ] || missing+=("$BIN/new4-io-worker (New4 primitive: screen capture)")
[ -w /dev/uinput ] || say "warning: /dev/uinput is not writable: pointer and keys fall back to ydotoold"
ls /dev/input/event* >/dev/null 2>&1 && [ -r "$(ls /dev/input/event* | head -1)" ] || say "note: /dev/input is not readable: Right Ctrl push-to-talk and the owner-modifier check are off (KDE shortcut Meta+Space still works)"
if [ ${#missing[@]} -gt 0 ]; then say "missing: ${missing[*]}"; exit 1; fi

say "installing binaries to $BIN"
for f in n4-computer n4-dikte n4-type-keycode; do
  if [ -e "$BIN/$f" ] && ! cmp -s "$HERE/bin/$f" "$BIN/$f"; then backup "$BIN/$f"; fi
  install -m 0755 "$HERE/bin/$f" "$BIN/$f"
done

if [ $DO_DIKTE = 1 ]; then
  say "installing n4-dikte.service"
  mkdir -p "$UNIT_DIR"
  [ -e "$UNIT_DIR/n4-dikte.service" ] && ! cmp -s "$HERE/systemd/n4-dikte.service" "$UNIT_DIR/n4-dikte.service" && backup "$UNIT_DIR/n4-dikte.service"
  install -m 0644 "$HERE/systemd/n4-dikte.service" "$UNIT_DIR/n4-dikte.service"
  ENV_DIR=$HOME/.config/n4-dikte
  [ -e "$ENV_DIR/env" ] || { mkdir -p "$ENV_DIR"; install -m 0600 "$HERE/n4-dikte.env.example" "$ENV_DIR/env"; say "settings: $ENV_DIR/env (edit N4_DIKTE_URL)"; }
  systemctl --user daemon-reload
  systemctl --user enable n4-dikte.service >/dev/null
  systemctl --user restart n4-dikte.service
  sleep 1; systemctl --user is-active n4-dikte.service >/dev/null && say "n4-dikte running" || { say "n4-dikte failed to start:"; journalctl --user -u n4-dikte -n 20 --no-pager; exit 1; }
fi

if [ $DO_DESKTOP = 1 ]; then
  say "adding MCP servers to Claude Desktop config ($CFG)"
  merge_cfg add
  say "restart Claude Desktop (quit from the tray) to load them"
fi
say "done"
