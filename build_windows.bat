@echo off
rem Builds dist\Otto.exe: a single standalone Windows program with everything bundled.
cd /d "%~dp0"
python -m venv .build-venv || exit /b 1
call .build-venv\Scripts\activate
pip install -r requirements.txt pyinstaller || exit /b 1
pyinstaller --noconfirm --clean --onefile --windowed --name Otto --collect-submodules pynput otto.py
echo Built: %cd%\dist\Otto.exe
