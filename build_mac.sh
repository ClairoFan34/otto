#!/bin/bash
# Builds Otto.app: a standalone Mac app with Python and every library bundled inside.
# Output: dist/Otto.app and dist/Otto-mac.dmg
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! "$PY" -c "import tkinter; tkinter.Tcl()" 2>/dev/null; then
  echo "This Python has no working Tkinter. Use the python.org installer, 'uv python install 3.12'," >&2
  echo "or 'brew install python-tk', then run: PYTHON=/path/to/python3 ./build_mac.sh" >&2
  exit 1
fi

rm -rf .build-venv build dist
"$PY" -m venv .build-venv
source .build-venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt pyinstaller

pyinstaller --noconfirm --clean --windowed \
  --name Otto \
  --osx-bundle-identifier app.otto.autoclicker \
  --collect-submodules pynput \
  otto.py

# Drag-to-Applications disk image
rm -rf dmg && mkdir dmg && cp -R dist/Otto.app dmg/ && ln -s /Applications dmg/Applications
hdiutil create -volname Otto -srcfolder dmg -ov -format UDZO dist/Otto-mac.dmg
rm -rf dmg
echo "Built: $(pwd)/dist/Otto.app"
