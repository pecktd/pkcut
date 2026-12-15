"""pkcut - a lightweight cut/trim video editor with DaVinci Resolve style hotkeys.

Open a video, mark In (I) and Out (O), ripple delete (Backspace/Delete) and the rest of the
clip closes the gap. Export renders the edit with ffmpeg.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QThread, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
    QWindow,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


def _tool(name: str) -> str:
    """Prefer an ffmpeg tool bundled next to the frozen exe, then PATH."""
    if getattr(sys, "frozen", False):
        local = os.path.join(os.path.dirname(sys.executable), f"{name}.exe")
        if os.path.isfile(local):
            return local
    return shutil.which(name) or name


FFMPEG = _tool("ffmpeg")
FFPROBE = _tool("ffprobe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".ts", ".wmv")

HOTKEYS = [
    ("Space", "Play / Stop"),
    ("J / K / L", "Play reverse / Stop / Play forward (press again to speed up)"),
    ("Left / Right", "Step 1 frame"),
    ("Shift+Left / Right", "Step 1 second"),
    ("Up / Down", "Previous / next edit point"),
    ("Home / End", "Go to start / end"),
    ("I / O", "Mark In / Mark Out (at the playhead)"),
    ("Shift+I / Shift+O", "Go to In / Out"),
    ("Alt+I / Alt+O / Alt+X", "Clear In / Clear Out / Clear both"),
    ("Backspace / Delete", "Ripple delete In-Out range (or selected clips)"),
    ("Ctrl+B  (Ctrl+\\)", "Blade: split clip at the playhead"),
    ("Ctrl+Shift+[", "Ripple trim clip start to the playhead"),
    ("Ctrl+Shift+]", "Ripple trim clip end to the playhead"),
    ("Ctrl+A / Esc", "Select all clips / deselect"),
    ("Ctrl+Z / Ctrl+Shift+Z", "Undo / Redo"),
    ("Shift+Z", "Zoom timeline to fit"),
    ("Ctrl+= / Ctrl+-", "Zoom timeline in / out (also Ctrl+wheel)"),
    ("Ctrl+O / Ctrl+E", "Open video / Export"),
    ("F1", "This help"),
]


# --------------------------------------------------------------------------------------------
# Media probing / timecode
# --------------------------------------------------------------------------------------------


@dataclass
class MediaInfo:
    path: str
    fps: float
    frames: int
    width: int
    height: int
    has_audio: bool


def _rate(text: str | None) -> float:
    if not text or "/" not in text:
        return 0.0
    num, den = text.split("/", 1)
    try:
        return float(num) / float(den) if float(den) else 0.0
    except ValueError:
        return 0.0


def probe(path: str) -> MediaInfo:
    cmd = [FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", path]
    res = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "ffprobe failed")
    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise RuntimeError("No video stream found.")
    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or 30.0
    duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0)
    nb = str(video.get("nb_frames") or "")
    frames = int(nb) if nb.isdigit() and int(nb) > 0 else int(round(duration * fps))
    if frames <= 0:
        raise RuntimeError("Could not determine the video length.")
    return MediaInfo(
        path=os.path.abspath(path),
        fps=fps,
        frames=frames,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


def timecode(frame: int, fps: float) -> str:
    base = max(1, int(round(fps)))
    sign = "-" if frame < 0 else ""
    frame = abs(int(frame))
    secs, ff = divmod(frame, base)
    return f"{sign}{secs // 3600:02d}:{secs // 60 % 60:02d}:{secs % 60:02d}:{ff:02d}"


# --------------------------------------------------------------------------------------------
# Edit list: ordered, non-overlapping source ranges [start, end) in frames
# --------------------------------------------------------------------------------------------


class EditList:
    def __init__(self, frames: int):
        self.segs: list[tuple[int, int]] = [(0, frames)]

    @property
    def total(self) -> int:
        return sum(e - s for s, e in self.segs)

    def clip_ranges(self) -> list[tuple[int, int]]:
        """Timeline [start, end) of every clip."""
        out, acc = [], 0
        for s, e in self.segs:
            out.append((acc, acc + e - s))
            acc += e - s
        return out

    def clip_at(self, t: int) -> int:
        for i, (a, b) in enumerate(self.clip_ranges()):
            if a <= t < b:
                return i
        return -1

    def tl_to_src(self, t: int) -> int:
        t = max(0, min(t, self.total - 1))
        acc = 0
        for s, e in self.segs:
            if t < acc + e - s:
                return s + t - acc
            acc += e - s
        return self.segs[-1][1] - 1

    def src_to_tl(self, f: int) -> int | None:
        acc = 0
        for s, e in self.segs:
            if s <= f < e:
                return acc + f - s
            acc += e - s
        return None

    def next_src_start(self, f: int) -> int | None:
        """First source frame >= f that is part of the edit."""
        for s, e in self.segs:
            if f < e:
                return max(s, f)
        return None

    def edit_points(self) -> list[int]:
        pts = [a for a, _ in self.clip_ranges()]
        return pts + [max(0, self.total - 1)]

    def split(self, t: int) -> bool:
        for i, (a, b) in enumerate(self.clip_ranges()):
            if a < t < b:
                s, e = self.segs[i]
                cut = s + t - a
                self.segs[i : i + 1] = [(s, cut), (cut, e)]
                return True
        return False

    def remove(self, a: int, b: int) -> None:
        """Ripple-remove timeline range [a, b)."""
        new, acc = [], 0
        for s, e in self.segs:
            length = e - s
            if a > acc:
                keep_end = min(a, acc + length)
                new.append((s, s + keep_end - acc))
            if b < acc + length:
                keep_start = max(b, acc)
                new.append((s + keep_start - acc, e))
            acc += length
        self.segs = [(s, e) for s, e in new if e > s]

    def merged(self) -> list[tuple[int, int]]:
        """Segments with blade-only splits joined back together (for export)."""
        out: list[tuple[int, int]] = []
        for s, e in self.segs:
            if out and out[-1][1] == s:
                out[-1] = (out[-1][0], e)
            else:
                out.append((s, e))
        return out


# --------------------------------------------------------------------------------------------
# Export (ffmpeg, in a worker thread)
# --------------------------------------------------------------------------------------------


def _ffmpeg_major() -> int:
    try:
        res = subprocess.run(
            [FFMPEG, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            creationflags=NO_WINDOW,
        )
        m = re.search(r"ffmpeg version n?(\d+)\.", res.stdout)
        return int(m.group(1)) if m else 99  # git builds -> assume recent
    except OSError:
        return 99


def build_export(
    info: MediaInfo, segs: list[tuple[int, int]], out: str, mode: str, crf: int
) -> tuple[list[str], str]:
    """Return (ffmpeg command, temp file to delete afterwards)."""
    fps = info.fps
    tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
    base = [FFMPEG, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1"]

    if mode == "copy":
        src = info.path.replace("\\", "/").replace("'", "'\\''")
        tmp.write("ffconcat version 1.0\n")
        for s, e in segs:
            tmp.write(f"file '{src}'\ninpoint {s / fps:.6f}\noutpoint {e / fps:.6f}\n")
        tmp.close()
        cmd = base + ["-f", "concat", "-safe", "0", "-i", tmp.name]
        cmd += ["-map", "0:v:0"] + (["-map", "0:a:0"] if info.has_audio else [])
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero", out]
        return cmd, tmp.name

    # Frame accurate: trim each piece, then concat. Video bounds sit half a frame early so
    # float rounding can never drop/add a frame.
    def vt(f: int) -> str:
        return f"{max(0.0, (f - 0.5) / fps):.6f}"

    parts, pads = [], []
    for i, (s, e) in enumerate(segs):
        parts.append(f"[0:v:0]trim=start={vt(s)}:end={vt(e)},setpts=PTS-STARTPTS[v{i}]")
        pad = f"[v{i}]"
        if info.has_audio:
            parts.append(
                f"[0:a:0]atrim=start={s / fps:.6f}:end={e / fps:.6f},asetpts=PTS-STARTPTS[a{i}]"
            )
            pad += f"[a{i}]"
        pads.append(pad)
    a = 1 if info.has_audio else 0
    parts.append("".join(pads) + f"concat=n={len(segs)}:v=1:a={a}[outv]" + ("[outa]" if a else ""))
    tmp.write(";\n".join(parts))
    tmp.close()

    fc = (
        ["-/filter_complex", tmp.name]
        if _ffmpeg_major() >= 7
        else ["-filter_complex_script", tmp.name]
    )
    cmd = base + ["-i", info.path] + fc + ["-map", "[outv]"]
    cmd += ["-map", "[outa]"] if a else []
    cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", str(crf)]
    cmd += ["-c:a", "aac", "-b:a", "192k"] if a else []
    if out.lower().endswith((".mp4", ".m4v", ".mov")):
        cmd += ["-movflags", "+faststart"]
    cmd.append(out)
    return cmd, tmp.name


class ExportWorker(QThread):
    progress = Signal(float)
    done = Signal(bool, str)

    def __init__(self, cmd: list[str], duration: float, cleanup: str):
        super().__init__()
        self.cmd, self.duration, self.cleanup = cmd, max(duration, 1e-6), cleanup
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        err = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(
                self.cmd,
                stdout=subprocess.PIPE,
                stderr=err,
                stdin=subprocess.DEVNULL,
                text=True,
                creationflags=NO_WINDOW,
            )
            for line in proc.stdout:
                if self._cancel:
                    proc.kill()
                    break
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        us = int(line.split("=", 1)[1])
                        self.progress.emit(min(1.0, us / 1e6 / self.duration))
                    except ValueError:
                        pass
            proc.wait()
            if self._cancel:
                self.done.emit(False, "Export cancelled.")
            elif proc.returncode != 0:
                err.seek(0)
                tail = "\n".join(err.read().strip().splitlines()[-15:])
                self.done.emit(False, f"ffmpeg failed ({proc.returncode}):\n\n{tail}")
            else:
                self.done.emit(True, "")
        except OSError as exc:
            self.done.emit(False, f"Could not run ffmpeg: {exc}")
        finally:
            err.close()
            try:
                os.remove(self.cleanup)
            except OSError:
                pass


class ExportDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Export")
        self.mode = QComboBox()
        self.mode.addItem("Frame accurate (re-encode H.264)", "encode")
        self.mode.addItem("Fast (stream copy, cuts snap to keyframes)", "copy")
        self.crf = QSpinBox()
        self.crf.setRange(0, 40)
        self.crf.setValue(18)
        self.crf.setToolTip("Lower = better quality / bigger file. 18 is visually lossless.")
        self.mode.currentIndexChanged.connect(
            lambda: self.crf.setEnabled(self.mode.currentData() == "encode")
        )
        form = QFormLayout(self)
        form.addRow("Mode", self.mode)
        form.addRow("Quality (CRF)", self.crf)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


# --------------------------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------------------------


class VideoView(QStackedWidget):
    """GPU-rendered video (QVideoWidget) with a placeholder shown until media is loaded.

    Frames never pass through a QImage: the player renders straight into the video widget,
    and MainWindow only reads frame timestamps from its sink.
    """

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 180)
        self.setFocusPolicy(Qt.NoFocus)
        self.placeholder = QLabel("Drop a video here or press Ctrl+O")
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setStyleSheet("background: #0c0c0e; color: #78788a;")
        self.video = QVideoWidget()
        self.video.setFocusPolicy(Qt.NoFocus)
        self.video.setAspectRatioMode(Qt.KeepAspectRatio)
        self.addWidget(self.placeholder)
        self.addWidget(self.video)

    def set_active(self, active: bool) -> None:
        self.setCurrentWidget(self.video if active else self.placeholder)

    def pass_input_through(self, top: QWindow | None) -> None:
        """Let clicks / drops / keys on the embedded native video window reach the main window."""
        for win in QApplication.allWindows():
            if win.parent() is not None and win.parent() is top:
                win.setFlag(Qt.WindowTransparentForInput, True)


class Timeline(QWidget):
    scrubbed = Signal(int)
    clip_clicked = Signal(int, bool)
    RULER = 26
    MARGIN = 10

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.fit = True
        self.ppf = 1.0  # pixels per frame
        self.offset = 0.0  # first visible frame
        self._scrubbing = False
        self._cache: QPixmap | None = None  # background, ruler, clips and marks
        self._cache_key = None
        self.setMinimumHeight(120)
        self.setFocusPolicy(Qt.NoFocus)

    # -- geometry -------------------------------------------------------------------------
    def total(self) -> int:
        return self.win.edits.total if self.win.edits else 0

    def _fit_ppf(self) -> float:
        return (self.width() - 2 * self.MARGIN) / max(1, self.total())

    def refit(self) -> None:
        if self.fit:
            self.ppf, self.offset = self._fit_ppf(), 0.0
        else:
            self.ppf = max(self.ppf, self._fit_ppf())
            self._clamp()
        self.update()

    def _visible(self) -> float:
        return (self.width() - 2 * self.MARGIN) / self.ppf

    def _clamp(self) -> None:
        self.offset = min(max(0.0, self.offset), max(0.0, self.total() - self._visible()))

    def x_of(self, t: float) -> float:
        return self.MARGIN + (t - self.offset) * self.ppf

    def t_of(self, x: float) -> int:
        return int(math.floor((x - self.MARGIN) / self.ppf + self.offset))

    def zoom_fit(self) -> None:
        self.fit = True
        self.refit()

    def zoom_by(self, factor: float, anchor_x: float | None = None) -> None:
        if not self.total():
            return
        if anchor_x is None:
            px = self.x_of(self.win.playhead)
            anchor_x = px if 0 <= px <= self.width() else self.width() / 2
        anchor_t = (anchor_x - self.MARGIN) / self.ppf + self.offset
        fit_ppf = self._fit_ppf()
        self.ppf = min(max(self.ppf * factor, fit_ppf), 40.0)
        self.fit = self.ppf <= fit_ppf * 1.0001
        self.offset = anchor_t - (anchor_x - self.MARGIN) / self.ppf
        self._clamp()
        self.update()

    def ensure_visible(self, t: int) -> None:
        if self.fit:
            return
        vis = self._visible()
        if t < self.offset or t >= self.offset + vis:
            self.offset = t - vis * 0.1
            self._clamp()

    # -- events ---------------------------------------------------------------------------
    def resizeEvent(self, _event) -> None:
        self.refit()

    def mousePressEvent(self, event) -> None:
        if not self.total() or event.button() != Qt.LeftButton:
            return
        x, y = event.position().x(), event.position().y()
        if y < self.RULER:
            self._scrubbing = True
            self.scrubbed.emit(self.t_of(x))
        else:
            t = self.t_of(x)
            idx = self.win.edits.clip_at(t) if 0 <= t < self.total() else -1
            additive = bool(event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier))
            self.clip_clicked.emit(idx, additive)

    def mouseMoveEvent(self, event) -> None:
        if self._scrubbing:
            self.scrubbed.emit(self.t_of(event.position().x()))

    def mouseReleaseEvent(self, _event) -> None:
        self._scrubbing = False

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            return
        if event.modifiers() & Qt.ControlModifier:
            self.zoom_by(1.25 ** (delta / 120), event.position().x())
        elif not self.fit:
            self.offset -= delta / 120 * self._visible() * 0.1
            self._clamp()
            self.update()

    # -- painting -------------------------------------------------------------------------
    def _tick_step(self, fps: float) -> int:
        base = max(1, int(round(fps)))
        steps = [1, 2, 5, 10] + [base * s for s in (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600)]
        for step in steps:
            if step * self.ppf >= 90:
                return step
        return steps[-1]

    def _paint_static(self, p: QPainter) -> None:
        """Everything except the playhead; cached in a pixmap between edits."""
        w, h, R = self.width(), self.height(), self.RULER
        p.fillRect(self.rect(), QColor(28, 28, 32))
        p.fillRect(0, 0, w, R, QColor(44, 44, 50))
        total = self.total()
        if not total:
            p.setPen(QColor(110, 110, 120))
            p.drawText(self.rect(), Qt.AlignCenter, "No media")
            return
        fps = self.win.info.fps
        font = QFont(self.font())
        font.setPointSize(8)
        p.setFont(font)

        # ruler
        step = self._tick_step(fps)
        t = int(self.offset // step) * step
        while self.x_of(t) < w:
            x = self.x_of(t)
            p.setPen(QColor(150, 150, 160))
            p.drawLine(int(x), R - 9, int(x), R - 1)
            p.drawText(int(x) + 3, R - 11, timecode(t, fps))
            minor = step / 5
            if minor * self.ppf >= 8 and minor >= 1:
                p.setPen(QColor(95, 95, 105))
                for k in range(1, 5):
                    mx = int(self.x_of(t + k * minor))
                    p.drawLine(mx, R - 4, mx, R - 1)
            t += step

        # clips
        top, ch = R + 10, h - R - 22
        for i, (a, b) in enumerate(self.win.edits.clip_ranges()):
            x0, x1 = self.x_of(a), self.x_of(b)
            if x1 < 0 or x0 > w:
                continue
            rect = QRectF(x0, top, max(1.0, x1 - x0), ch)
            if i in self.win.selected:
                color = QColor(214, 140, 60)
            else:
                color = QColor(64, 104, 160) if i % 2 == 0 else QColor(56, 92, 145)
            p.fillRect(rect, color)
            p.setPen(QPen(QColor(18, 18, 22), 1))
            p.drawRect(rect)
            if rect.width() > 70:
                p.setPen(QColor(235, 235, 240))
                label = f"{i + 1}   {timecode(b - a, fps)}"
                p.drawText(rect.adjusted(6, 4, -4, -4), Qt.AlignLeft | Qt.AlignTop, label)

        # in / out
        rng = self.win.marked_range()
        if rng:
            xa, xb = self.x_of(rng[0]), self.x_of(rng[1])
            p.fillRect(QRectF(xa, R, xb - xa, h - R), QColor(255, 255, 255, 45))
            p.fillRect(QRectF(xa, 0, xb - xa, R), QColor(120, 170, 255, 70))
        p.setPen(QPen(QColor(120, 170, 255), 2))
        if self.win.mark_in is not None:
            x = self.x_of(self.win.mark_in)
            p.drawLine(int(x), 0, int(x), h)
            p.drawLine(int(x), 1, int(x) + 6, 1)
        if self.win.mark_out is not None:
            x = self.x_of(self.win.mark_out + 1)
            p.drawLine(int(x), 0, int(x), h)
            p.drawLine(int(x) - 6, 1, int(x), 1)

    def _static_key(self):
        win = self.win
        return (
            self.width(),
            self.height(),
            self.devicePixelRatioF(),
            self.ppf,
            self.offset,
            win.info.fps if win.info else None,
            tuple(win.edits.segs) if win.edits else None,
            frozenset(win.selected),
            win.mark_in,
            win.mark_out,
        )

    def paintEvent(self, _event) -> None:
        key = self._static_key()
        if self._cache is None or key != self._cache_key:
            dpr = self.devicePixelRatioF()
            pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
            pm.setDevicePixelRatio(dpr)
            cp = QPainter(pm)
            self._paint_static(cp)
            cp.end()
            self._cache, self._cache_key = pm, key

        p = QPainter(self)
        p.drawPixmap(0, 0, self._cache)
        if not self.total():
            return

        # playhead
        h = self.height()
        R = self.RULER
        x = self.x_of(self.win.playhead)
        if self.ppf >= 3:
            p.fillRect(QRectF(x, R, self.ppf, h - R), QColor(255, 80, 70, 50))
        p.setPen(QPen(QColor(255, 80, 70), 1))
        p.drawLine(int(x), 0, int(x), h)
        p.setBrush(QColor(255, 80, 70))
        p.drawPolygon(QPolygonF([QPointF(x - 6, 0), QPointF(x + 6, 0), QPointF(x, 9)]))


# --------------------------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("pkcut")
        self.resize(1280, 800)
        self.setAcceptDrops(True)

        self.info: MediaInfo | None = None
        self.edits: EditList | None = None
        self.playhead = 0
        self.mark_in: int | None = None
        self.mark_out: int | None = None
        self.selected: set[int] = set()
        self.undo_stack: list = []
        self.redo_stack: list = []
        self.dirty = False
        self.play_dir = 0  # 0 stopped, 1 forward, -1 reverse
        self.rate = 1.0
        self._pending: int | None = None  # source frame we are seeking to while playing
        self._pending_since = 0.0
        self._worker: ExportWorker | None = None
        self._fresh_load = False  # first LoadedMedia after setSource still needs a frame

        # player
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(lambda _e, msg: self.status(f"Player error: {msg}"))
        self.rev_timer = QTimer(self)
        self.rev_timer.timeout.connect(self._reverse_step)

        # ui
        self.view = VideoView()
        self.player.setVideoOutput(self.view.video)
        self.view.video.videoSink().videoFrameChanged.connect(self._on_frame)
        self.timeline = Timeline(self)
        self.timeline.scrubbed.connect(self._on_scrub)
        self.timeline.clip_clicked.connect(self._on_clip_clicked)

        self.tc_label = QLabel("00:00:00:00")
        self.tc_label.setStyleSheet(
            "font: 600 20px 'Consolas'; color: #f0f0f0; padding: 0 10px; min-width: 150px;"
        )
        self.info_label = QLabel("")
        self.info_label.setStyleSheet("font: 12px 'Consolas'; color: #a8a8b4;")
        # ignore the text's size hint so per-frame text changes don't re-run the toolbar layout
        self.info_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        for text, slot, tip in [
            ("Open", self.open_dialog, "Ctrl+O"),
            ("|◀", self.go_start, "Home"),
            ("◀◀", self.press_j, "J"),
            ("■", self.press_k, "K"),
            ("▶", self.press_l, "L / Space"),
            ("▶|", self.go_end, "End"),
        ]:
            bar.addWidget(self._button(text, slot, tip))
        bar.addWidget(self.tc_label)
        bar.addWidget(self.info_label, 1)
        for text, slot, tip in [
            ("Mark In", self.mark_in_here, "I"),
            ("Mark Out", self.mark_out_here, "O"),
            ("Blade", self.blade, "Ctrl+B"),
            ("Ripple Delete", self.ripple_delete, "Backspace / Delete"),
            ("Undo", self.undo, "Ctrl+Z"),
            ("Redo", self.redo, "Ctrl+Shift+Z"),
            ("Export", self.export, "Ctrl+E"),
            ("?", self.show_help, "F1"),
        ]:
            bar.addWidget(self._button(text, slot, tip))

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.view, 1)
        lay.addLayout(bar)
        lay.addWidget(self.timeline)
        self.setCentralWidget(central)
        self.status("Ctrl+O to open a video.  F1 for hotkeys.")
        self._shortcuts()

    def _button(self, text, slot, tip) -> QPushButton:
        b = QPushButton(text)
        b.setFocusPolicy(Qt.NoFocus)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    def _shortcuts(self) -> None:
        keymap = {
            ("Space",): self.toggle_play,
            ("J",): self.press_j,
            ("K",): self.press_k,
            ("L",): self.press_l,
            ("Left",): lambda: self.step(-1),
            ("Right",): lambda: self.step(1),
            ("Shift+Left",): lambda: self.step(-self._sec()),
            ("Shift+Right",): lambda: self.step(self._sec()),
            ("Up",): self.prev_edit,
            ("Down",): self.next_edit,
            ("Home",): self.go_start,
            ("End",): self.go_end,
            ("I",): self.mark_in_here,
            ("O",): self.mark_out_here,
            ("Shift+I",): lambda: self._goto_mark(self.mark_in),
            ("Shift+O",): lambda: self._goto_mark(self.mark_out),
            ("Alt+I",): lambda: self._clear_marks(True, False),
            ("Alt+O",): lambda: self._clear_marks(False, True),
            ("Alt+X",): lambda: self._clear_marks(True, True),
            ("Backspace", "Del", "Shift+Backspace", "Shift+Del"): self.ripple_delete,
            ("Ctrl+B", "Ctrl+\\"): self.blade,
            ("Ctrl+Shift+[", "Ctrl+{", "Ctrl+Shift+{"): self.trim_start,
            ("Ctrl+Shift+]", "Ctrl+}", "Ctrl+Shift+}"): self.trim_end,
            ("Ctrl+A",): self.select_all,
            ("Esc", "Ctrl+Shift+A"): self.deselect,
            ("Ctrl+Z",): self.undo,
            ("Ctrl+Shift+Z", "Ctrl+Y"): self.redo,
            ("Shift+Z",): self.timeline.zoom_fit,
            ("Ctrl+=", "Ctrl++"): lambda: self.timeline.zoom_by(1.5),
            ("Ctrl+-",): lambda: self.timeline.zoom_by(1 / 1.5),
            ("Ctrl+O",): self.open_dialog,
            ("Ctrl+E",): self.export,
            ("F1",): self.show_help,
        }
        for keys, slot in keymap.items():
            for key in keys:
                QShortcut(QKeySequence(key), self, activated=slot)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, lambda: self.view.pass_input_through(self.windowHandle()))

    def status(self, text: str) -> None:
        self.statusBar().showMessage(text)

    def _sec(self) -> int:
        return max(1, int(round(self.info.fps))) if self.info else 1

    # -- loading --------------------------------------------------------------------------
    def open_dialog(self) -> None:
        exts = " ".join(f"*{e}" for e in VIDEO_EXTS)
        path, _ = QFileDialog.getOpenFileName(
            self, "Open video", "", f"Video ({exts});;All files (*)"
        )
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        if not self._confirm_discard():
            return
        try:
            info = probe(path)
        except Exception as exc:  # noqa: BLE001 - show anything ffprobe throws at us
            QMessageBox.critical(self, "pkcut", f"Could not open:\n{path}\n\n{exc}")
            return
        self.stop()
        self.info, self.edits = info, EditList(info.frames)
        self.playhead, self.mark_in, self.mark_out = 0, None, None
        self.selected.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.dirty = False
        self.view.set_active(True)
        self._fresh_load = True
        self.player.setSource(QUrl.fromLocalFile(path))
        self.setWindowTitle(f"pkcut — {os.path.basename(path)}")
        self.timeline.zoom_fit()
        self.refresh()
        self.status(
            f"{os.path.basename(path)}   {info.width}x{info.height}   {info.fps:.3f} fps   "
            f"{info.frames} frames   {'audio' if info.has_audio else 'no audio'}"
        )

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.LoadedMedia and self._fresh_load:
            self._fresh_load = False  # pause() re-emits LoadedMedia; only react once
            self.player.pause()
            self.seek(self.playhead)
        elif status == QMediaPlayer.EndOfMedia and self.play_dir == 1:
            self.stop()
            self.seek(self.edits.total - 1)

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        ans = QMessageBox.question(
            self, "pkcut", "Discard the current edit? (It has not been exported.)"
        )
        return ans == QMessageBox.Yes

    def closeEvent(self, event) -> None:
        if self._confirm_discard():
            self.stop()
            event.accept()
        else:
            event.ignore()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.load(urls[0])

    # -- frame <-> player -----------------------------------------------------------------
    def _ms(self, src: int) -> int:
        # mid-frame, so rounding can never land on the neighbouring frame
        return int((src + 0.5) * 1000.0 / self.info.fps)

    def _on_frame(self, frame) -> None:
        if not frame.isValid() or not self.info:
            return
        st = frame.startTime()
        if st >= 0:
            src = int(round(st * self.info.fps / 1e6))
        else:
            src = int(self.player.position() * self.info.fps / 1000.0)

        if self.play_dir == 1:
            if self._pending is not None:
                if src < self._pending and time.monotonic() - self._pending_since < 1.5:
                    return  # stale frame from before the seek
                self._pending = None
            tl = self.edits.src_to_tl(src)
            if tl is None:  # entered a removed range: jump to the next kept frame
                nxt = self.edits.next_src_start(src)
                if nxt is None:
                    self.stop()
                    self.seek(self.edits.total - 1)
                    return
                self._seek_playing(nxt)
                return
            self.playhead = tl
            self.timeline.ensure_visible(tl)
            self.refresh()

    def _seek_playing(self, src: int) -> None:
        self._pending = src
        self._pending_since = time.monotonic()
        self.player.setPosition(self._ms(src))

    def seek(self, t: int) -> None:
        """Move the playhead (timeline frame) while stopped."""
        if not self.edits:
            return
        self.playhead = max(0, min(int(t), self.edits.total - 1))
        self.player.setPosition(self._ms(self.edits.tl_to_src(self.playhead)))
        self.timeline.ensure_visible(self.playhead)
        self.refresh()

    # -- transport ------------------------------------------------------------------------
    def play_forward(self, rate: float = 1.0) -> None:
        if not self.edits:
            return
        self.rev_timer.stop()
        if self.play_dir != 1:
            if self.playhead >= self.edits.total - 1:
                self.playhead = 0
            self._seek_playing(self.edits.tl_to_src(self.playhead))
        self.play_dir, self.rate = 1, rate
        self.player.setPlaybackRate(rate)
        self.player.play()
        self.refresh()

    def play_reverse(self, rate: float = 1.0) -> None:
        if not self.edits:
            return
        if self.play_dir == 1:
            self.player.pause()
        self.play_dir, self.rate = -1, rate
        self.rev_timer.start(max(40, int(1000 / self.info.fps)))
        self.refresh()

    def _reverse_step(self) -> None:
        step = max(1, int(round(self.info.fps * self.rate * self.rev_timer.interval() / 1000)))
        t = self.playhead - step
        if t <= 0:
            self.stop()
            t = 0
        self.seek(t)

    def stop(self) -> None:
        self.rev_timer.stop()
        if self.play_dir == 1:
            self.player.pause()
            self.player.setPlaybackRate(1.0)
        self.play_dir, self.rate, self._pending = 0, 1.0, None
        self.refresh()

    def toggle_play(self) -> None:
        if self.play_dir:
            self.stop()
        else:
            self.play_forward()

    def press_l(self) -> None:
        self.play_forward(min(self.rate * 2, 8.0) if self.play_dir == 1 else 1.0)

    def press_j(self) -> None:
        self.play_reverse(min(self.rate * 2, 8.0) if self.play_dir == -1 else 1.0)

    def press_k(self) -> None:
        self.stop()

    def step(self, n: int) -> None:
        self.stop()
        self.seek(self.playhead + n)

    def go_start(self) -> None:
        self.step(-(10**12))

    def go_end(self) -> None:
        self.step(10**12)

    def prev_edit(self) -> None:
        if self.edits:
            pts = [p for p in self.edits.edit_points() if p < self.playhead]
            self.step((pts[-1] if pts else 0) - self.playhead)

    def next_edit(self) -> None:
        if self.edits:
            pts = [p for p in self.edits.edit_points() if p > self.playhead]
            self.step((pts[0] if pts else self.edits.total - 1) - self.playhead)

    def _on_scrub(self, t: int) -> None:
        if self.play_dir:
            self.stop()
        self.seek(t)

    # -- marks / selection ----------------------------------------------------------------
    def marked_range(self) -> tuple[int, int] | None:
        """Timeline [start, end) covered by In/Out. Out is inclusive, like Resolve."""
        if not self.edits or (self.mark_in is None and self.mark_out is None):
            return None
        a = self.mark_in if self.mark_in is not None else 0
        b = self.mark_out + 1 if self.mark_out is not None else self.edits.total
        a, b = min(a, b - 1), max(a + 1, b)
        return max(0, a), min(self.edits.total, b)

    def mark_in_here(self) -> None:
        if self.edits:
            self.mark_in = self.playhead
            if self.mark_out is not None and self.mark_out < self.mark_in:
                self.mark_out = None
            self.refresh()

    def mark_out_here(self) -> None:
        if self.edits:
            self.mark_out = self.playhead
            if self.mark_in is not None and self.mark_in > self.mark_out:
                self.mark_in = None
            self.refresh()

    def _goto_mark(self, mark: int | None) -> None:
        if mark is not None:
            self.step(mark - self.playhead)

    def _clear_marks(self, clear_in: bool, clear_out: bool) -> None:
        if clear_in:
            self.mark_in = None
        if clear_out:
            self.mark_out = None
        self.refresh()

    def _on_clip_clicked(self, idx: int, additive: bool) -> None:
        if idx < 0:
            if not additive:
                self.selected.clear()
        elif additive:
            self.selected ^= {idx}
        else:
            self.selected = {idx}
        self.refresh()

    def select_all(self) -> None:
        if self.edits:
            self.selected = set(range(len(self.edits.segs)))
            self.refresh()

    def deselect(self) -> None:
        self.selected.clear()
        self.refresh()

    # -- editing --------------------------------------------------------------------------
    def _snapshot(self):
        return (list(self.edits.segs), self.mark_in, self.mark_out, self.playhead)

    def _push_undo(self) -> None:
        self.undo_stack.append(self._snapshot())
        self.redo_stack.clear()
        self.dirty = True

    def _restore(self, snap) -> None:
        self.edits.segs, self.mark_in, self.mark_out, playhead = snap
        self.selected.clear()
        self.timeline.refit()
        self.seek(playhead)

    def undo(self) -> None:
        if self.edits and self.undo_stack:
            self.stop()
            self.redo_stack.append(self._snapshot())
            self._restore(self.undo_stack.pop())
            self.dirty = True
            self.status("Undo")

    def redo(self) -> None:
        if self.edits and self.redo_stack:
            self.stop()
            self.undo_stack.append(self._snapshot())
            self._restore(self.redo_stack.pop())
            self.dirty = True
            self.status("Redo")

    def _ripple_remove(self, ranges: list[tuple[int, int]]) -> None:
        """Remove timeline ranges, close the gaps, park the playhead on the cut."""
        removed = sum(b - a for a, b in ranges)
        if removed >= self.edits.total:
            self.status("Can't delete the whole video.")
            return
        self.stop()
        self._push_undo()
        for a, b in sorted(ranges, reverse=True):
            self.edits.remove(a, b)
        self.mark_in = self.mark_out = None
        self.selected.clear()
        self.timeline.refit()
        self.seek(min(ranges)[0])
        self.status(
            f"Ripple deleted {removed} frames ({timecode(removed, self.info.fps)}). "
            f"New length {timecode(self.edits.total, self.info.fps)}"
        )

    def ripple_delete(self) -> None:
        if not self.edits:
            return
        rng = self.marked_range()
        if rng:
            self._ripple_remove([rng])
        elif self.selected:
            clips = self.edits.clip_ranges()
            self._ripple_remove([clips[i] for i in self.selected if i < len(clips)])
        else:
            self.status("Mark In/Out (I / O) or select a clip first.")

    def blade(self) -> None:
        if not self.edits:
            return
        before = list(self.edits.segs)
        if self.edits.split(self.playhead):
            self.undo_stack.append((before, self.mark_in, self.mark_out, self.playhead))
            self.redo_stack.clear()
            self.dirty = True
            self.selected.clear()
            self.status(f"Split at {timecode(self.playhead, self.info.fps)}")
            self.refresh()

    def trim_start(self) -> None:
        if self.edits:
            idx = self.edits.clip_at(self.playhead)
            a, _ = self.edits.clip_ranges()[idx]
            if self.playhead > a:
                self._ripple_remove([(a, self.playhead)])

    def trim_end(self) -> None:
        if self.edits:
            idx = self.edits.clip_at(self.playhead)
            _, b = self.edits.clip_ranges()[idx]
            if self.playhead < b:
                self._ripple_remove([(self.playhead, b)])

    # -- export ---------------------------------------------------------------------------
    def export(self) -> None:
        if not self.edits or self._worker:
            return
        self.stop()
        dlg = ExportDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        mode, crf = dlg.mode.currentData(), dlg.crf.value()
        stem, ext = os.path.splitext(self.info.path)
        if mode == "encode" and ext.lower() not in (".mp4", ".mov", ".mkv", ".m4v"):
            ext = ".mp4"
        out, _ = QFileDialog.getSaveFileName(self, "Export", f"{stem}_cut{ext}")
        if not out:
            return
        if os.path.normcase(os.path.abspath(out)) == os.path.normcase(
            os.path.abspath(self.info.path)
        ):
            QMessageBox.warning(self, "pkcut", "Choose a different file than the source.")
            return
        cmd, tmp = build_export(self.info, self.edits.merged(), out, mode, crf)
        duration = self.edits.total / self.info.fps

        prog = QProgressDialog("Exporting…", "Cancel", 0, 1000, self)
        prog.setWindowTitle("pkcut")
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setValue(0)

        worker = ExportWorker(cmd, duration, tmp)
        self._worker = worker
        worker.progress.connect(lambda f: prog.setValue(int(f * 1000)))
        prog.canceled.connect(worker.cancel)

        def finished(ok: bool, msg: str) -> None:
            prog.reset()
            self._worker = None
            if ok:
                self.dirty = False
                self.status(f"Exported {out}")
                QMessageBox.information(self, "pkcut", f"Exported:\n{out}")
            else:
                if os.path.exists(out) and "cancel" in msg.lower():
                    try:
                        os.remove(out)
                    except OSError:
                        pass
                QMessageBox.warning(self, "pkcut", msg)

        worker.done.connect(finished)
        worker.start()

    # -- display --------------------------------------------------------------------------
    def refresh(self) -> None:
        if not self.edits:
            self.timeline.update()
            return
        fps = self.info.fps
        self.tc_label.setText(timecode(self.playhead, fps))
        parts = [
            f"/ {timecode(self.edits.total, fps)}",
            f"src {timecode(self.edits.tl_to_src(self.playhead), fps)}",
            f"clips {len(self.edits.segs)}",
        ]
        if self.mark_in is not None:
            parts.append(f"In {timecode(self.mark_in, fps)}")
        if self.mark_out is not None:
            parts.append(f"Out {timecode(self.mark_out, fps)}")
        rng = self.marked_range()
        if rng:
            parts.append(f"Dur {timecode(rng[1] - rng[0], fps)}")
        if self.play_dir:
            arrow = "▶" if self.play_dir > 0 else "◀"
            parts.append(f"{arrow} {self.rate:g}x")
        self.info_label.setText("   ".join(parts))
        self.timeline.update()

    def show_help(self) -> None:
        rows = "".join(
            f"<tr><td style='padding-right:18px'><b>{k}</b></td><td>{v}</td></tr>"
            for k, v in HOTKEYS
        )
        QMessageBox.information(self, "pkcut hotkeys", f"<table>{rows}</table>")


def dark_palette(app: QApplication) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in [
        (QPalette.Window, QColor(36, 36, 40)),
        (QPalette.WindowText, QColor(225, 225, 230)),
        (QPalette.Base, QColor(26, 26, 30)),
        (QPalette.AlternateBase, QColor(40, 40, 46)),
        (QPalette.Text, QColor(225, 225, 230)),
        (QPalette.Button, QColor(52, 52, 58)),
        (QPalette.ButtonText, QColor(225, 225, 230)),
        (QPalette.Highlight, QColor(214, 140, 60)),
        (QPalette.HighlightedText, QColor(20, 20, 20)),
        (QPalette.ToolTipBase, QColor(50, 50, 56)),
        (QPalette.ToolTipText, QColor(225, 225, 230)),
    ]:
        pal.setColor(role, color)
    app.setPalette(pal)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("pkcut")
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    icon = os.path.join(base, "assets", "pkcut.ico")
    if os.path.isfile(icon):
        app.setWindowIcon(QIcon(icon))
    dark_palette(app)
    win = MainWindow()
    win.show()
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        win.load(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
