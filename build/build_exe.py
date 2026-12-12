"""把 src/ 打包成单文件 Windows exe。

用法（在项目根目录 douban/ 下执行）：

    pip install pyinstaller
    python build/build_exe.py

产物：dist/DoubanNowPlaying.exe（单文件、无控制台窗口、自带图标）。

要点说明：
* `--paths src`  让 PyInstaller 能解析 `from douban.service import ...`。
* `--hidden-import lxml.etree` / `lxml._elementpath`  lxml 是 C 扩展，静态分析
  扫不到，漏掉时报 "cannot import name 'etree'"。
* `--collect-data certifi`  requests 走 HTTPS 需要 CA 证书包，PyInstaller 默认
  可能漏掉 certifi/cacert.pem，漏了会抛 SSLError。
* `--hidden-import cssselect`  lxml.cssselect 在 import 时才用 cssselect，
  静态分析看不到这层依赖。
* 图标：没有 assets/app.ico 时用脚本现画一个（与运行时窗口图标一致），
  避免打包因缺资源失败。
* `--add-data src/assets`  把 343 城市的内置表打进 exe，断网 + 无缓存时仍能选城市
  （运行时由 `listing.resource_dir()` 定位到 sys._MEIPASS/assets）。
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
APP = os.path.join(SRC, "app.py")
# exe 文件名用英文：Release 下载地址不会出现一长串 %E8%B1%86 编码
NAME = "DoubanNowPlaying"


def ensure_icon() -> str:
    """生成（或复用）一个 app.ico，返回路径。

    图标与运行时窗口图标同源（`ui/appicon.py` 的几何绘制），
    不使用豆瓣官方 Logo，避免第三方工具误用商标。
    """
    assets = os.path.join(ROOT, "assets")
    os.makedirs(assets, exist_ok=True)
    ico = os.path.join(assets, "app.ico")
    if os.path.exists(ico):
        return ico

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, SRC)
    from PySide6.QtWidgets import QApplication

    from ui.appicon import build_app_pixmap

    _app = QApplication.instance() or QApplication([])
    # QPixmap.save 只能存单尺寸；给 256×256，Windows 会自行缩放各档
    build_app_pixmap(256).save(ico, "ICO")
    print(f"[icon] {ico}")
    return ico


def main() -> int:
    ico = ensure_icon()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",                       # 不弹黑框
        "--name", NAME,
        "--icon", ico,
        "--paths", SRC,
        # 打包资源：内置城市表 src/assets/cities.json，断网时靠它列城市
        "--add-data", f"{os.path.join(SRC, 'assets')}{os.pathsep}assets",
        "--hidden-import", "cssselect",
        "--collect-data", "certifi",
        "--hidden-import", "lxml.etree",
        "--hidden-import", "lxml._elementpath",
        "--exclude-module", "tkinter",
        "--exclude-module", "matplotlib",
        "--exclude-module", "numpy",
        APP,
    ]
    print("[build]", " ".join(cmd))
    rc = subprocess.call(cmd, cwd=ROOT)
    out = os.path.join(ROOT, "dist", NAME + ".exe")
    if rc == 0 and os.path.exists(out):
        print(f"\n[ok] {out}  ({os.path.getsize(out)/1048576:.1f} MB)")
    else:
        print("\n[失败] 见上方 PyInstaller 输出")
    return rc


if __name__ == "__main__":
    sys.exit(main())
