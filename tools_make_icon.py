"""Render the pkcut icon (a film strip cut by a red blade) to assets/pkcut.ico and .png."""

import sys
from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QApplication


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    # two halves of a film strip with a gap where it was cut
    for x0 in (4, 35):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(64, 104, 160))
        p.drawRoundedRect(QRectF(x0, 14, 25, 36), 3, 3)
        p.setBrush(QColor(20, 20, 26))
        for k in range(3):
            p.drawRect(QRectF(x0 + 3 + k * 8, 17, 4, 4))
            p.drawRect(QRectF(x0 + 3 + k * 8, 43, 4, 4))
        p.setBrush(QColor(150, 190, 240))
        p.drawRect(QRectF(x0 + 3, 24, 19, 16))
    # red blade line through the gap, with a playhead triangle on top
    p.setPen(QPen(QColor(255, 80, 70), 4))
    p.drawLine(QPointF(32, 10), QPointF(32, 60))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 80, 70))
    p.drawPolygon(QPolygonF([QPointF(23, 2), QPointF(41, 2), QPointF(32, 13)]))
    p.end()
    return img


def main() -> None:
    app = QApplication(sys.argv)  # noqa: F841
    out = Path(__file__).resolve().parent / "assets"
    out.mkdir(exist_ok=True)
    render(256).save(str(out / "pkcut.png"))
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        render(size).save(buf, "PNG")
        images.append(Image.open(BytesIO(bytes(buf.data()))).convert("RGBA"))
    images[-1].save(out / "pkcut.ico", sizes=[im.size for im in images], append_images=images[:-1])
    print("wrote", out / "pkcut.ico")


if __name__ == "__main__":
    main()
