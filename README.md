# MintClip

> **AI-generated:** This project was written with Claude Sonnet 5.5 (Anthropic), directed and tested by me.

A small clipboard history manager for **Linux Mint (Cinnamon, X11)**. It keeps a searchable
history of the text and images you copy, lives in the system tray, and opens with a global shortcut.

Written in Python with GTK 3. No extra Python packages are needed beyond what Mint ships with.

## Features

- Text **and image** history, with thumbnails for images
- Search, pin items so they never expire, delete single items, clear everything else
- Global shortcut (default **Ctrl+Alt+V**) and a tray icon (left-click = history, right-click = menu)
- Optional auto-paste after choosing an item, using Ctrl+Shift+V in terminals and Ctrl+V elsewhere
- Unpinned items expire after 7 days (configurable)
- Skips copies from password managers that mark them as secret (KeePassXC, Bitwarden, ...)
- Pause recording from the tray menu
- Settings dialog for the shortcut, history size, expiry and auto-paste

## Install

### Option A: from the script (no packaging)

```sh
git clone <your-repo-url> mintclip
cd mintclip
python3 mintclip.py --install
```

This copies the script to `~/.local/bin/mintclip`, starts it on login, adds a menu entry and launches it now.

### Option B: .deb package

```sh
./packaging/build-deb.sh
sudo apt install ./build/mintclip_1.0.0_all.deb
```

Log out and back in (or run `mintclip` once) to start it. Use **either** option A or B, not both.

### Optional extras

```sh
sudo apt install xdotool gir1.2-xapp-1.0
```

- `xdotool` enables auto-paste after you pick an item.
- `gir1.2-xapp-1.0` provides the tray icon (normally already installed on Mint).

## Usage

| Action | How |
| --- | --- |
| Open history | **Ctrl+Alt+V** or left-click the tray icon |
| Search | Just start typing |
| Choose an item | Up/Down then Enter, or click it |
| Delete selected item | Ctrl+Delete |
| Close | Esc or click elsewhere |
| Pin / delete one item | Star and X buttons on the row |
| Pause, clear, settings, quit | Right-click the tray icon |

## Configuration

Use **Settings…** in the tray menu, or edit `~/.local/share/mintclip/config.json`
(restart MintClip after editing by hand).

| Key | Default | Meaning |
| --- | --- | --- |
| `hotkey` | `<Ctrl><Alt>v` | Global shortcut. Must include Ctrl, Alt or Super |
| `max_items` | `200` | History size (pinned items count toward it) |
| `expire_days` | `7` | Delete unpinned items older than this; `0` = keep forever |
| `autopaste` | `true` | Paste automatically after choosing an item (needs xdotool) |
| `max_chars` | `100000` | Ignore text longer than this |
| `max_image_mb` | `15` | Ignore images larger than this |

Files live in `~/.local/share/mintclip/`: `history.json`, `images/`, `config.json`, `mintclip.log`.

## Privacy

History is stored **unencrypted** on disk (readable only by your user). Don't copy secrets you
wouldn't want stored for the expiry period, or pause recording from the tray first. Password
managers that mark their copies as secret are skipped, but others (for example, text copied
from a browser's password field) are recorded.

## Troubleshooting

- **The shortcut does nothing.** Cinnamon often claims Super+letter shortcuts for itself, so
  they never reach the app. Use a Ctrl+Alt combination. If the shortcut you chose is taken, MintClip
  falls back to Ctrl+Alt+V or Ctrl+Alt+H, and the tray tooltip says which one is active.
- **Check the log:** `cat ~/.local/share/mintclip/mintclip.log`
- **Auto-paste does nothing:** install `xdotool`.
- **No tray icon:** install `gir1.2-xapp-1.0`. The shortcut still works without it.

## Uninstall

- Script install: `mintclip --uninstall` (or `python3 mintclip.py --uninstall`)
- .deb: `sudo apt remove mintclip`

Your history in `~/.local/share/mintclip/` is kept; delete that folder to remove it.

## Limitations

- X11 only (Cinnamon uses X11). Wayland sessions are not supported.
- Plain text and images only. No rich formatting, no copied files, and the highlight-to-copy
  selection is not tracked.
- Only tested on Linux Mint Cinnamon.

## License

MIT, see [LICENSE](LICENSE).
