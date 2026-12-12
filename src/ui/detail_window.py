"""电影详情窗口：简介、评分分布、演职员、短评。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from douban.detail import MovieDetail
from . import theme
from .widgets import PosterLabel, StarBar


# ---- 后台抓取
_ACTIVE_DETAILS: set = set()   # 防 GC（同 widgets.PosterTask）


class _DetailSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)
    progress = Signal(str)


class DetailTask(QRunnable):
    def __init__(self, service, subject_id: str):
        super().__init__()
        self.service = service
        self.subject_id = subject_id
        self.signals = _DetailSignals()
        self.setAutoDelete(True)

    def _emit(self, signal, *args) -> None:
        """安全发信号。

        用户可能在详情还没抓完就关掉窗口，此时 signals 的 C++ 对象已随窗口销毁，
        直接 emit 会抛 "Signal source has been deleted"（线程里还会打一堆红字）。
        """
        if not isValid(self.signals):
            return
        try:
            signal.emit(*args)
        except RuntimeError:      # 接收方（窗口）也可能已被销毁
            pass

    def run(self):
        try:
            self._emit(self.signals.progress, "正在加载详情…")
            detail = self.service.fetch_detail(self.subject_id)
            self._emit(self.signals.finished, detail)
        except Exception as exc:  # 网络/风控/解析失败都转成 UI 提示
            self._emit(self.signals.failed, str(exc))


def _hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color: {theme.BORDER}; background: {theme.BORDER}; max-height: 1px;")
    return line


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("SectionTitle")
    return label


class DetailWindow(QDialog):
    def __init__(self, service, subject_id: str, title_hint: str = "", parent=None):
        super().__init__(parent)
        self.service = service
        self.subject_id = subject_id
        self.setWindowTitle(title_hint or "电影详情")
        self.resize(1010, 780)
        self.setObjectName("DetailRoot")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        outer.addWidget(self.scroll)

        self.body = QWidget()
        self.body.setObjectName("DetailRoot")
        self.vbox = QVBoxLayout(self.body)
        self.vbox.setContentsMargins(28, 24, 28, 28)
        self.vbox.setSpacing(16)
        self.scroll.setWidget(self.body)

        # 加载中提示
        self.loading = QLabel("正在加载详情…")
        self.loading.setObjectName("Hint")
        self.loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.vbox.addWidget(self.loading)
        self.vbox.addStretch(1)

        self._task = DetailTask(service, subject_id)
        self._task.signals.progress.connect(self.loading.setText)
        self._task.signals.finished.connect(self._render)
        self._task.signals.failed.connect(self._on_failed)
        _ACTIVE_DETAILS.add(self._task)
        self._task.signals.finished.connect(lambda *_: _ACTIVE_DETAILS.discard(self._task))
        self._task.signals.failed.connect(lambda *_: _ACTIVE_DETAILS.discard(self._task))
        QThreadPool.globalInstance().start(self._task)

    # ---- 失败
    def _on_failed(self, message: str):
        self.loading.setText(
            f"加载失败：{message}\n\n"
            "可能是网络不可用，且本地没有这部片子的详情缓存。\n"
            "看过的电影会自动缓存，断网时再次打开仍可查看。"
        )

    # ---- 渲染
    def _clear(self):
        while self.vbox.count():
            item = self.vbox.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _render(self, d: MovieDetail):
        self._clear()
        self.setWindowTitle(f"{d.title} - 逗半电影")

        if getattr(d, "from_cache", False):
            note = QLabel("离线缓存 · 这是本地保存的详情，内容可能不是最新（联网后重新打开可更新）")
            note.setWordWrap(True)
            note.setStyleSheet(
                "background:#fff7e0; color:#8a5a00; border:1px solid #f0dba8;"
                " border-radius:6px; padding:8px 12px; font-size:12px;"
            )
            self.vbox.addWidget(note)

        # ---- 顶部：海报 + 基本信息
        top = QHBoxLayout()
        top.setSpacing(24)

        poster = PosterLabel(230, 320)
        poster.load(self.service, d.poster, "detail")
        top.addWidget(poster, 0, Qt.AlignmentFlag.AlignTop)

        right = QVBoxLayout()
        right.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        t = QLabel(d.title or "未知片名")
        t.setObjectName("DetailTitle")
        t.setWordWrap(True)
        title_row.addWidget(t)
        if d.year:
            y = QLabel(d.year)
            y.setObjectName("DetailYear")
            title_row.addWidget(y, 0, Qt.AlignmentFlag.AlignBottom)
        title_row.addStretch(1)
        right.addLayout(title_row)

        # 评分区
        score_row = QHBoxLayout()
        score_row.setSpacing(12)
        if d.rating:
            rating = QLabel(d.rating)
            rating.setObjectName("DetailRating")
            score_row.addWidget(rating, 0, Qt.AlignmentFlag.AlignVCenter)
        stars = StarBar(size=17)
        stars.set_value((float(d.rating) / 2) if d.rating else 0)
        score_row.addWidget(stars, 0, Qt.AlignmentFlag.AlignVCenter)
        count = QLabel(f"{d.rating_count} 人评价" if d.rating_count else "")
        count.setObjectName("KeyLabel")
        score_row.addWidget(count, 0, Qt.AlignmentFlag.AlignVCenter)
        if d.rank:
            rank = QLabel(f"　{d.rank}")
            rank.setObjectName("KeyLabel")
            rank.setStyleSheet(f"color: {theme.GREEN_DARK}; font-weight: 600;")
            score_row.addWidget(rank, 0, Qt.AlignmentFlag.AlignVCenter)
        score_row.addStretch(1)
        right.addLayout(score_row)

        # 类型标签
        if d.genres:
            genre_row = QHBoxLayout()
            genre_row.setSpacing(6)
            for g in d.genres[:6]:
                chip = QLabel(g)
                chip.setStyleSheet(
                    f"background:#f0fbf1; color:{theme.GREEN_DARK}; border-radius:9px;"
                    f"padding:2px 10px; font-size:12px;"
                )
                genre_row.addWidget(chip, 0, Qt.AlignmentFlag.AlignLeft)
            genre_row.addStretch(1)
            right.addLayout(genre_row)

        # info 键值表
        if d.info:
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(6)
            row = 0
            for key, val in d.info.items():
                k = QLabel(key)
                k.setObjectName("KeyLabel")
                k.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
                k.setFixedWidth(84)
                v = QLabel(val)
                v.setObjectName("ValLabel")
                v.setWordWrap(True)
                grid.addWidget(k, row, 0)
                grid.addWidget(v, row, 1)
                row += 1
            wrap = QWidget()
            wrap.setLayout(grid)
            right.addWidget(wrap)

        # 好于百分比
        if d.better_than:
            better = QLabel("　".join(d.better_than))
            better.setObjectName("ValLabel")
            right.addWidget(better)

        right.addStretch(1)

        # 豆瓣原页
        link = QPushButton("在豆瓣打开此条目 →")
        link.setObjectName("LinkButton")
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.setFixedWidth(180)
        link.clicked.connect(lambda: self._open_url(d.source_url))
        right.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)

        top_box = QWidget()
        top_box.setLayout(right)
        top.addWidget(top_box, 1)
        top_wrap = QWidget()
        top_wrap.setLayout(top)
        self.vbox.addWidget(top_wrap)

        # ---- 评分分布
        if d.rating_weight:
            self.vbox.addWidget(_hline())
            self.vbox.addWidget(_section("评分分布"))
            dist = QGridLayout()
            dist.setHorizontalSpacing(10)
            dist.setVerticalSpacing(4)
            for i, key in enumerate(["5星", "4星", "3星", "2星", "1星"]):
                val = d.rating_weight.get(key, "")
                label = QLabel(key)
                label.setObjectName("KeyLabel")
                label.setFixedWidth(36)
                bar = QProgressBar()
                bar.setRange(0, 100)
                try:
                    bar.setValue(int(float(val.rstrip("%"))))
                except (ValueError, AttributeError):
                    bar.setValue(0)
                bar.setTextVisible(False)
                bar.setFixedHeight(8)
                bar.setStyleSheet(
                    "QProgressBar { background:#eef0f3; border:none; border-radius:4px; }"
                    f"QProgressBar::chunk {{ background:{theme.ORANGE}; border-radius:4px; }}"
                )
                pct = QLabel(val)
                pct.setObjectName("KeyLabel")
                pct.setFixedWidth(48)
                dist.addWidget(label, i, 0)
                dist.addWidget(bar, i, 1)
                dist.addWidget(pct, i, 2)
            dist.setColumnStretch(1, 1)
            dist_wrap = QWidget()
            dist_wrap.setLayout(dist)
            self.vbox.addWidget(dist_wrap)

        # ---- 简介
        if d.summary:
            self.vbox.addWidget(_hline())
            self.vbox.addWidget(_section("剧情简介"))
            summary = QLabel(d.summary.strip())
            summary.setObjectName("SummaryText")
            summary.setWordWrap(True)
            summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.vbox.addWidget(summary)
            if not d.summary_complete:
                tip = QLabel("（未登录只能拿到截断版简介）")
                tip.setObjectName("Hint")
                self.vbox.addWidget(tip)

        # ---- 演职员
        if d.celebrities:
            self.vbox.addWidget(_hline())
            self.vbox.addWidget(_section("演职员"))
            row = QHBoxLayout()
            row.setSpacing(16)
            for c in d.celebrities[:8]:
                card = QVBoxLayout()
                card.setSpacing(4)
                avatar = PosterLabel(92, 122)
                avatar.load(self.service, c.avatar, "list")
                avatar.setCursor(Qt.CursorShape.ArrowCursor)
                card.addWidget(avatar, 0, Qt.AlignmentFlag.AlignHCenter)
                name = QLabel(c.name)
                name.setObjectName("CardTitle")
                name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                name.setFixedWidth(92)
                name.setToolTip(c.name)
                card.addWidget(name)
                role = QLabel(c.role)
                role.setObjectName("CardMeta")
                role.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                role.setWordWrap(True)
                role.setFixedWidth(92)
                card.addWidget(role)
                box = QWidget()
                box.setLayout(card)
                row.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)
            row.addStretch(1)
            wrap = QWidget()
            wrap.setLayout(row)
            self.vbox.addWidget(wrap)

        # ---- 短评
        comments = d.all_comments or d.hot_comments
        self.vbox.addWidget(_hline())
        head = QHBoxLayout()
        head.addWidget(_section("短评"))
        if d.comments_total:
            total = QLabel(f"（{d.comments_total}，未登录仅展示首屏）")
            total.setObjectName("Hint")
            head.addWidget(total)
        head.addStretch(1)
        head_wrap = QWidget()
        head_wrap.setLayout(head)
        self.vbox.addWidget(head_wrap)

        if not comments:
            empty = QLabel("暂无短评（可能被豆瓣限流，稍后重试）")
            empty.setObjectName("Hint")
            self.vbox.addWidget(empty)
        else:
            for c in comments[:20]:
                self.vbox.addWidget(self._comment_card(c))

        # ---- 推荐
        if d.recommendations:
            self.vbox.addWidget(_hline())
            self.vbox.addWidget(_section("喜欢这部电影的人也喜欢"))
            rec_row = QHBoxLayout()
            rec_row.setSpacing(12)
            for r in d.recommendations[:10]:
                box = QVBoxLayout()
                box.setSpacing(4)
                pic = PosterLabel(96, 136)
                pic.load(self.service, r.get("poster", ""), "list")
                box.addWidget(pic, 0, Qt.AlignmentFlag.AlignHCenter)
                name = QLabel(r.get("title", ""))
                name.setObjectName("CardMeta")
                name.setFixedWidth(96)
                name.setWordWrap(True)
                box.addWidget(name)
                w = QWidget()
                w.setLayout(box)
                rec_row.addWidget(w, 0, Qt.AlignmentFlag.AlignTop)
            rec_row.addStretch(1)
            wrap = QWidget()
            wrap.setLayout(rec_row)
            self.vbox.addWidget(wrap)

        self.vbox.addStretch(1)

    # ---- 工具
    def _comment_card(self, c) -> QWidget:
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background:#fafbfc; border:1px solid {theme.BORDER};"
            f" border-radius:8px; }}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        user = QLabel(c.user or "匿名")
        user.setObjectName("CardTitle")
        head.addWidget(user)
        if c.star:
            s = StarBar(size=12)
            s.set_value(c.star)
            head.addWidget(s)
        if c.date:
            date = QLabel(c.date)
            date.setObjectName("CardMeta")
            head.addWidget(date)
        if c.useful:
            useful = QLabel(f"{c.useful} 有用")
            useful.setObjectName("CardMeta")
            head.addWidget(useful)
        head.addStretch(1)
        lay.addLayout(head)

        text = QLabel(c.text)
        text.setObjectName("SummaryText")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(text)
        return card

    def _open_url(self, url: str):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        if url:
            QDesktopServices.openUrl(QUrl(url))
