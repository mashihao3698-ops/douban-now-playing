"""应用入口：创建 QApplication、装配服务与主窗口。"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from douban.service import AppService
from ui.main_window import MainWindow
from ui.theme import QSS
from ui.appicon import build_app_pixmap


def app_cache_dir() -> str:
    """存放城市/列表/海报缓存的目录。

    开发时放项目根目录下的 cache/；打包成 exe 后写到 %LOCALAPPDATA%，
    避免 PyInstaller 临时解包目录（会被清理）或 Program Files（无写权限）。
    """
    if getattr(sys, "frozen", False):
        base = os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "DoubanNowPlaying"
        )
    else:
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache")
    os.makedirs(base, exist_ok=True)
    return base


def _build_icon() -> QIcon:
    """应用图标：多尺寸几何绘制（绿底白色五角星），不依赖外部资源、不使用豆瓣 Logo。"""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(build_app_pixmap(size))
    return icon


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("正在热映")
    app.setApplicationDisplayName("正在热映")
    app.setOrganizationName("DoubanNowPlaying")
    app.setStyleSheet(QSS)
    app.setWindowIcon(_build_icon())

    # 海报/详情都是并发拉取，默认线程数太少会让海报排队（80 张图要等好几秒）
    QThreadPool.globalInstance().setMaxThreadCount(16)

    service = AppService(app_cache_dir(), logger=lambda m: None)
    window = MainWindow(service)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
