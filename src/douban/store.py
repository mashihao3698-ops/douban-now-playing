"""本地存储：SQLite 单文件数据库，存缓存、全文索引和浏览历史。

用 sqlite3 是因为交付物就一个 exe，不想让使用者去装数据库服务。数据量也小，
343 个城市的片单不到 3MB，查询亚毫秒。图片不进库，按内容 MD5 存
cache/posters/ 下的文件。

存储分三层：
  内存     AppService._movie_cache，切城市不重解析
  数据库   cache/douban.db，本文件负责
  文件     cache/posters/<md5>.img

时间戳统一存 Unix 秒。从旧的 JSON 缓存迁移时用文件 mtime 回填 fetched_at，
所以换存储不会让数据凭空"变新鲜"。

SQLite 连接不能跨线程共享，界面那边用 QThreadPool 跑抓取，所以每线程一个
连接（threading.local），配 WAL 和 busy_timeout 让读写能并存。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 城市表（对应 City）
CREATE TABLE IF NOT EXISTS city (
    city_id TEXT PRIMARY KEY,
    pinyin  TEXT UNIQUE NOT NULL,
    name    TEXT NOT NULL
);

-- 城市片单（对应 Movie：一个城市一套，整城替换式写入）
CREATE TABLE IF NOT EXISTS city_listing (
    city_pinyin TEXT    NOT NULL,
    subject_id  TEXT    NOT NULL,
    title       TEXT,
    score       TEXT,
    vote_count  INTEGER DEFAULT 0,
    release     TEXT,
    duration    TEXT,
    region      TEXT,
    director    TEXT,
    actors      TEXT,
    category    TEXT,
    poster      TEXT,
    buyable     INTEGER DEFAULT 0,
    PRIMARY KEY (city_pinyin, subject_id)
);
CREATE INDEX IF NOT EXISTS idx_city_listing_sid ON city_listing(subject_id);

-- 电影（跨城市去重；summary/director 等"列表里没有、详情里才有"的字段
-- 在抓到详情后回填，供离线全文搜索命中简介与导演名）
CREATE TABLE IF NOT EXISTS movie (
    subject_id TEXT PRIMARY KEY,
    title      TEXT,
    year       TEXT,
    director   TEXT,
    actors     TEXT,
    region     TEXT,
    poster     TEXT,
    summary    TEXT DEFAULT '',
    updated_at INTEGER NOT NULL
);

-- 详情（payload 存 asdict(MovieDetail) 整块 JSON，22 个字段全部保留；
-- 冗余列只用于列表展示和搜索，避免为 celebrities/recommendations 再开表）
CREATE TABLE IF NOT EXISTS detail (
    subject_id   TEXT PRIMARY KEY,
    payload      TEXT NOT NULL,
    title        TEXT,
    year         TEXT,
    rating       TEXT,
    rating_count TEXT,
    summary      TEXT,
    fetched_at   INTEGER NOT NULL
);

-- 短评（kind: hot=首屏热门5条 / all=完整第一页20条）
CREATE TABLE IF NOT EXISTS comment (
    subject_id TEXT NOT NULL,
    kind       TEXT NOT NULL,
    user       TEXT NOT NULL DEFAULT '',
    user_url   TEXT DEFAULT '',
    star       INTEGER DEFAULT 0,
    date       TEXT NOT NULL DEFAULT '',
    useful     INTEGER DEFAULT 0,
    text       TEXT DEFAULT '',
    PRIMARY KEY (subject_id, kind, user, date)
);
CREATE INDEX IF NOT EXISTS idx_comment_sid ON comment(subject_id);

-- 浏览历史（点开详情时记一条）
CREATE TABLE IF NOT EXISTS history (
    subject_id TEXT PRIMARY KEY,
    viewed_at  INTEGER NOT NULL
);

-- 离线全文搜索。
-- 必须用 trigram 分词：默认 unicode61 把整串汉字当一个词，
-- 「悲惨世界」能搜到而「悲惨世」搜不到。trigram 对 >=3 字有效，
-- <=2 字（如「悲惨」）仍要退回 LIKE，见 Store.search()。
CREATE VIRTUAL TABLE IF NOT EXISTS movie_fts USING fts5(
    subject_id UNINDEXED,
    title, director, actors, region, summary,
    tokenize='trigram'
);
"""

