# Otto

Otto is an image-based autoclicker. It finds a button on your screen from a picture of it and clicks it. If the button
isn't visible (for example further down a web page) it can scroll the page to
look for it. Works on Windows, macOS and Linux (X11).

## Download (no install needed)

Go to the repo's **Releases** page and download:

- **Otto-mac.dmg** for an Apple Silicon Mac (M1 or newer). Open it and drag
  **Otto** onto the **Applications** shortcut. Because Otto isn't from the App Store or a
  paid Apple developer account, macOS blocks it the first time: open it once,
  click **Done**, then go to System Settings → Privacy & Security, scroll down
  and click **Open Anyway** next to Otto. (Or run
  `xattr -dr com.apple.quarantine /Applications/Otto.app` in Terminal.) Then allow **Screen Recording** and **Accessibility** for
  Otto in System Settings → Privacy & Security, and reopen Otto.
- **Otto-windows.zip** for Windows. Unzip it and run **Otto.exe**. If Windows
  SmartScreen warns you, click **More info**, then **Run anyway**.

When you run the app, settings and captured button images are saved in
`~/Library/Application Support/Otto` (Mac) or `%APPDATA%\Otto` (Windows).

New builds are made automatically by GitHub Actions every time code is pushed
to `main` (see `.github/workflows/build.yml`).

## Run from source (for developers)

1. Install Python 3.10 or newer from https://www.python.org (on Windows, tick
   "Add Python to PATH"; on Linux also install Tkinter, e.g. `sudo apt install python3-tk`).
2. Open a terminal in this folder and run:

   ```
   python -m venv .venv
   # Windows:      .venv\Scripts\activate
   # macOS/Linux:  source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. Start it:

   ```
   python otto.py
   ```

### macOS permissions
The first time, macOS will ask for **Screen Recording** and **Accessibility**
permission for your terminal (or Python). Grant both in
System Settings → Privacy & Security, then restart the app. Without them it
can't see the screen or move the mouse.

### Linux
Needs an X11 session. On Wayland, screen capture and mouse control are blocked
by design; log into an "Xorg" session instead.

## How to use

1. **Capture from screen**: the window hides, the screen freezes, and you drag
   a box around the button. Include its text or icon, not just a plain coloured
   area. Captures are saved in `templates/`. You can also **Load image...** any
   PNG/JPG.
2. Click **Test find** to see how confident the match is right now. If it says
   "below threshold", lower the confidence slider a little.
3. Set the options and press **Start** (or **F8**).
4. Stop with **F8** / **F9**, the Stop button, or by slamming the mouse into
   any screen corner (fail-safe).

### Options

| Option | What it does |
|---|---|
| Confidence | How close the match must be (0.80–0.90 is typical). Too low clicks wrong things; too high misses the button. |
| Delay between clicks | Seconds to wait after each click (also used between searches). |
| Random between ... and ... | Waits a random time in that range after each click instead of a fixed delay, so the clicking looks less robotic. |
| Stop after N clicks | 0 = keep going until you stop it. |
| Click | Left, right, middle or double click. |
| Click offset | Click this many pixels away from the button's centre. |
| Monitor | 1 = main screen, 2+ = other screens, 0 = all screens together. |
| Allow size changes | Also looks for the button at 80–120% size (e.g. after browser zoom). Slower. |
| Ignore colour | Matches in greyscale (faster, more tolerant). Untick if colour is what tells two buttons apart. |
| Return mouse after click | Puts your cursor back where it was. |
| Scroll the page | When the button isn't visible, scroll at the centre of the screen and look again. |
| Scroll step | How far each scroll moves (in mouse-wheel notches). |
| Max scrolls per direction | How many scrolls before giving up on that direction. |
| If still not found | Scroll back up and keep looking, wait in place, or stop. |

The app detects the bottom/top of the page (when the screen stops changing) and
turns around automatically. Keep the browser window under the centre of the
screen so the scroll goes to it, and keep the Otto window off to the side
(it ignores its own window when searching).

Settings are saved to `settings.json` next to the script.

## Tips

- Capture the button at the same browser zoom and screen scaling you'll run at.
- If a button has hover/pressed states, capture it in its normal state.
- If it clicks the wrong thing, raise the confidence or capture a bigger, more
  distinctive area and use the click offset to aim.
- Check a site's terms before automating it; some forbid bots.

## Files

- `otto.py` — the GUI and click/scroll loop
- `matcher.py` — screen capture and OpenCV template matching
- `requirements.txt` — dependencies
- `build_mac.sh` / `build_windows.bat` — build the standalone app on your own computer
- `.github/workflows/build.yml` — automatic Mac + Windows builds
