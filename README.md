# Gridmere Fisher

Screen-reading fishing macro for Gridmere on **Windows** and **Linux (niri/Wayland)**.

```bash
python gridmere_fisher.py
```

Run it with the Python that has OpenCV. On Windows it opens a dark Tkinter window
and uses native Win32 capture and input (`gm_win32.py`). On Linux the window is
GTK4/libadwaita under the system Python and starts the macro (`gm_runner.py`)
under the Python that has OpenCV.

## Windows setup

1. Install Python 3.10+ (from python.org, with Tk/Tcl enabled — on by default).
2. Install Python dependencies:

   ```powershell
   pip install -r requirements.txt
   ```

3. *(Optional, for wallet coin counters and typed Quick Checks)* Install
   [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki). The app checks
   `PATH` and standard `Program Files\Tesseract-OCR\tesseract.exe` paths
   automatically (or set `TESSERACT_CMD`).
4. Start Gridmere (keep the window visible and focused while fishing), then run:

   ```powershell
   python gridmere_fisher.py
   ```

   Global **F8** toggles Start/Stop even while Gridmere is focused. Config, logs,
   and stats are stored in `%APPDATA%\GridmereFisher`. If Gridmere runs as
   Administrator, run Gridmere Fisher as Administrator too so Windows allows
   `SendInput`.

## Licensing (Cloudflare Worker + D1) & Packaging as `.exe`

The `license-worker/` directory contains a Cloudflare Worker backed by **D1**
(SQLite) for atomic 1-time-use license keys bound to each buyer's machine ID
(HWID) and signed with **Ed25519** (the Worker holds the private key; the
compiled `.exe` embeds only the public key).

### 1. Deploy the Cloudflare Worker

```bash
cd license-worker
npx wrangler login
npx wrangler d1 create gridmere-licenses
```

Paste the printed `database_id` into `license-worker/wrangler.toml`, then initialize
the table, generate your signing keys, upload the secrets, and deploy:

```bash
npm run db:init:remote
npm run keygen
npx wrangler secret put SIGNING_PRIVATE_KEY
npx wrangler secret put ADMIN_SECRET
npm run deploy
```

Save `ADMIN_SECRET` and `LICENSE_PUBLIC_KEY` from `npm run keygen`.

### 2. Manage 1-time license keys

```bash
export LICENSE_API_URL="https://gridmere-fisher-license.<your-subdomain>.workers.dev"
export ADMIN_SECRET="<your-admin-secret>"

node license-worker/scripts/admin.mjs generate 5 "batch 1"   # creates 5 one-time keys
node license-worker/scripts/admin.mjs list                   # view status & bound machines
node license-worker/scripts/admin.mjs revoke GMF-XXXX-XXXX-XXXX
node license-worker/scripts/admin.mjs reset  GMF-XXXX-XXXX-XXXX  # unbind HWID if user changes PC
```

### 3. Compile a native Windows `.exe` (Nuitka)

Run this on Windows so Nuitka compiles the Python source into native C / machine
code (rather than bundling extractable `.pyc` bytecode):

```powershell
pip install -r requirements.txt nuitka ordered-set zstandard
python build_windows.py `
  --version 1.0.0 `
  --api-url https://gridmere-fisher-license.<your-subdomain>.workers.dev `
  --public-key <LICENSE_PUBLIC_KEY>
```

The standalone executable is written to `dist\GridmereFisher.exe` along with its
SHA-256 digest. Pass `--tesseract-dir "C:\Program Files\Tesseract-OCR"` if you
want to embed Tesseract OCR inside the `.exe` too. On first run, the buyer
enters their `GMF-XXXX-XXXX-XXXX` key once; the Worker atomically marks it
`redeemed`, binds it to their Windows machine ID, and rejects reuse on any other
PC.

### 4. Publish an auto-update

Build the next version (e.g. `--version 1.0.1`), upload `dist\GridmereFisher.exe`
to your HTTPS host (Cloudflare R2, GitHub Releases, etc.), then publish the
signed manifest to the Worker:

```bash
node license-worker/scripts/admin.mjs release \
  1.0.1 \
  https://your-host.example.com/GridmereFisher-1.0.1.exe \
  dist/GridmereFisher.exe \
  "Faster Quick Check solver"
