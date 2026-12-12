"""主窗口：正在热映列表 + 城市切换 + 搜索。"""
from __future__ import annotations

import time
from typing import List, Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from douban.listing import City, Movie
from . import theme
from .city_dialog import CityDialog
from .detail_window import DetailWindow
from .widgets import FlowLayout, MovieCard


# ---- 后台任务
class _ListingSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class ListingTask(QRunnable):
    def __init__(self, service, city: City, force: bool = False):
        super().__init__()
        self.service = service
        self.city = city
        self.force = force
        self.signals = _ListingSignals()
        self.setAutoDelete(True)

    def run(self):
        try:
            movies = self.service.movies(self.city, force=self.force)
            if not movies:
                self.signals.failed.emit("没有解析到影片，豆瓣页面结构可能变化")
            else:
                self.signals.finished.emit(movies)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _CitiesSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class CitiesTask(QRunnable):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self.signals = _CitiesSignals()
        self.setAutoDelete(True)

    def run(self):
        try:
            self.signals.finished.emit(self.service.cities())
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _SearchSignals(QObject):
    finished = Signal(object)


class GlobalSearchTask(QRunnable):
    def __init__(self, service, query: str):
        super().__init__()
        self.service = service
        self.query = query
        self.signals = _SearchSignals()
        self.setAutoDelete(True)

    def run(self):
        self.signals.finished.emit(self.service.search_global(self.query))


