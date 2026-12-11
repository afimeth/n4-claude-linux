# n4-claude-linux

**Status: proof of concept.** Computer Use and push-to-talk dictation for Claude on Linux (KDE Plasma 6, Wayland),
the two things the Claude Desktop Linux beta ships without. Tested on KDE Plasma 6.8.3 / KWin.

## What it demonstrates

| Piece | What it is |
|---|---|
| `bin/n4-computer` | MCP stdio server with the 17 tools of Anthropic's computer toolset (`screenshot`, `zoom`, `left_click` ... `wait`). Works in Claude Desktop, Claude Code or any MCP client. |
| `bin/n4-dikte` | Push-to-talk dictation daemon: talk, and the text is typed into whatever window has focus. Speech goes to a whisper.cpp server you run (locally or on a GPU machine on your network). |
| `bin/n4-type-keycode` | Keymap typer (xkbcommon): text to the exact evdev keys of the active layout (Turkish-Q safe). Shared by both. |

## How it works

* Screenshots are downscaled like Claude Desktop's own computer use (28 px tiles, at most 1568 px / 1568 tiles,
  JPEG q75). Every coordinate is a pixel of the latest screenshot.
* Pointer and keyboard are the server's own uinput devices: the pointer is absolute (pixel exact), keys are resolved
  through the active layout, characters the layout lacks are pasted and the clipboard is restored afterwards.
* Before every key combo and every line of text the focused window is checked through KWin (kdotool). Keys are
  never sent to the desktop shell, its launcher, Claude's own window, terminals or IDEs (configurable), and never
  power/SysRq/VT-switch combos. Nothing is sent while a person holds a modifier.
* Kill switches: triple Esc, Meta+Alt+Esc, or `n4-computer pause`. A pause stops an action mid-way and releases held
  buttons; uinput devices vanish with the process, so nothing stays pressed even after SIGKILL.
* Every action is logged to `~/.local/state/n4-computer/actions.jsonl` (typed text: length only).
* Dictation: hold Right Ctrl (or Meta+Space via kglobalaccel), talk, release. Double-tap for hands-free. Esc while
  transcribing cancels. If the focused window changed meanwhile, the text goes to the clipboard instead of being
  typed. Common whisper hallucinations on silence are filtered out.

## Run it

```sh
./install.sh                # binaries to ~/.local/bin, n4-dikte user service, Claude Desktop MCP entry
./install.sh --no-desktop   # skip the Claude Desktop config
./install.sh --no-dikte     # skip the dictation service
./install.sh --uninstall    # remove the service, its KDE shortcuts and our MCP entry
```

Everything it overwrites is backed up as `*.bak-<date>-n4cl` first. Restart Claude Desktop afterwards; the tools
appear under **n4-computer**. Claude Code: `claude mcp add n4-computer ~/.local/bin/n4-computer`.

Dictation settings live in `~/.config/n4-dikte/env` (created from `n4-dikte.env.example`). Point `N4_DIKTE_URL`
at your whisper.cpp server(s); the default is `http://127.0.0.1:8790`. The example uses the placeholder address
`100.64.0.17` for a GPU node on a private network.

Needs: python-gobject, python-pillow, python-evdev, python-xkbcommon, wl-clipboard, pipewire (pw-record/pw-play),
kdotool, libnotify, wayland-utils, ffmpeg, a screen-capture helper at `~/.local/bin/new4-io-worker`, and write
access to `/dev/uinput`. Right Ctrl push-to-talk also needs read access to `/dev/input` (a `uaccess` udev rule).

### Env

`n4-computer`: `N4C_MAX_PX`/`N4C_MAX_TOKENS` (1568), `N4C_JPEG_Q` (75), `N4C_SETTLE_MS` (450),
`N4C_CLICK_GAP_MS` (500), `N4C_KEY_DELAY_MS` (3), `N4C_KEYS_IN_TERMINALS`, `N4C_BLIND_KEYS`, `N4C_FOCUS_GUARD=0`,
`N4C_POINTER=relative`, `N4C_KEYBOARD=ydotool`, `N4C_KDOTOOL`.
`n4-dikte`: see `n4-dikte.env.example`.

## Tests

```sh
python3 tests/test_n4_computer_fake.py     # MCP protocol + coordinate mapping, nothing is sent
python3 tests/test_n4_computer_policy.py   # window/key safety policy
python3 tests/test_n4_computer_guard.py    # in-action guards against a simulated KWin
python3 tests/test_n4_dikte_logic.py       # dictation state machine, cancel/clipboard paths, hallucination filter
# live, on a KDE test machine (opens its own probe window, restores pointer and clipboard):
/usr/bin/python3 tests/live_kde.py
/usr/bin/python3 tests/live_dikte.py --wav speech.wav --expect "..."
```

## Known limits

* No per-app approval list; Claude Desktop asks before each tool call unless you choose "always allow".
* If kwin_wayland loses its session-bus connection, keys are refused (clicks still work) until you log in again.
* Plasma 6.8.3 (KDE bug 484525): releasing any other key ends a held Meta+Space. Right Ctrl is not affected.
* Web/Electron apps that match `e.code` instead of `e.key` see Turkish-Q `ctrl+i` as Ctrl+Quote.
* Text pasted through the clipboard fallback stays in Klipper's history.
