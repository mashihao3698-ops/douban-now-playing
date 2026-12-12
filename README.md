# 豆瓣热映

Windows 桌面工具，打开就能看「正在热映」的电影，可以切换城市、搜本城电影、点进去看详情。

数据来自 `movie.douban.com` 的公开页面，用 `requests` 抓取、`lxml` 解析，不依赖浏览器自动化，不需要登录，也不需要 API Key。

## 技术栈

| 方面 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.10+（开发用 3.13.7） | 跨平台，Windows 上打包成单文件 exe |
| 界面 | PySide6（Qt for Python） | 原生控件 + QSS 样式，流式布局铺海报网格 |
| 网络 | requests | Session 复用连接，`urllib3` 连接池支持并发取海报 |
| 解析 | lxml + cssselect | 片单字段在 `<li class="list-item">` 的 `data-*` 属性里 |
| 存储 | SQLite（标准库 `sqlite3`） | 单文件，免装数据库服务，自带 FTS5 全文索引 |
| 打包 | PyInstaller | 单文件、无控制台窗口、带图标 |

豆瓣的详情页有一道工作量证明校验，用标准库 `hashlib` 求解并在 HTTP 层统一处理，上层代码拿到的始终是正常响应，具体实现见 `src/douban/net.py`。

## 本地运行

```bash
pip install -r requirements.txt
python run.py
```

首次启动对热映页请求两次（城市表、片单各一次），合计约 1 秒，之后读本地数据库。片单缓存 10 分钟、详情 6 小时、城市表 7 天，过期才重新联网。

数据库位置：源码运行时是项目下的 `cache/douban.db`，打包后是 `%LOCALAPPDATA%\DoubanNowPlaying\douban.db`。删掉它不影响使用，下次启动会重新抓。

## 打包

```bash
pip install pyinstaller
python build/build_exe.py
```

产物为 `dist/DoubanNowPlaying.exe`，单文件、无控制台、带图标，约 58 MB，构建一两分钟。

PyInstaller 打 PySide6 项目有几个参数不能省，脚本里已经写好：

- `--paths src`：不指定会解析不到 `douban.service` 等模块，直接 ImportError。
- `--collect-data certifi`：漏了 exe 里没有 `cacert.pem`，所有 HTTPS 请求报 SSLError。
- `--hidden-import cssselect`：`lxml.cssselect` 在运行时才加载，静态分析扫不到。
- `--hidden-import lxml.etree`、`lxml._elementpath`：lxml 是 C 扩展，漏了报 `cannot import name 'etree'`。
- `--add-data src/assets`：内置城市表要打进 exe，否则新机器首次启动断网时没有城市可切。

`.spec` 不进版本库，里面写死了本机绝对路径，换台机器就失效，打包参数统一由 `build/build_exe.py` 维护。

exe 没有数字签名，首次运行 SmartScreen 会拦一下，点「更多信息 → 仍要运行」即可。

## 目录结构

```
douban/
├── run.py                      入口（python run.py）
├── requirements.txt
├── src/
│   ├── app.py                  QApplication、服务与主窗口的装配
│   ├── assets/cities.json      343 个城市的内置表，打进 exe 供断网时使用
│   ├── douban/                 数据层，不依赖界面，可单独调用
│   │   ├── net.py              HTTP 会话、校验求解、图片下载
│   │   ├── listing.py          城市表与热映片单
│   │   ├── detail.py           详情页、完整简介、短评
│   │   ├── store.py            SQLite 存储
│   │   └── service.py          聚合层：缓存编排、搜索、海报落盘
│   └── ui/                     主窗口、详情窗口、城市对话框、卡片与样式
└── build/build_exe.py          打包脚本
```

数据层可以脱离界面单独使用：

```python
from douban import AppService

svc = AppService("./cache")
city = [c for c in svc.cities() if c.pinyin == "beijing"][0]
for m in svc.movies(city)[:5]:
    print(m.title, m.score, m.vote_count)
```

## 已知限制

- 未登录状态下短评最多约 100 条，界面只展示首屏 20 条并标注总数。
- 解析依赖豆瓣的页面结构，改版之后要更新 `src/douban/listing.py`、`src/douban/detail.py` 里的选择器。
- 断网时只能看到加载过的城市和详情；全新环境加断网，只有城市列表。