# ---- 主窗口
class MainWindow(QMainWindow):
    def __init__(self, service, default_city: Optional[City] = None):
        super().__init__()
        self.service = service
        self.cities: List[City] = []
        self.city: Optional[City] = default_city
        self.movies: List[Movie] = []
        self._showing_global = False
        self._detail_windows = []

        self.setWindowTitle("逗半热映 - 正在上映的电影")
        self.resize(1220, 840)
        self.setMinimumSize(900, 620)

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        vbox.addWidget(self._build_topbar())

        # 离线提示条（数据来自本地缓存时显示）
        self.offline_bar = QLabel("")
        self.offline_bar.setObjectName("OfflineBar")
        self.offline_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.offline_bar.setFixedHeight(28)
        self.offline_bar.setStyleSheet(
            "background:#fff7e0; color:#8a5a00; border-bottom:1px solid #f0dba8;"
            " font-size:12px; padding:0 10px;"
        )
        self.offline_bar.hide()
        vbox.addWidget(self.offline_bar)

        # 最近浏览条（来自本地数据库，没历史时整条隐藏，不占高度）
        self.history_bar = QWidget()
        self.history_bar.setObjectName("Root")
        self.history_bar.setFixedHeight(38)
        self.history_bar.setStyleSheet(
            "background:#fbfdfb; border-bottom:1px solid #eef3ee;"
        )
        h_lay = QHBoxLayout(self.history_bar)
        h_lay.setContentsMargins(20, 0, 20, 0)
        h_lay.setSpacing(8)
        h_title = QLabel("最近浏览")
        h_title.setStyleSheet("color:#7c8d7c; font-size:12px;")
        h_lay.addWidget(h_title)
        self.history_row = QHBoxLayout()
        self.history_row.setSpacing(8)
        h_lay.addLayout(self.history_row)
        h_lay.addStretch(1)
        self.history_bar.hide()
        vbox.addWidget(self.history_bar)

        # 列表区
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.container = QWidget()
        self.container.setObjectName("Root")
        self.flow = FlowLayout(self.container, margin=20, h_spacing=14, v_spacing=16)
        self.scroll.setWidget(self.container)
        self.scroll.verticalScrollBar().valueChanged.connect(self._pump_posters)
        self._cards = []
        # 空闲补齐：快速滚过时中间行会被跳过，这里按顺序慢慢补齐
        self._fill_timer = QTimer(self)
        self._fill_timer.setInterval(120)
        self._fill_timer.timeout.connect(self._fill_next_row)
        vbox.addWidget(self.scroll, 1)

        # 空态 / 错误提示层（同一个 label 复用）
        self.message_widget = QWidget()
        self.message_widget.setObjectName("Root")
        msg_lay = QVBoxLayout(self.message_widget)
        msg_lay.setSpacing(10)
        msg_lay.addStretch(1)
        self.message_title = QLabel("")
        self.message_title.setObjectName("EmptyTitle")
        self.message_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        msg_lay.addWidget(self.message_title)
        self.message_detail = QLabel("")
        self.message_detail.setObjectName("Hint")
        self.message_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_detail.setWordWrap(True)
        msg_lay.addWidget(self.message_detail)
        row = QHBoxLayout()
        row.addStretch(1)
        self.message_button = QPushButton("重试")
        self.message_button.setObjectName("RefreshButton")
        self.message_button.clicked.connect(self._on_message_action)
        self.message_button.hide()
        row.addWidget(self.message_button)
        self.message_action = "reload"
        row.addStretch(1)
        msg_lay.addLayout(row)
        msg_lay.addStretch(1)
        vbox.addWidget(self.message_widget, 1)
        self.message_widget.hide()

        # 状态栏
        status = QFrame()
        status.setFixedHeight(30)
        status.setStyleSheet(f"background:{theme.CARD}; border-top:1px solid {theme.BORDER};")
        s_lay = QHBoxLayout(status)
        s_lay.setContentsMargins(20, 0, 20, 0)
        self.status = QLabel("就绪")
        self.status.setObjectName("Status")
        s_lay.addWidget(self.status)
        s_lay.addStretch(1)
        self.pow_label = QLabel("")
        self.pow_label.setObjectName("Status")
        s_lay.addWidget(self.pow_label)
        vbox.addWidget(status)

        # 启动流程
        if self.city is None:
            self.city = City(city_id="108288", pinyin="beijing", name="北京")
        self.city_button.setText(f"{self.city.name} ▾")
        QTimer.singleShot(0, self._startup)

    # ---- 顶部栏
    def _build_topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(60)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(20, 0, 20, 0)
        lay.setSpacing(12)

        mark = QLabel("逗半")
        mark.setObjectName("BrandMark")
        brand = QLabel("正在热映")
        brand.setObjectName("Brand")
        lay.addWidget(mark)
        lay.addWidget(brand)

        lay.addSpacing(10)
        self.city_button = QPushButton("选择城市 ▾")
        self.city_button.setObjectName("CityButton")
        self.city_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.city_button.clicked.connect(self._choose_city)
        lay.addWidget(self.city_button)

        lay.addStretch(1)

        self.search = QLineEdit()
        self.search.setObjectName("SearchBox")
        self.search.setPlaceholderText("搜索当前城市的电影（片名 / 导演 / 主演）")
        self.search.setFixedWidth(320)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        lay.addWidget(self.search)

        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("RefreshButton")
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(lambda: self._load_listing(force=True))
        lay.addWidget(self.refresh_button)

        return bar

    # ---- 启动
    def _startup(self):
        self._set_status("正在获取城市列表…")
        task = CitiesTask(self.service)
        task.signals.finished.connect(self._on_cities)
        task.signals.failed.connect(lambda m: self._set_status(f"城市列表获取失败：{m}"))
        QThreadPool.globalInstance().start(task)
        self._load_listing()
        self._reload_history()

    def _on_cities(self, cities):
        self.cities = cities or []
        # 列表状态更有价值：只在列表还没数据时用城市数占位
        if self.movies:
            self._set_status(
                f"「{self.city.name}」正在热映 "
                f"{sum(1 for m in self.movies if m.is_now_playing)} 部"
            )
        else:
            self._set_status(f"已加载 {len(self.cities)} 个城市，正在获取片单…")

    # ---- 列表加载
    def _load_listing(self, force: bool = False):
        if self.city is None:
            return
        self._showing_global = False
        self._set_loading(True)
        self._set_status(f"正在获取「{self.city.name}」正在热映…")
        self.refresh_button.setEnabled(False)

        task = ListingTask(self.service, self.city, force=force)
        task.signals.finished.connect(self._on_listing)
        task.signals.failed.connect(self._on_listing_failed)
        QThreadPool.globalInstance().start(task)

    def _on_listing(self, movies):
        self.movies = movies
        self._set_loading(False)
        self.refresh_button.setEnabled(True)
        now = [m for m in movies if m.is_now_playing]

        source = getattr(self.service, "listing_source", "net")
        if source == "stale":
            when = self.service.listing_cached_at(self.city) or "更早"
            self.offline_bar.setText(
                f"离线模式：当前无法访问豆瓣，显示的是本地缓存（片单截至 {when}）。"
                f"联网后点「刷新」可更新。"
            )
            self.offline_bar.show()
        else:
            self.offline_bar.hide()

        self._set_status(
            f"「{self.city.name}」正在热映 {len(now)} 部"
            f"（另有 {len(movies) - len(now)} 部即将上映）"
        )
        self._render_cards(now)

    def _on_listing_failed(self, message: str):
        self._set_loading(False)
        self.refresh_button.setEnabled(True)
        self._set_status(f"加载失败：{message}")
        self._show_message(
            "没能拿到这一批数据",
            f"{message}\n\n"
            f"「{self.city.name}」的片单还没有本地缓存，需要联网才能获取。",
            "重试",
            "reload",
        )

    # ---- 最近浏览
    def _reload_history(self):
        """从本地库读浏览历史（最多 10 条），没记录就整条隐藏。"""
        try:
            rows = self.service.history(10)
        except Exception:
            rows = []
        while self.history_row.count():
            item = self.history_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        shown = 0
        for r in rows:
            title = (r.get("title") or "").strip()
            if not title:
                continue
            btn = QPushButton(title if len(title) <= 12 else title[:11] + "…")
            btn.setToolTip(
                f"{title}\n浏览于 "
                f"{time.strftime('%m-%d %H:%M', time.localtime(r.get('viewed_at') or 0))}"
            )
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton{background:#f2f6f2; border:1px solid #dbe8db;"
                " border-radius:12px; padding:3px 12px; color:#33502f; font-size:12px;}"
                "QPushButton:hover{background:#e6f4e6; border-color:#00b51d;}"
            )
            btn.clicked.connect(
                lambda _=False, sid=r.get("subject_id"): self._open_detail(sid)
            )
            self.history_row.addWidget(btn)
            shown += 1
        self.history_bar.setVisible(bool(shown))

    # ---- 渲染
    def _pump_posters(self, *_):
        """只给滚到可见区域（上下各预载一屏）的卡片下发海报下载任务。"""
        if not self._cards:
            return
        bar = self.scroll.verticalScrollBar()
        viewport_h = self.scroll.viewport().height() or 800
        offset = bar.value()
        margin = 240
        top = offset - margin
        bottom = offset + viewport_h + margin

        rows = {}
        for card in self._cards:
            rows.setdefault(card.geometry().y(), []).append(card)

        for y in sorted(rows):
            row_h = rows[y][0].height()
            if y + row_h < top:
                continue          # 上方已滚过，不加载
            if y > bottom:
                break             # 下方还没轮到
            for card in rows[y]:
                card.ensure_poster()

    def _fill_next_row(self):
        """每次补一行（同 y 的卡片），直到全部下发完。"""
        pending = [c for c in self._cards if not c._poster_requested]
        if not pending:
            self._fill_timer.stop()
            return
        y0 = pending[0].geometry().y()
        for card in pending[:12]:
            if card.geometry().y() != y0:
                break
            card.ensure_poster()

    def _clear_cards(self):
        self._fill_timer.stop()
        self._cards = []
        while self.flow.count():
            item = self.flow.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _render_cards(self, movies: List[Movie]):
        self._clear_cards()
        self.message_widget.hide()
        self.scroll.show()

        if not movies:
            self._show_message(
                "没有匹配的电影",
                "换个关键词试试，或者到豆瓣站内搜索。",
                "在全站搜索",
                "global",
            )
            return

        self._cards = []
        for m in movies:
            card = MovieCard(m, self.service)
            card.clicked.connect(self._open_detail)
            self.flow.addWidget(card)
            self._cards.append(card)
        self.container.updateGeometry()
        self.scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(0, self._pump_posters)
        self._fill_timer.start()

    def _show_message(self, title: str, detail: str, button: str, action: str):
        self._clear_cards()
        self.scroll.hide()
        self.message_widget.show()
        self.message_title.setText(title)
        self.message_detail.setText(detail)
        self.message_action = action
        self.message_button.setText(button)
        self.message_button.setVisible(bool(button))

    def _on_message_action(self):
        if self.message_action == "global":
            self._search_global()
        else:
            self._load_listing(force=True)

    # ---- 搜索
    def _on_search(self, text: str):
        if self._showing_global:
            return
        q = text.strip()
        if not q:
            now = [m for m in self.movies if m.is_now_playing]
            self._render_cards(now)
            if self.movies:
                self._set_status(f"「{self.city.name}」正在热映 {len(now)} 部")
            return
        hits = self.service.search_local(self.movies, q)
        if hits:
            self._render_cards(hits)
            self._set_status(f"在「{self.city.name}」片单中搜到 {len(hits)} 部")
            return

        # 当前城市片单里没有 -> 查本地数据库（跨城市、离线可用）
        db_hits = self.service.search_db(q)
        total = self.service.db_movie_count()
        if db_hits:
            self._render_cards(db_hits)
            self._set_status(
                f"「{self.city.name}」片单里没有，本地资料库搜到 {len(db_hits)} 部"
                f"（库内共 {total} 部，离线可用）"
            )
            return

        self._show_message(
            "没有匹配的电影",
            f"「{self.city.name}」片单和本地资料库（{total} 部）里都没有。\n"
            "换个关键词试试，或者到豆瓣站内搜索。",
            "在全站搜索",
            "global",
        )
        self._set_status(f"没有搜到「{q}」")

    def _search_global(self):
        q = self.search.text().strip()
        if not q:
            return
        self._set_status(f"正在豆瓣全站搜索「{q}」…")
        self.message_detail.setText("正在搜索…")
        task = GlobalSearchTask(self.service, q)
        task.signals.finished.connect(self._on_global_results)
        QThreadPool.globalInstance().start(task)

    def _on_global_results(self, items):
        if not items:
            err = getattr(self.service, "last_search_error", "")
            if err:
                self._show_message(
                    "全站搜索连不上豆瓣",
                    "全站搜索需要联网，现在连不上豆瓣。\n"
                    "离线时只能搜索已经缓存过的城市片单。",
                    "返回片单",
                    "reload",
                )
            else:
                self._show_message(
                    "全站也没有搜到", "换个关键词试试，比如只输入片名的一部分。", "返回片单", "reload"
                )
            return
        self._showing_global = True
        movies = [
            Movie(
                subject_id=it["subject_id"],
                title=it.get("title") or it.get("sub_title") or "",
                release=it.get("year", ""),
                poster=it.get("poster", ""),
                category="nowplaying",
            )
            for it in items
        ]
        self._render_cards(movies)
        self._set_status(f"豆瓣全站搜索到 {len(movies)} 条（点击可看详情）")

    # ---- 城市
    def _choose_city(self):
        if not self.cities:
            self._set_status("城市列表尚未就绪，稍后再试或点刷新")
            return
        dlg = CityDialog(self.cities, self.city, self)
        if dlg.exec() and dlg.selected_city is not None:
            self.city = dlg.selected_city
            self.city_button.setText(f"{self.city.name} ▾")
            self.search.clear()
            self._load_listing()

    # ---- 详情
    def _open_detail(self, subject_id: str):
        # 同一部片子已经有窗口开着就前置它，避免连点或双击开出一排窗口
        alive = []
        for w in self._detail_windows:
            try:
                if w.subject_id == subject_id and w.isVisible():
                    w.raise_()
                    w.activateWindow()
                    alive.append(w)
                    self._detail_windows = alive
                    return
                alive.append(w)
            except RuntimeError:
                continue          # 窗口已销毁，丢掉引用
        self._detail_windows = alive

        title = ""
        for m in self.movies:
            if m.subject_id == subject_id:
                title = m.title
                break
        win = DetailWindow(self.service, subject_id, title_hint=title, parent=self)
        win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        win.show()
        self._detail_windows.append(win)
        QTimer.singleShot(1500, self._reload_history)   # 详情抓完才有历史记录

    # ---- 状态
    def _set_status(self, text: str):
        self.status.setText(text)
        n = self.service.pow_count
        self.pow_label.setText(f"校验 {n} 次" if n else "")

    def _set_loading(self, loading: bool):
        if loading:
            self.search.setEnabled(False)
            self._clear_cards()
            self.scroll.hide()
            self.message_widget.show()
            self.message_title.setText("正在加载…")
            self.message_detail.setText("正在获取当前城市的排片")
            self.message_button.hide()
        else:
            self.search.setEnabled(True)
