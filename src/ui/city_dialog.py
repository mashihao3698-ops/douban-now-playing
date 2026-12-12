"""城市选择对话框：343 个城市，支持拼音/中文过滤。"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from douban.listing import City

HOT_CITIES = ["北京", "上海", "广州", "深圳", "成都", "杭州", "武汉", "南京", "西安", "重庆"]


class CityDialog(QDialog):
    def __init__(self, cities: List[City], current: Optional[City] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择城市")
        self.resize(640, 560)
        self.selected_city: Optional[City] = None
        self._cities = cities

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel(f"共 {len(cities)} 个城市，支持中文或拼音搜索")
        title.setObjectName("Hint")
        layout.addWidget(title)

        self.search = QLineEdit()
        self.search.setObjectName("SearchBox")
        self.search.setPlaceholderText("输入城市名或拼音，如 上海 / shanghai")
        self.search.textChanged.connect(self._apply_filter)
        layout.addWidget(self.search)

        self.listw = QListWidget()
        self.listw.setObjectName("CityList")
        self.listw.setViewMode(QListView.ViewMode.IconMode)
        self.listw.setFlow(QListView.Flow.LeftToRight)
        self.listw.setWrapping(True)
        self.listw.setResizeMode(QListView.ResizeMode.Adjust)
        self.listw.setGridSize(QSize(112, 34))
        self.listw.setUniformItemSizes(True)
        self.listw.setMovement(QListView.Movement.Static)
        self.listw.itemActivated.connect(self._accept_item)
        self.listw.itemClicked.connect(self._accept_item)
        layout.addWidget(self.listw, 1)

        for city in cities:
            item = QListWidgetItem(city.name)
            item.setData(Qt.ItemDataRole.UserRole, city.pinyin)
            item.setData(Qt.ItemDataRole.UserRole + 1, city.city_id)
            item.setToolTip(f"{city.name} ({city.pinyin})")
            if current is not None and city.pinyin == current.pinyin:
                item.setSelected(True)
            self.listw.addItem(item)

        hint = QLabel("提示：也可直接在主界面搜索框输入片名，搜索会在当前城市片单内过滤。")
        hint.setObjectName("Hint")
        layout.addWidget(hint)

        self.search.setFocus()

        if current is not None:
            for i in range(self.listw.count()):
                it = self.listw.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == current.pinyin:
                    self.listw.scrollToItem(it, QListWidget.ScrollHint.PositionAtCenter)
                    break

    def _apply_filter(self, text: str):
        q = text.strip().lower()
        for i in range(self.listw.count()):
            item = self.listw.item(i)
            name = item.text().lower()
            pinyin = (item.data(Qt.ItemDataRole.UserRole) or "").lower()
            item.setHidden(bool(q) and q not in name and q not in pinyin)

    def _accept_item(self, item: QListWidgetItem):
        pinyin = item.data(Qt.ItemDataRole.UserRole)
        city_id = item.data(Qt.ItemDataRole.UserRole + 1)
        for city in self._cities:
            if city.pinyin == pinyin and (not city_id or city.city_id == city_id):
                self.selected_city = city
                break
        if self.selected_city is not None:
            self.accept()

    def keyPressEvent(self, event):
        # 上下键在列表里移动、回车确认
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self.listw.currentItem()
            if item is not None:
                self._accept_item(item)
                return
        super().keyPressEvent(event)
