"""开发环境下的启动入口。

    python run.py

等价于把 src/ 加入 sys.path 后执行 src/app.py，这样源码里可以干净地
`from douban.service import ...` / `from ui.main_window import ...`，
而不需要在每个模块里写相对路径 hack。

打包成 exe 后不经过本文件（PyInstaller 直接以 src/app.py 为入口），
见 build/build_exe.py。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from app import main  # noqa: E402  （必须在 sys.path 调整之后导入）

if __name__ == "__main__":
    sys.exit(main())