# city_listing 还原成 Movie 时要取的列（顺序即 dict 顺序）
_LISTING_COLS = (
    "subject_id", "title", "score", "vote_count", "release", "duration",
    "region", "director", "actors", "category", "poster", "buyable",
)

# 搜索命中返回的列
_SEARCH_COLS = (
    "m.subject_id, m.title, m.year, m.poster, m.director, m.actors, m.region, m.summary,"
    # movie 表本身不存评分（那是"某城市档期里的评分"，会变），搜索时从片单表取最新一条，
    # 否则搜索结果卡片上没有评分，看起来像功能坏了。
    # 片单表没有自己的时间列（时间戳在 meta 表），用 rowid 取最后写入的那条。
    " (SELECT l.score      FROM city_listing l WHERE l.subject_id = m.subject_id"
    "  ORDER BY l.rowid DESC LIMIT 1) AS score,"
    " (SELECT l.vote_count FROM city_listing l WHERE l.subject_id = m.subject_id"
    "  ORDER BY l.rowid DESC LIMIT 1) AS vote_count,"
    " (SELECT l.release    FROM city_listing l WHERE l.subject_id = m.subject_id"
    "  ORDER BY l.rowid DESC LIMIT 1) AS release"
)


class Store:
    """SQLite 存储层。线程安全（每线程独立连接 + WAL）。"""

    def __init__(self, path: str, logger=None):
        self.path = path
        self._log = logger or (lambda m: None)
        self._local = threading.local()
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.init()
        self.auto_import_legacy()

    # ---- 连接
    @property
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            # isolation_level=None -> 自动提交模式，事务由 _tx() 显式控制
            conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL").fetchone()
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA foreign_keys=ON")
            except sqlite3.DatabaseError:
                # 坏库：必须立刻关掉再抛，否则 Windows 上文件被占用、改名失败，
                # 自愈流程会拿着同一个坏文件反复重试。
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
                raise
            self._local.conn = conn
        return conn

    @contextmanager
    def _tx(self):
        """一个显式事务（写锁）。片单整城替换、详情 upsert 都必须原子。"""
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        else:
            conn.execute("COMMIT")

    # ---- 初始化
    def init(self) -> None:
        """建表 + 损坏自愈（坏库改名留档，重建空库，绝不阻止程序启动）。"""
        try:
            self._ensure_schema()
        except sqlite3.DatabaseError as exc:
            self._log(f"[store] 数据库损坏（{exc}），改名重建")
            self._quarantine()
            self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = self._conn
        conn.executescript(_SCHEMA)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (SCHEMA_VERSION,),
        )

    def _quarantine(self) -> None:
        """把坏库改名留档，让程序还能启动。

        改名失败（Windows 下句柄未释放、或只读目录）时退化为清空文件，
        宁可丢缓存也不能让程序起不来。
        """
        self._local.conn = None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for suffix in ("", "-wal", "-shm"):
            src = self.path + suffix
            if not os.path.exists(src):
                continue
            try:
                os.replace(src, f"{self.path}.broken-{stamp}{suffix}")
            except OSError:
                try:
                    with open(src, "wb"):
                        pass
                except OSError:
                    pass

    def integrity_ok(self) -> bool:
        try:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row) and row[0] == "ok"
        except sqlite3.Error:
            return False

    def auto_import_legacy(self) -> None:
        """无感升级：库是空的、而同目录存在旧版 JSON 缓存时，自动导入一次。

        迁移逻辑放在 Store 里，没有放到 ListingService，这样任何入口（命令行脚本、
        单元测试、GUI）构造出 Store 就能拿到历史数据，不会出现"有人迁移了、
        有人没有"的分裂状态。导入幂等（全部 REPLACE），重复调用无害。
        """
        try:
            if self.get_cities():
                return
            legacy_dir = os.path.dirname(os.path.abspath(self.path))
            if not os.path.exists(os.path.join(legacy_dir, "cities.json")):
                return
            res = self.import_legacy_cache(legacy_dir)
            self._log(f"[store] 已从旧版 JSON 缓存导入：{res}")
        except Exception as exc:
            self._log(f"[store] 旧缓存导入失败（忽略，继续联网抓）：{exc}")

    def close(self) -> None:
        """关连接前先 checkpoint。

        WAL 模式下未 checkpoint 的数据都在 douban.db-wal 里，主库文件可能只有
        4KB。用户要是只拷走 douban.db 就会丢数据，所以退出时把 WAL 合并回主库。
        """
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error:
            pass
        try:
            conn.close()
        except sqlite3.Error:
            pass
        self._local.conn = None

    # ---- meta
    def _get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value))
        )

    # ---- 城市
    def save_cities(self, cities: Iterable[Any], fetched_at: Optional[float] = None) -> int:
        """整表替换城市列表（343 条）。失败不抛，返回写入条数。"""
        rows = [(c.city_id, c.pinyin, c.name) for c in cities]
        if not rows:
            return 0
        ts = int(fetched_at if fetched_at is not None else time.time())
        with self._tx() as conn:
            conn.execute("DELETE FROM city")
            conn.executemany(
                "INSERT OR REPLACE INTO city(city_id, pinyin, name) VALUES(?,?,?)", rows
            )
            self._set_meta(conn, "cities_fetched_at", ts)
        return len(rows)

    def get_cities(self, ttl: Optional[int] = None) -> List[Dict[str, str]]:
        """读城市列表。ttl 给定时顺带返回新鲜度判断结果（见 get_cities_with_meta）。"""
        return [dict(r) for r in self._conn.execute("SELECT city_id, pinyin, name FROM city ORDER BY rowid")]

    def cities_fetched_at(self) -> float:
        try:
            return float(self._get_meta("cities_fetched_at", "0") or 0)
        except ValueError:
            return 0.0

    def cities_stale(self, ttl: int) -> bool:
        """True = 没有城市或已过期。"""
        ts = self.cities_fetched_at()
        if ts <= 0:
            return True
        return time.time() - ts > ttl

    # ---- 城市片单
    def save_listing(
        self, city_pinyin: str, movies: Iterable[Any], fetched_at: Optional[float] = None
    ) -> int:
        """整城替换写入（DELETE + INSERT 同事务，UI 不会读到半城数据）。"""
        city_pinyin = city_pinyin or "beijing"
        rows = [
            (
                city_pinyin, m.subject_id, m.title, m.score, int(m.vote_count or 0),
                m.release, m.duration, m.region, m.director, m.actors, m.category,
                m.poster, 1 if m.buyable else 0,
            )
            for m in movies
        ]
        if not rows:
            return 0
        ts = int(fetched_at if fetched_at is not None else time.time())
        with self._tx() as conn:
            conn.execute("DELETE FROM city_listing WHERE city_pinyin=?", (city_pinyin,))
            conn.executemany(
                "INSERT OR REPLACE INTO city_listing"
                "(city_pinyin, subject_id, title, score, vote_count, release, duration,"
                " region, director, actors, category, poster, buyable)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            self._set_meta(conn, f"listing_fetched_at:{city_pinyin}", ts)
            # 跨城市去重表：列表级字段以最后一次抓到为准
            conn.executemany(
                "INSERT INTO movie(subject_id, title, director, actors, region, poster, updated_at)"
                " VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(subject_id) DO UPDATE SET"
                "   title=excluded.title,"
                "   director=COALESCE(NULLIF(excluded.director,''), movie.director),"
                "   actors=COALESCE(NULLIF(excluded.actors,''), movie.actors),"
                "   region=COALESCE(NULLIF(excluded.region,''), movie.region),"
                "   poster=COALESCE(NULLIF(excluded.poster,''), movie.poster),"
                "   updated_at=excluded.updated_at",
                [
                    (m.subject_id, m.title, m.director, m.actors, m.region, m.poster, ts)
                    for m in movies
                ],
            )
            self._index_many(conn, [m.subject_id for m in movies])
        return len(rows)

    def get_listing(
        self, city_pinyin: str, ttl: Optional[int] = None
    ) -> Optional[List[Dict[str, Any]]]:
        """读某城市的片单。

        ttl=None 或 ttl 很大 -> 忽略新鲜度（离线读取时用）；
        指定 ttl 且已过期 -> 返回 None（调用方去联网）。
        """
        city_pinyin = city_pinyin or "beijing"
        if ttl is not None:
            ts = self.listing_fetched_at(city_pinyin)
            if ts <= 0 or time.time() - ts > ttl:
                return None
        rows = self._conn.execute(
            f"SELECT {', '.join(_LISTING_COLS)} FROM city_listing"
            " WHERE city_pinyin=? ORDER BY rowid",
            (city_pinyin,),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["buyable"] = bool(d.get("buyable"))
            out.append(d)
        return out or None

    def listing_fetched_at(self, city_pinyin: str) -> float:
        try:
            return float(self._get_meta(f"listing_fetched_at:{city_pinyin or 'beijing'}", "0") or 0)
        except ValueError:
            return 0.0

    def listing_cities(self) -> List[str]:
        """库里有片单的城市拼音（调试/统计用）。"""
        return [
            r[0]
            for r in self._conn.execute(
                "SELECT DISTINCT city_pinyin FROM city_listing ORDER BY city_pinyin"
            )
        ]

    # ---- 详情
    def save_detail(self, detail: Any, fetched_at: Optional[float] = None) -> None:
        """详情 upsert：detail + comment + movie 回填 + FTS 索引，全在一个事务里。"""
        from dataclasses import asdict

        sid = detail.subject_id
        ts = int(fetched_at if fetched_at is not None else time.time())
        payload = json.dumps(asdict(detail), ensure_ascii=False)

        # 影片名里可能带 " (2026)" 之类，抽出纯片名和年份给 FTS 用
        title = detail.title or ""
        year = (detail.year or "").strip("()（） ")
        director = detail.info.get("导演") or ""
        actors = detail.info.get("主演") or ""
        region = detail.info.get("制片国家/地区") or ""
        summary = detail.summary or ""

        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO detail"
                "(subject_id, payload, title, year, rating, rating_count, summary, fetched_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (sid, payload, title, year, detail.rating, detail.rating_count, summary, ts),
            )
            # 短评整片替换（热门 + 完整第一页）
            conn.execute("DELETE FROM comment WHERE subject_id=?", (sid,))
            rows = []
            for kind, items in (("hot", detail.hot_comments), ("all", detail.all_comments)):
                for c in items:
                    rows.append(
                        (sid, kind, c.user or "", c.user_url or "", int(c.star or 0),
                         c.date or "", int(c.useful or 0), c.text or "")
                    )
            if rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO comment"
                    "(subject_id, kind, user, user_url, star, date, useful, text)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    rows,
                )
            # movie 表回填详情级字段（列表里没有简介），供离线全文搜索
            conn.execute(
                "INSERT INTO movie(subject_id, title, year, director, actors, region, poster,"
                " summary, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(subject_id) DO UPDATE SET"
                "   title=COALESCE(NULLIF(excluded.title,''), movie.title),"
                "   year=COALESCE(NULLIF(excluded.year,''), movie.year),"
                "   director=COALESCE(NULLIF(excluded.director,''), movie.director),"
                "   actors=COALESCE(NULLIF(excluded.actors,''), movie.actors),"
                "   region=COALESCE(NULLIF(excluded.region,''), movie.region),"
                "   poster=COALESCE(NULLIF(excluded.poster,''), movie.poster),"
                "   summary=COALESCE(NULLIF(excluded.summary,''), movie.summary),"
                "   updated_at=excluded.updated_at",
                (sid, title, year, director, actors, region, detail.poster, summary, ts),
            )
            self._index_movie(conn, sid)

    def get_detail(self, subject_id: str, ttl: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """读详情 payload。

        ttl=None 或很大 -> 忽略新鲜度（离线读取时用）；
        指定 ttl 且已过期 -> None。
        """
        if ttl is not None:
            ts = self.detail_fetched_at(subject_id)
            if ts <= 0 or time.time() - ts > ttl:
                return None
        row = self._conn.execute(
            "SELECT payload FROM detail WHERE subject_id=?", (subject_id,)
        ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except (ValueError, TypeError):
            return None

    def detail_fetched_at(self, subject_id: str) -> float:
        row = self._conn.execute(
            "SELECT fetched_at FROM detail WHERE subject_id=?", (subject_id,)
        ).fetchone()
        return float(row[0]) if row else 0.0

    def get_comments(self, subject_id: str, kind: str = "all") -> List[Dict[str, Any]]:
        """短评（按有用数倒序）。"""
        rows = self._conn.execute(
            "SELECT user, user_url, star, date, useful, text FROM comment"
            " WHERE subject_id=? AND kind=? ORDER BY useful DESC, rowid",
            (subject_id, kind),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- 浏览历史
    def touch_history(self, subject_id: str, when: Optional[float] = None) -> None:
        ts = int(when if when is not None else time.time())
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO history(subject_id, viewed_at) VALUES(?,?)"
                " ON CONFLICT(subject_id) DO UPDATE SET viewed_at=excluded.viewed_at",
                (subject_id, ts),
            )

    def history(self, limit: int = 12) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT h.subject_id, h.viewed_at, COALESCE(d.title, m.title, h.subject_id) AS title,"
            "       COALESCE(m.poster, '') AS poster"
            " FROM history h"
            " LEFT JOIN detail d ON d.subject_id = h.subject_id"
            " LEFT JOIN movie  m ON m.subject_id = h.subject_id"
            " ORDER BY h.viewed_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- 全文搜索
    def _index_movie(self, conn: sqlite3.Connection, subject_id: str) -> None:
        """把 movie 表里这一行重建进 FTS（普通 fts5 表，手动增删最稳）。"""
        row = conn.execute(
            "SELECT subject_id, title, director, actors, region, summary FROM movie"
            " WHERE subject_id=?",
            (subject_id,),
        ).fetchone()
        conn.execute("DELETE FROM movie_fts WHERE subject_id=?", (subject_id,))
        if row:
            conn.execute(
                "INSERT INTO movie_fts(subject_id, title, director, actors, region, summary)"
                " VALUES(?,?,?,?,?,?)",
                tuple(row),
            )

    def _index_many(self, conn: sqlite3.Connection, subject_ids: Sequence[str]) -> None:
        """批量重建 FTS（片单一次 80~100 部，逐条 delete+insert 太碎）。

        movie 表里已有 summary（来自详情的）会一起进索引，不会因为重新抓列表而丢。
        """
        ids = [s for s in dict.fromkeys(subject_ids) if s]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM movie_fts WHERE subject_id IN ({marks})", ids)
        conn.execute(
            "INSERT INTO movie_fts(subject_id, title, director, actors, region, summary)"
            " SELECT subject_id, COALESCE(title,''), COALESCE(director,''),"
            "        COALESCE(actors,''), COALESCE(region,''), COALESCE(summary,'')"
            f" FROM movie WHERE subject_id IN ({marks})",
            ids,
        )

    def rebuild_index(self) -> int:
        """全量重建 FTS（迁移后调用一次）。"""
        with self._tx() as conn:
            conn.execute("DELETE FROM movie_fts")
            rows = conn.execute(
                "SELECT subject_id, title, director, actors, region, summary FROM movie"
            ).fetchall()
            conn.executemany(
                "INSERT INTO movie_fts(subject_id, title, director, actors, region, summary)"
                " VALUES(?,?,?,?,?,?)",
                [tuple(r) for r in rows],
            )
        return len(rows)

    def search(self, query: str, limit: int = 40) -> List[Dict[str, Any]]:
        """跨城市搜索本地库（离线可用）。

        >=3 个字符走 FTS5 trigram（能命中简介、导演、主演）；
        <=2 个字符 trigram 无效（「悲惨」搜不到「悲惨世界」），退回 LIKE；
        FTS 无结果时同样退回 LIKE。
        """
        q = (query or "").strip()
        if not q:
            return []
        if len(q) >= 3:
            rows = self._search_fts(q, limit)
            if rows:
                return rows
        return self._search_like(q, limit)

    def _search_fts(self, q: str, limit: int) -> List[Dict[str, Any]]:
        phrase = '"' + q.replace('"', '""') + '"'   # 包成短语，避免特殊字符报错
        try:
            rows = self._conn.execute(
                f"SELECT {_SEARCH_COLS} FROM movie_fts f"
                " JOIN movie m ON m.subject_id = f.subject_id"
                " WHERE movie_fts MATCH ?"
                " ORDER BY rank LIMIT ?",
                (phrase, int(limit)),
            ).fetchall()
        except sqlite3.Error:
            return []
        return [dict(r) for r in rows]

    def _search_like(self, q: str, limit: int) -> List[Dict[str, Any]]:
        like = f"%{q}%"
        rows = self._conn.execute(
            f"SELECT {_SEARCH_COLS} FROM movie m"
            " WHERE m.title LIKE ? OR m.director LIKE ? OR m.actors LIKE ?"
            "    OR m.region LIKE ? OR m.summary LIKE ?"
            " ORDER BY (m.title LIKE ?) DESC, length(m.title) LIMIT ?",
            (like, like, like, like, like, like, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- 统计/维护
    def stats(self) -> Dict[str, Any]:
        conn = self._conn
        out: Dict[str, Any] = {"path": self.path}
        for table in ("city", "city_listing", "movie", "detail", "comment", "history"):
            out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        out["movie_fts"] = conn.execute("SELECT COUNT(*) FROM movie_fts").fetchone()[0]
        # WAL 模式下真实占盘 = 主库 + wal + shm，只报主库会严重低估
        out["size_bytes"] = sum(
            os.path.getsize(self.path + sfx)
            for sfx in ("", "-wal", "-shm")
            if os.path.exists(self.path + sfx)
        )
        return out

    def vacuum(self) -> None:
        try:
            self._conn.execute("VACUUM").fetchone()
        except sqlite3.Error as exc:
            self._log(f"[store] vacuum 失败：{exc}")

    # ---- 旧缓存迁移
    def import_legacy_cache(self, cache_dir: str) -> Dict[str, int]:
        """把旧版 cache/*.json 一次性导入数据库。

        用文件的 mtime 作为 fetched_at，迁移前后 TTL 判断保持一致。
        否则刚迁移完所有数据都会被当成"刚刚抓的"，10 分钟内刷新也不生效。
        """
        out = {"city": 0, "listing": 0, "listing_cities": 0, "detail": 0, "comment": 0, "skipped": 0}
        if not os.path.isdir(cache_dir):
            return out

        # -- 城市表 --
        cities_path = os.path.join(cache_dir, "cities.json")
        if os.path.exists(cities_path):
            raw = _read_json(cities_path)
            if isinstance(raw, list) and raw:
                ts = os.path.getmtime(cities_path)
                out["city"] = self.save_cities(
                    [_NS(**c) for c in raw if c.get("city_id") and c.get("pinyin")], fetched_at=ts
                )

        # -- 城市片单 --
        for name in sorted(os.listdir(cache_dir)):
            if not (name.startswith("listing_") and name.endswith(".json")):
                continue
            path = os.path.join(cache_dir, name)
            pinyin = name[len("listing_"):-len(".json")]
            raw = _read_json(path)
            if not isinstance(raw, list) or not raw:
                out["skipped"] += 1
                continue
            ts = os.path.getmtime(path)
            n = self.save_listing(pinyin, [_NS(**m) for m in raw], fetched_at=ts)
            out["listing"] += n
            out["listing_cities"] += 1

        # -- 详情（<subject_id>.json）--
        known = set()
        for name in sorted(os.listdir(cache_dir)):
            if not (name.endswith(".json") and name[:-5].isdigit()):
                continue
            path = os.path.join(cache_dir, name)
            raw = _read_json(path)
            if not isinstance(raw, dict) or not raw.get("subject_id"):
                out["skipped"] += 1
                continue
            ts = os.path.getmtime(path)
            try:
                n = self._save_detail_dict(raw, fetched_at=ts)
            except Exception as exc:          # 单条坏文件不影响整体迁移
                self._log(f"[store] 迁移详情失败 {name}: {exc}")
                out["skipped"] += 1
                continue
            out["detail"] += 1
            out["comment"] += n
            known.add(raw["subject_id"])
        return out

    def _save_detail_dict(self, raw: Dict[str, Any], fetched_at: float) -> int:
        """迁移专用：直接写 detail/comment/movie（不依赖 listing/detail 模块，避免循环导入）。"""
        sid = raw["subject_id"]
        ts = int(fetched_at)
        info = raw.get("info") or {}
        title = raw.get("title") or ""
        year = (raw.get("year") or "").strip("()（） ")
        summary = raw.get("summary") or ""

        rows: List[Tuple] = []
        for field_name, kind in (("hot_comments", "hot"), ("all_comments", "all")):
            for c in raw.get(field_name) or []:
                rows.append(
                    (sid, kind, c.get("user") or "", c.get("user_url") or "",
                     int(c.get("star") or 0), c.get("date") or "",
                     int(c.get("useful") or 0), c.get("text") or "")
                )

        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO detail"
                "(subject_id, payload, title, year, rating, rating_count, summary, fetched_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (sid, json.dumps(raw, ensure_ascii=False), title, year,
                 raw.get("rating") or "", raw.get("rating_count") or "", summary, ts),
            )
            if rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO comment"
                    "(subject_id, kind, user, user_url, star, date, useful, text)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    rows,
                )
            conn.execute(
                "INSERT INTO movie(subject_id, title, year, director, actors, region, poster,"
                " summary, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(subject_id) DO UPDATE SET"
                "   title=COALESCE(NULLIF(excluded.title,''), movie.title),"
                "   year=COALESCE(NULLIF(excluded.year,''), movie.year),"
                "   director=COALESCE(NULLIF(excluded.director,''), movie.director),"
                "   actors=COALESCE(NULLIF(excluded.actors,''), movie.actors),"
                "   region=COALESCE(NULLIF(excluded.region,''), movie.region),"
                "   poster=COALESCE(NULLIF(excluded.poster,''), movie.poster),"
                "   summary=COALESCE(NULLIF(excluded.summary,''), movie.summary),"
                "   updated_at=excluded.updated_at",
                (sid, title, year, info.get("导演") or "", info.get("主演") or "",
                 info.get("制片国家/地区") or "", raw.get("poster") or "", summary, ts),
            )
            self._index_movie(conn, sid)
        return len(rows)


class _NS:
    """把 dict 包成属性对象，让 save_* 能同时接受 dataclass 和 dict。"""

    __slots__ = ("_d",)

    def __init__(self, **kw):
        object.__setattr__(self, "_d", kw)

    def __getattr__(self, name):
        return self._d.get(name, "")

    def __setattr__(self, name, value):
        self._d[name] = value


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None
