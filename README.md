# pkcut

A lightweight cut/trim video editor for Windows with DaVinci Resolve style hotkeys.

Open a video, mark In (I) and Out (O), press Backspace, and the rest of the clip closes the
gap (ripple delete). When you are done, export the edit with ffmpeg.

## Features

- **Ripple delete** an In/Out range or selected clips; the timeline closes the gap.
- **Blade** (Ctrl+B) to split a clip at the playhead, and ripple trim a clip's start or end
  to the playhead.
- **J/K/L** shuttle with speed-up on repeated presses, frame and second stepping, and jumps
  between edit points.
- **Zoomable timeline** with a timecode ruler (Ctrl+wheel, Shift+Z to fit).
- **Undo / redo** for every edit.
- **Export** either frame accurate (re-encoded to H.264/AAC, adjustable CRF) or fast
  (stream copy, cuts snap to keyframes).
- GPU-rendered video playback; drag and drop a file onto the window to open it.

## Hotkeys

| Key | Action |
|-----|--------|
| Space | Play / Stop |
| J / K / L | Play reverse / Stop / Play forward (press again to speed up) |
| Left / Right | Step 1 frame |
| Shift+Left / Right | Step 1 second |
| Up / Down | Previous / next edit point |
| Home / End | Go to start / end |
| I / O | Mark In / Mark Out (at the playhead) |
| Shift+I / Shift+O | Go to In / Out |
| Alt+I / Alt+O / Alt+X | Clear In / Clear Out / Clear both |
| Backspace / Delete | Ripple delete In-Out range (or selected clips) |
| Ctrl+B  (Ctrl+\) | Blade: split clip at the playhead |
| Ctrl+Shift+[ | Ripple trim clip start to the playhead |
| Ctrl+Shift+] | Ripple trim clip end to the playhead |
| Ctrl+A / Esc | Select all clips / deselect |
| Ctrl+Z / Ctrl+Shift+Z | Undo / Redo |
| Shift+Z | Zoom timeline to fit |
| Ctrl+= / Ctrl+- | Zoom timeline in / out (also Ctrl+wheel) |
| Ctrl+O / Ctrl+E | Open video / Export |
| F1 | This help |

## Running from source

Requirements: Windows, Python 3.10+, and `ffmpeg` / `ffprobe` on the PATH.

```bat
pip install -r requirements.txt
pkcut.bat path\to\video.mp4
```

`python pkcut.py` also works and keeps a console open for debugging.

## Building a standalone folder

```bat
pip install pyinstaller pillow
build.bat
```

This produces `dist\pkcut\pkcut.exe` and copies `ffmpeg.exe` and `ffprobe.exe` from the PATH
into the same folder, so the folder runs on machines without ffmpeg installed.

## License

pkcut's source code is released under the MIT License (see `LICENSE`).

The standalone build bundles third-party software under its own licences: FFmpeg (GPL v3),
Qt / PySide6 (LGPL v3) and Python (PSF). See `THIRD_PARTY_NOTICES.txt` and the `licenses`
folder. `build.bat` copies all of them into `dist\pkcut`.