```

Pass `--mandatory` to force the update dialog on launch. Existing Windows
`.exe` installs check `/api/update` automatically on startup, verify the
Ed25519 signature and SHA-256 checksum, replace themselves cleanly, and restart
with saved settings and license intact.

## The window

- **Dashboard** – Start/Stop (or F8), Pause/Resume, wallet balances and live
  stats for catches, items, fish that got away, blue coins earned and active
  fishing time. All-time totals are kept in `stats.json`.
- **Settings** – Keep or Sell, input mode, keys, fishing and timing settings.
  Changes save automatically and apply on the next Start.

**Counting coins** needs Tesseract to read the digits off the game HUD:

```bash
sudo pacman -S tesseract tesseract-data-eng
```

**Start** opens a new session. **Pause** releases fishing controls and freezes
the active timer. **Resume** continues the same session with its totals and
starting balance. **Stop** ends the session.

The wallet shows the latest confirmed blue and gold balances. Blue coins earned
is the net change from the starting balance. The app reads the wallet before
its first cast when the HUD is visible, then checks for updates while the HUD
is clear. Two matching readings confirm a balance.

## How it fishes

1. **Cast** – clicks the cast spot you picked.
2. **Bite** – when the slanted black bars appear, presses the hook key (Space).
3. **Minigame** – reads the *CATCH THE FISH* track and holds A or D to keep the
   green box under the fish. The fish is bright green inside the box and dark
   navy outside it.
4. **Reel in** – once the catch bar under the track is full (≥ 97 % by default),
   presses Space.
5. **Fish Caught!** – waits for the dialog to stop sliding, then clicks **Keep**
   or **Sell** (your choice in the window), pauses and casts again.

After every click the pointer moves to the left edge of the game, so it never
hovers a dialog button (hovering changes the button's colour). A catch dialog
can take several seconds to show; the macro waits up to 8 s, and a dialog that
arrives just after a fish was counted as lost turns it back into a catch.

**Something on the line!** – when you pull up an item instead (e.g. a Holy
Chest), it clicks **Nice** the same way and casts again. The status line counts
items separately from fish.

If the minigame ends without a dialog, the fish got away and it recasts. With
no bite after 60 s it also recasts.

**Quick check** is recognised three ways: the "Quick check" title of the
typed checks (`quick_check_header.png`), their answer box above a Submit button,
and the bright blue frame of the picture checks ("TAP THE SMALLEST FISH" and
the like). The macro releases every key and **answers the check itself**
(`gm_solver.py`, `solve_checks` in `config.json`):

- **Typed checks** - the question on the panel ("Still there? What is 12 + 15?")
  is read with Tesseract and the answer is typed into the box digit by digit
  and Submit is clicked. No single reading is trusted (a wrong answer costs a
  retry): the sum is OCR'd both cropped to its yellow digits and as the whole
  question line with the trailing `?` clipped off, under several Tesseract
  modes, and only an answer the readings agree on - with operands matching
  the digit glyphs the yellow span actually shows - is typed. That agreement
  is what stops the old failures: `13 + 20?` typed as 220 (the `?` read as a
  7), `17 - 7` read as `17 - 77`, and the retry line ("Not quite. One more
  try: ...") clipped away left of the answer box.
- **Picture checks** - the title is read for the instruction; fish are the
  detailed sprites (dark pupil in a white sclera, whatever their body colour -
  even the blue ones that match the water), each one is measured by tracing
  the flat body tones sampled around its own eye (the fish are recoloured too
  freely for any fixed palette, but a body is a few flat tones and they stop
  at water, sand and rock alike), and the smallest (or biggest) fish is
  clicked. The game's own sprite chart (`sprites/` - all five species x
  five sizes, plus its `palette.json`) backs this up: a candidate must keep
  some sprite's silhouette shape, so bubbles, rock slabs and panel
  decorations never reach the ranking; fragments of one fish (a head traced
  apart from its body) are folded back into it before ranking; a panel
  still fading in - washed-out water - is not read at all, the settled
  frame is; the title is matched fuzzily, so confetti over a letter does
  not make it unreadable; and the last-resort click (rank the eyes) only
  fires for eyes with fish body colour around them, never a bubble.

Answering is humanized too: the first click or key comes after a random
`solve_delay` (0.15–0.4 s; set it to `0-0` for instant answers) and typed
digits are spaced by `type_gap` (0.07–0.18 s). While the check panel is still
sliding in the click is held, and a check that moves or is replaced by a new
one is re-read instead of receiving the old click. A check that will not read
yet - the panel usually has not finished sliding in - is kept reading for
`solve_watch` (3 s) before giving up. One that still cannot be read - an
unknown instruction, no fish found, OCR failing twice - falls back to the old
behaviour: pause, urgent notification and **the game window moves onto your
main monitor (DP-1) and is focused** so you can answer it by hand.
2 s after the check closes the game moves back to the `fishing` workspace,
focus returns to your window and fishing resumes. Set `solve_checks` to
`false` in `config.json` to always answer by hand. The log names what
happened: `solving: clicking (x, y) (best of N fish)` for the plan,
`Quick check answered` when the bot's own answer closed it, and `closed
before the bot answered` when a human (you) beat it to the click.

## Humanized timing

Every step waits a random time from a `min-max` range set in the window:
reacting to a bite (0.25–0.55 s), reeling in once the bar is full (0.15–0.45 s),
clicking Keep/Sell (0.7–1.6 s) and casting again (1.2–3.0 s). Steering can't
flip direction faster than 0.03–0.08 s, keys and clicks are held 0.06–0.14 s,
the pointer hovers 0.08–0.22 s before clicking, and each cast lands up to 10 px
from the picked spot. Set a range to `0-0` to make that step instant.

## Background input (game not focused)

Gridmere drops keys as soon as niri focuses another window, even in a Wine
virtual desktop, because the shared X display (`:0`, xwayland-satellite) takes
X focus away from it. The fix is to give the game its own X server:

```bash
~/Downloads/Gridmere-Fisher/run_game.sh            # Xwayland :5, fullscreen on DP-1
```

This starts a private fullscreen Xwayland on the laptop screen (eDP-1) and runs
Gridmere in it. A rule in `~/.config/niri/cfg/rules.kdl` opens that window on a
named workspace `fishing` on eDP-1. Use `./run_game.sh :5 DP-1` to put
it on the main monitor instead. Close
the game normally and the server goes away with it. Then, in Gridmere Fisher,
choose **Input: Background**, pick the cast spot again and start. Keys and clicks
go through XTEST on `:5`, where the game is the only window, so it keeps X focus
whatever you do in niri, and screen capture reads directly from the `:5` X
framebuffer so you can freely switch workspaces or cover the window.

**Focused (Wayland)** is the default and works with the game started normally:
niri focuses the game on Start, and it must keep focus and stay visible.

## Setup

1. Start Gridmere and stand where you fish.
2. Click **Cast spot**. The app focuses the game, captures its monitor and
   shows it; click the water where you cast.
3. Click **Test cast** to check that the click lands there. In background mode,
   focus a window on your other monitor first to check it works unfocused.
4. Click **Start**, or press F8 (see below).

Keep the game's workspace visible: a hidden window cannot be captured.

### F8 while the game is focused

Add to the `binds` block of your niri config:

```kdl
F8 { spawn "python" "/home/franz/Downloads/Gridmere-Fisher/gridmere_fisher.py" "--toggle"; }
```

## Diagnostics

`python gridmere_fisher.py --diagnose` (or the **Diagnose** button) captures the
game monitor, prints what the detector sees and saves the frame to
`$XDG_CONFIG_HOME/GridmereFisher/diagnose.png`. The log is `fisher.log` in the
same folder. Screenshots are grouped under `events/caught/`, `events/item/`,
and `events/quick_check/`. The app moves older screenshots into those folders
when it starts. It keeps 40 catch and item screenshots combined, plus 60 Quick
Check screenshots.

## Files

| File | Purpose |
| --- | --- |
| `gridmere_fisher.py` | Entry point: opens the window, `--toggle`, `--diagnose` |
| `gm_ui.py` | GTK4/libadwaita window (Linux system Python) |
| `gm_ui_tk.py` | Cross-platform Tkinter window + license activation gate (Windows default, `--tk` on Linux) |
| `gm_win32.py` | Native Windows backend: DPI awareness, window focus, GDI capture and `SendInput` IO |
| `gm_license.py` | Machine ID (HWID), Worker activation/verification and Ed25519 signature check |
| `gm_updater.py` | Signed auto-updater: checks `/api/update`, verifies SHA-256, swaps & restarts `.exe` |
| `build_windows.py` | Compiles `GridmereFisher.exe` via Nuitka with embedded version & license config |
| `license-worker/` | Cloudflare Worker + D1 backend and admin CLI for 1-time license keys |
| `gm_runner.py` | Macro process the window drives over JSON lines |
| `gm_core.py` | Capture, input and the fishing loop |
| `gm_config.py` | Settings, file paths and all-time stats (no OpenCV) |
| `gm_stats.py` | Session stats and reading the coin counters |
| `gm_vision.py` | Detects bite, minigame, Fish Caught!, item and Quick check dialogs |
| `gm_solver.py` | Answers Quick checks: reads the typed sums, finds the smallest fish |
| `sprites/` | The game's fish chart: 25 sprites + masks + `palette.json` body colours |
| `quick_check_header.png` | Template of the Quick check title (1080p) |
| `gm_brain.py` | State machine deciding keys and clicks |
| `gm_niri.py` | Finds/focuses `gridmere.exe`, maps output pixels to pointer space |
| `gm_x11.py` | Background input: XTEST keys/clicks plus X focus on the game window |
| `run_game.sh` | Starts Gridmere in its own fullscreen Xwayland (`:5`) on the laptop screen |
| `pin_workspace.py` | Keeps the laptop screen on the `fishing` workspace while the game runs |
| `gm_wayland.py`, `native/` | Screen capture, keyboard and pointer via wlr protocols (from MAW Fisher, plus absolute pointer motion) |

## Tests

```bash
python -m unittest discover -s tests -v
```

Vision tests use real 1920×1080 frames in `tests/fixtures`; solver tests use
recorded Quick checks; brain tests use
synthetic detections and a fake clock.
