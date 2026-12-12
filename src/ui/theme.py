"""界面配色与 QSS 样式表。"""

# 主色调：豆瓣绿 + 评分橙
GREEN = "#00b51d"
GREEN_DARK = "#009917"
ORANGE = "#ff9500"
INK = "#1f2329"
INK_2 = "#4e5969"
INK_3 = "#86909c"
BG = "#f4f5f7"
CARD = "#ffffff"
BORDER = "#e5e6eb"

QSS = f"""
* {{
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", sans-serif;
}}

QWidget#Root {{
    background: {BG};
}}

/* ---------- 顶部栏 ---------- */
QFrame#TopBar {{
    background: {CARD};
    border-bottom: 1px solid {BORDER};
}}
QLabel#Brand {{
    color: {INK};
    font-size: 19px;
    font-weight: 600;
}}
QLabel#BrandMark {{
    color: {GREEN};
    font-size: 19px;
    font-weight: 700;
}}
QPushButton#CityButton {{
    background: {CARD};
    color: {INK};
    border: 1px solid {BORDER};
    border-radius: 16px;
    padding: 6px 14px;
    font-size: 13px;
}}
QPushButton#CityButton:hover {{
    border-color: {GREEN};
    color: {GREEN_DARK};
}}
QPushButton#CityButton:pressed {{
    background: #f0fbf1;
}}
QLineEdit#SearchBox {{
    background: {BG};
    border: 1px solid {BORDER};
    border-radius: 16px;
    padding: 7px 14px;
    font-size: 13px;
    color: {INK};
    selection-background-color: {GREEN};
}}
QLineEdit#SearchBox:focus {{
    border-color: {GREEN};
    background: {CARD};
}}
QPushButton#RefreshButton {{
    background: {GREEN};
    color: white;
    border: none;
    border-radius: 16px;
    padding: 7px 18px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#RefreshButton:hover {{
    background: {GREEN_DARK};
}}
QPushButton#RefreshButton:disabled {{
    background: #c9cdd4;
}}

/* ---------- 卡片 ---------- */
QFrame#MovieCard {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QFrame#MovieCard:hover {{
    border-color: {GREEN};
}}
QLabel#CardTitle {{
    color: {INK};
    font-size: 13px;
    font-weight: 600;
}}
QLabel#CardScore {{
    color: {ORANGE};
    font-size: 14px;
    font-weight: 700;
}}
QLabel#CardMeta {{
    color: {INK_3};
    font-size: 11px;
}}
QLabel#PosterPlaceholder {{
    background: #eef0f3;
    color: {INK_3};
    font-size: 12px;
    border-radius: 6px;
}}

/* ---------- 状态栏 ---------- */
QLabel#Status {{
    color: {INK_3};
    font-size: 12px;
}}
QLabel#Hint {{
    color: {INK_3};
    font-size: 13px;
}}
QLabel#EmptyTitle {{
    color: {INK_2};
    font-size: 15px;
    font-weight: 600;
}}

/* ---------- 滚动区 ---------- */
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #c9cdd4;
    border-radius: 5px;
    min-height: 40px;
}}
QScrollBar::handle:vertical:hover {{
    background: #a9aeb8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}

/* ---------- 详情窗口 ---------- */
QWidget#DetailRoot {{
    background: {CARD};
}}
QLabel#DetailTitle {{
    color: {INK};
    font-size: 22px;
    font-weight: 700;
}}
QLabel#DetailYear {{
    color: {INK_3};
    font-size: 15px;
}}
QLabel#DetailRating {{
    color: {ORANGE};
    font-size: 34px;
    font-weight: 700;
}}
QLabel#SectionTitle {{
    color: {INK};
    font-size: 14px;
    font-weight: 700;
}}
QLabel#KeyLabel {{
    color: {INK_3};
    font-size: 13px;
}}
QLabel#ValLabel {{
    color: {INK_2};
    font-size: 13px;
}}
QLabel#SummaryText {{
    color: {INK_2};
    font-size: 13px;
}}
QTextBrowser {{
    border: none;
    background: transparent;
    color: {INK_2};
    font-size: 13px;
}}
QPushButton#LinkButton {{
    background: transparent;
    border: none;
    color: {GREEN_DARK};
    font-size: 13px;
    text-align: left;
}}
QPushButton#LinkButton:hover {{
    text-decoration: underline;
}}

/* ---------- 城市对话框 ---------- */
QDialog {{
    background: {CARD};
}}
QListWidget#CityList {{
    border: 1px solid {BORDER};
    border-radius: 8px;
    font-size: 13px;
    color: {INK_2};
    outline: none;
}}
QListWidget#CityList::item {{
    padding: 7px 10px;
    border-radius: 6px;
}}
QListWidget#CityList::item:hover {{
    background: #f0fbf1;
}}
QListWidget#CityList::item:selected {{
    background: {GREEN};
    color: white;
}}
"""
