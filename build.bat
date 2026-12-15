@echo off
rem Build a standalone pkcut folder in dist\pkcut (requires: pip install pyinstaller pillow)
setlocal
cd /d "%~dp0"
python tools_make_icon.py || exit /b 1
python -m PyInstaller --noconfirm --clean --windowed --onedir --name pkcut ^
  --icon assets\pkcut.ico ^
  --add-data "assets\pkcut.ico;assets" ^
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtPdf ^
  --exclude-module PySide6.QtCharts --exclude-module PySide6.QtDataVisualization ^
  --exclude-module tkinter ^
  pkcut.py || exit /b 1
rem Drop files a widgets app does not need
rmdir /s /q dist\pkcut\_internal\PySide6\translations 2>nul
rem Bundle ffmpeg.exe and ffprobe.exe from the PATH, so the folder runs without ffmpeg installed
for %%T in (ffmpeg ffprobe) do call :bundle %%T
rem Licence texts must travel with the binaries
copy /y LICENSE dist\pkcut\LICENSE.txt >nul
copy /y THIRD_PARTY_NOTICES.txt dist\pkcut\ >nul
xcopy /y /i /q licenses dist\pkcut\licenses >nul
echo Built dist\pkcut\pkcut.exe
exit /b 0

:bundle
for /f "delims=" %%F in ('where %1 2^>nul') do (
  copy /y "%%F" dist\pkcut\%1.exe >nul
  exit /b 0
)
echo %1.exe not found on PATH - copy it into dist\pkcut yourself.
exit /b 0
