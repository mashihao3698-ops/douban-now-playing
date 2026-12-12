"""应用图标：QPainter 直接绘制，不依赖外部图片。

这是第三方工具，图标不能用豆瓣的标识（绿底白色「豆」字方块）。这里画绿底
加一颗白色五角星，跟主题色一致，也能表达电影评分的含义。

运行时窗口图标（app.py）和打包用的 exe 图标（build_exe.py）都调用这里，
所以抽成共用函数，改一处两边都生效。
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap, QPolygonF

# 主题色，与 ui/theme.py 的 GREEN 保持一致
ICON_BG = "#00b51d"
ICON_FG = "#ffffff"


def build_app_pixmap(size: int) -> QPixmap:
    """画一个 size×size 的图标：绿底圆角方块 + 居中白色五角星。"""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 底：圆角方块
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(ICON_BG))
    margin = max(1, round(size * 0.04))
    radius = size * 0.22
    p.drawRoundedRect(
        margin, margin, size - 2 * margin, size - 2 * margin, radius, radius
    )

    # 白：五角星（外接圆半径 = 0.30 * size，内接 = 外接 * 0.382，经典五角星比例）
    cx = cy = size / 2.0
    outer = size * 0.30
    inner = outer * 0.382
    pts = []
    # 从正上方（-90°）起，每 36° 一个顶点，外/内交替
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = outer if i % 2 == 0 else inner
        pts.append(QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)))
    p.setBrush(QColor(ICON_FG))
    p.drawPolygon(QPolygonF(pts))
    p.end()
    return pix
