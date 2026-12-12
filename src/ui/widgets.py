"""通用组件：流式布局、异步海报加载、电影卡片。"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import (
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPixmap
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme


# ---- 流式布局
class FlowLayout(QLayout):
    """自动换行的网格布局（Qt 官方示例移植）。"""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 14, v_spacing: int = 14):
        super().__init__(parent)
        self._items = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y = effective.x(), effective.y()
        line_height = 0

        for item in self._items:
            widget = item.widget()
            if widget is None:
                continue
            space_x = self._h
            space_y = self._v
            next_x = x + item.sizeHint().width() + space_x
            if next_x - space_x > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + space_y
                next_x = x + item.sizeHint().width() + space_x
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))
            x = next_x
            line_height = max(line_height, item.sizeHint().height())

        return y + line_height - rect.y() + m.bottom()


# ---- 异步海报
class _PosterSignals(QObject):
    ready = Signal(str, object)   # bytes 或 None


# PySide6 里 QThreadPool.start() 之后，如果 Python 侧没有引用这个 QRunnable，
# 它会被 GC 回收，表现为部分海报一直停在「加载中」。用模块级 set 持有引用来
# 避开这个问题，任务结束后移除。
_ACTIVE_POSTERS: set = set()


class PosterTask(QRunnable):
    """在线程池里下载一张海报，完成后回调到主线程。"""

    def __init__(self, service, url: str, size: str, callback: Callable[[str, object], None]):
        super().__init__()
        self.service = service
        self.url = url
        self.size = size
        self.signals = _PosterSignals()
        self.signals.ready.connect(callback)
        self.setAutoDelete(True)

    def run(self):
        data = None
        try:
            data = self.service.poster_bytes(self.url, self.size)
        except Exception:
            data = None
        # 无论成功失败都发一次，让上层能收尾（否则任务引用不会释放）
        # 但卡片可能已经被切换城市/刷新销毁了：此时 signals 的 C++ 对象已删，
        # 直接 emit 会抛 "Signal source has been deleted"（线程里刷一屏红字）。
        if not isValid(self.signals):
            _ACTIVE_POSTERS.discard(self)
            return
        try:
            self.signals.ready.emit(self.url, data)
        except RuntimeError:
            _ACTIVE_POSTERS.discard(self)


def start_poster_task(service, url: str, size: str, callback) -> PosterTask:
    """提交海报下载任务，并持有任务对象的引用，避免下载途中被回收。"""
    task = PosterTask(service, url, size, callback)
    _ACTIVE_POSTERS.add(task)
    task.signals.ready.connect(lambda *_args: _ACTIVE_POSTERS.discard(task))
    QThreadPool.globalInstance().start(task)
    return task


class PosterLabel(QLabel):
    """海报控件：先显示占位图，异步载入完成后淡入。"""

    clicked = Signal()

    def __init__(self, width: int, height: int, parent=None):
        super().__init__(parent)
        self._w, self._h = width, height
        self.setFixedSize(width, height)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setObjectName("PosterPlaceholder")
        self.setText("加载中")
        self._url = ""
        self._pixmap: Optional[QPixmap] = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def load(self, service, url: str, size: str = "list"):
        self._url = url
        if not url:
            self.setText("无海报")
            return
        start_poster_task(service, url, size, self._on_ready)

    def _on_ready(self, url: str, data):
        if url != self._url:
            return  # 已经被复用给别的电影，丢弃
        if not data:
            self.setText("无海报")
            return
        pix = QPixmap()
        if not pix.loadFromData(data):
            self.setText("无海报")
            return
        scaled = pix.scaled(
            self._w, self._h,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        # 居中裁剪
        x = max(0, (scaled.width() - self._w) // 2)
        y = max(0, (scaled.height() - self._h) // 2)
        self._pixmap = scaled.copy(x, y, self._w, self._h)
        self.setText("")
        self.update()

    def paintEvent(self, event):
        if self._pixmap is not None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(0, 0, self._pixmap)
            painter.end()
        else:
            super().paintEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            # 必须吞掉：QLabel 默认 ignore 鼠标事件，会继续冒泡到父控件
            # MovieCard.mousePressEvent，导致一次点击发出两次 clicked、弹出两个详情窗。
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 双击的第二下走这里：吞掉即可，别让它冒泡到 MovieCard.double_clicked
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


# ---- 星级条
class StarBar(QWidget):
    """把 0-5 的评分画成五颗星（支持半星）。"""

    def __init__(self, parent=None, size: int = 14):
        super().__init__(parent)
        self._value = 0.0
        self._size = size
        self.setFixedSize(size * 5 + 4, size + 2)

    def set_value(self, value: float):
        self._value = max(0.0, min(5.0, float(value or 0)))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = painter.font()
        font.setPixelSize(self._size + 2)
        painter.setFont(font)
        fm = QFontMetrics(font)
        step = self._size + 1
        for i in range(5):
            x = i * step
            painter.setPen(QColor("#dcdfe6"))
            painter.drawText(QRect(x, 0, step, self._size + 2),
                             Qt.AlignmentFlag.AlignLeft, "★")
            fill = max(0.0, min(1.0, self._value - i))
            if fill > 0:
                painter.save()
                painter.setClipRect(QRect(x, 0, int(step * fill), self._size + 2))
                painter.setPen(QColor(theme.ORANGE))
                painter.drawText(QRect(x, 0, step, self._size + 2),
                                 Qt.AlignmentFlag.AlignLeft, "★")
                painter.restore()
        painter.end()


# ---- 电影卡片
class MovieCard(QFrame):
    clicked = Signal(str)   # subject_id
    double_clicked = Signal(str)

    CARD_W = 170

    def __init__(self, movie, service, parent=None):
        super().__init__(parent)
        self.movie = movie
        self.setObjectName("MovieCard")
        self.setFixedWidth(self.CARD_W)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.poster = PosterLabel(self.CARD_W - 20, int((self.CARD_W - 20) * 1.42))
        self._service = service
        self._poster_requested = False
        self.poster.clicked.connect(self._emit_clicked)
        layout.addWidget(self.poster, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel(movie.title)
        title.setObjectName("CardTitle")
        title.setWordWrap(False)
        title.setToolTip(movie.title)
        title.setFixedWidth(self.CARD_W - 20)
        title.setText(self._elide(title, movie.title))
        layout.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.setContentsMargins(0, 0, 0, 0)
        if movie.score and movie.score not in ("0", ""):
            score = QLabel(movie.score)
            score.setObjectName("CardScore")
            row.addWidget(score)
        else:
            no_score = QLabel("暂无评分")
            no_score.setObjectName("CardMeta")
            row.addWidget(no_score)

        votes = QLabel(f"{movie.vote_count}人评" if movie.vote_count else "")
        votes.setObjectName("CardMeta")
        row.addWidget(votes)
        row.addStretch(1)
        layout.addLayout(row)

        meta = QLabel(movie.duration or movie.region or "")
        meta.setObjectName("CardMeta")
        meta.setText(self._elide(meta, f"{movie.region}  {movie.duration}".strip()))
        layout.addWidget(meta)

    def ensure_poster(self):
        """懒加载：滚动到可见区域才真正下载海报。

        80 部电影一次性排队下载会挤满线程池，靠后的卡片要等好几秒；
        交给主窗口按可见区域触发，滚动到哪加载到哪。
        """
        if self._poster_requested:
            return
        if not self.movie.poster:
            self.poster.setText("无海报")
            return
        self._poster_requested = True
        self.poster.load(self._service, self.movie.poster, "list")

    @staticmethod
    def _elide(label: QLabel, text: str) -> str:
        fm = QFontMetrics(label.font())
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, label.width() or 150)

    def _emit_clicked(self):
        self.clicked.emit(self.movie.subject_id)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.movie.subject_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.double_clicked.emit(self.movie.subject_id)
        super().mouseDoubleClickEvent(event)
