"""Render the pkcut icon to assets/pkcut.ico and assets/pkcut.png.

A clip split into two film-strip halves, with a red playhead blade in the gap. Styled to match
the pk tool family (the PK cap of pkcap, pkplayer, pkedit): thick near-black outline and soft
gradients, drawn in a 64-unit box and scaled to each size.
"""

import sys
from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QApplication

INK = QColor("#0A0D18")  # outline colour shared by the pk icons
OUTLINE = 3.6


def _grad(y0, y1, c0, c1):
    g = QLinearGradient(0, y0, 0, y1)
    g.setColorAt(0, QColor(c0))
    g.setColorAt(1, QColor(c1))
    return g


def _pen(width):
    return QPen(INK, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _film_half(p: QPainter, x0: float, x1: float, top: float, bot: float) -> None:
    """Dark film-strip half with sprocket holes down both sides."""
    p.setPen(_pen(OUTLINE))
    p.setBrush(_grad(top, bot, "#2C303B", "#14161D"))
    p.drawRoundedRect(QRectF(x0, top, x1 - x0, bot - top), 6, 6)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#D9DBE1"))
    step = (bot - top - 8) / 4
    for k in range(4):
        y = top + 4 + k * step + (step - 5) / 2
        p.drawRoundedRect(QRectF(x0 + 3.2, y, 5, 5), 1.2, 1.2)
        p.drawRoundedRect(QRectF(x1 - 8.2, y, 5, 5), 1.2, 1.2)


def paint(p: QPainter) -> None:
    # two halves of a blue clip, pulled apart where it was cut
    for x0, x1 in ((3, 29), (35, 61)):
        _film_half(p, x0, x1, 14, 56)
    for x0, x1 in ((11, 25.5), (38.5, 53)):
        p.setPen(_pen(2.2))
        p.setBrush(_grad(20, 50, "#4A9BFF", "#1F5FD0"))
        p.drawRoundedRect(QRectF(x0, 20, x1 - x0, 30), 2.5, 2.5)
    # playhead blade in the gap: outlined red line with a triangle on top
    x, top, bot = 32, 3, 61
    p.setPen(QPen(INK, 7.5, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(x, top + 8), QPointF(x, bot))
    p.setPen(QPen(QColor("#FF3B2E"), 3.6, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(x, top + 8), QPointF(x, bot - 1.8))
    path = QPainterPath()
    path.addPolygon(QPolygonF([QPointF(x - 9, top), QPointF(x + 9, top), QPointF(x, top + 12)]))
    path.closeSubpath()
    p.setPen(_pen(3))
    p.setBrush(_grad(top, top + 12, "#FF6A4A", "#E8261A"))
    p.drawPath(path)


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    paint(p)
    p.end()
    return img


def main() -> None:
    app = QApplication(sys.argv)  # noqa: F841
    out = Path(__file__).resolve().parent / "assets"
    out.mkdir(exist_ok=True)
    render(512).save(str(out / "pkcut.png"))
    images = []
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        render(size).save(buf, "PNG")
        images.append(Image.open(BytesIO(bytes(buf.data()))).convert("RGBA"))
    images[-1].save(out / "pkcut.ico", sizes=[im.size for im in images], append_images=images[:-1])
    print("wrote", out / "pkcut.ico")


if __name__ == "__main__":
    main()
