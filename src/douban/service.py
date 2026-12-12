"""应用服务层：把抓取、搜索、海报缓存包成 GUI 好用的接口。

GUI 只跟这里打交道，不直接碰 requests / lxml。
所有方法都是阻塞的，调用方（UI / worker 线程）自己负责放到后台线程。
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import urllib.parse
from typing import Dict, List, Optional

from .detail import MovieDetail, DetailService
from .listing import City, Movie, ListingService
from .net import DoubanError, DoubanNet
from .store import Store

SUGGEST_URL = "https://movie.douban.com/j/subject_suggest?q={q}"

POSTER_SIZES = {
    "list": "m_ratio_poster",
    "detail": "l_ratio_poster",
}

# 豆瓣图片 CDN 有几个等价镜像，同一路径在 img1/2/3 上返回同一张图。
# img9 单独启用了 bot 挑战：对图片请求返回 200 + text/html 的混淆脚本，
# requests 拿到的是那段 script，QPixmap 解码失败。所以要先做魔数校验，
# 不像图片就换到 img1/2/3 重取。
IMAGE_HOSTS = ("img1.doubanio.com", "img2.doubanio.com", "img3.doubanio.com")
BAD_IMAGE_HOSTS = {"img9.doubanio.com"}


def _looks_like_image(data: bytes) -> bool:
    """按魔数判断是不是真图片，用来挡掉 CDN 下发的 JS 挑战页。"""
    if not data or len(data) < 64:
        return False
    if data[:3] == b"\xff\xd8\xff":                    # JPEG
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":             # PNG
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):              # GIF
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":   # WebP
        return True
    return False


def _image_candidates(url: str):
    """给出同一张图在不同 CDN host 上的候选地址，好的 host 排前面。"""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc

    def build(h: str) -> str:
        return urllib.parse.urlunsplit((parts.scheme, h, parts.path, parts.query, ""))

    if host in BAD_IMAGE_HOSTS:
        for h in IMAGE_HOSTS:
            yield build(h)
        yield url
    else:
        yield url
        for h in IMAGE_HOSTS:
            if h != host:
                yield build(h)


class AppService:
    def __init__(self, cache_dir: str, logger=None):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self.poster_dir = os.path.join(cache_dir, "posters")
        os.makedirs(self.poster_dir, exist_ok=True)

        self._log = logger or (lambda m: None)
        self.net = DoubanNet(logger=self._log)
        # 唯一的存储实例（cache/douban.db）：城市 / 片单 / 详情 / 短评 / 浏览历史
        self.store = Store(os.path.join(cache_dir, "douban.db"), logger=self._log)
        self.listing = ListingService(self.net, cache_dir, logger=self._log, store=self.store)
        self.detail = DetailService(self.net, cache_dir, logger=self._log, store=self.store)

        self._poster_lock = threading.Lock()
        self._poster_mem: Dict[str, bytes] = {}
        self._movie_cache: Dict[str, List[Movie]] = {}
        self._current_city: Optional[City] = None
        self.last_search_error = ""

    # ---- 城市
    def cities(self) -> List[City]:
        return self.listing.cities()

    # ---- 列表
    def movies(self, city: City, force: bool = False) -> List[Movie]:
        movies = self.listing.listing(city.pinyin, force=force)
        self._current_city = city
        self._movie_cache[city.pinyin] = movies
        return movies

    def cached_movies(self, city: City) -> List[Movie]:
        return self._movie_cache.get(city.pinyin, [])

    @property
    def listing_source(self) -> str:
        """上一次片单的来源：cache / net / stale（离线回退）。"""
        return self.listing.last_source

    def listing_cached_at(self, city: City) -> str:
        """片单缓存的时间戳（给人看）。"""
        mtime = self.listing.cache_mtime(city.pinyin)
        if not mtime:
            return ""
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))

    # ---- 搜索
    @staticmethod
    def search_local(movies: List[Movie], query: str) -> List[Movie]:
        """在当前城市片单里搜（片名 / 导演 / 主演 / 地区）。"""
        q = (query or "").strip().lower()
        if not q:
            return list(movies)
        hits = []
        for m in movies:
            haystack = " ".join(
                [m.title, m.director, m.actors, m.region, m.release]
            ).lower()
            if q in haystack:
                hits.append(m)
        # 片名命中的排前面
        hits.sort(key=lambda m: (q not in m.title.lower(), -m.vote_count))
        return hits

    def search_global(self, query: str, limit: int = 20) -> List[dict]:
        """当前城市搜不到时的降级：豆瓣全站 suggest 接口（免 PoW）。"""
        q = (query or "").strip()
        self.last_search_error = ""
        if not q:
            return []
        try:
            resp = self.net.fetch(
                SUGGEST_URL.format(q=urllib.parse.quote(q)),
                referer="https://movie.douban.com/",
            )
            import json as _json

            data = _json.loads(resp.text)
        except Exception as exc:
            self._log(f"[search] 全站搜索失败：{exc}")
            self.last_search_error = str(exc)
            return []
        out = []
        for item in data[:limit]:
            if item.get("type") != "movie":
                continue
            sid = item.get("id") or ""
            out.append(
                {
                    "subject_id": sid,
                    "title": item.get("title", ""),
                    "year": item.get("year", ""),
                    "poster": item.get("img", ""),
                    "sub_title": item.get("sub_title", ""),
                }
            )
        return out

    # ---- 详情
    def fetch_detail(self, subject_id: str) -> MovieDetail:
        detail = self.detail.fetch_detail(subject_id)
        try:
            self.store.touch_history(subject_id)      # 记一条浏览历史
        except Exception as exc:
            self._log(f"[history] 写入失败：{exc}")
        return detail

    # ---- 本地库（离线）
    def search_db(self, query: str, limit: int = 40) -> List[Movie]:
        """跨城市搜索本地数据库（离线可用）。>=3 字走 FTS5 trigram，<=2 字走 LIKE。"""
        rows = self.store.search(query, limit=limit)
        return [
            Movie(
                subject_id=r["subject_id"],
                title=r.get("title") or "",
                score=r.get("score") or "",
                vote_count=r.get("vote_count") or 0,
                release=r.get("release") or r.get("year") or "",
                poster=r.get("poster") or "",
                director=r.get("director") or "",
                actors=r.get("actors") or "",
                region=r.get("region") or "",
                category="nowplaying",
            )
            for r in rows
        ]

    def db_movie_count(self) -> int:
        """本地库里累计收录的电影数（搜索无结果时提示用）。"""
        try:
            return int(self.store.stats().get("movie", 0))
        except Exception:
            return 0

    def history(self, limit: int = 12) -> List[dict]:
        return self.store.history(limit)

    # ---- 海报
    @staticmethod
    def _variant(url: str, size: str) -> str:
        want = POSTER_SIZES.get(size)
        if not want or not url:
            return url
        # 豆瓣图片 CDN 支持 s_/m_/l_ 三种前缀
        for old in ("s_ratio_poster", "m_ratio_poster", "l_ratio_poster"):
            if old in url:
                return url.replace(old, want)
        return url

    def poster_bytes(self, url: str, size: str = "list") -> Optional[bytes]:
        """带两级缓存（内存 + 磁盘）的海报下载。失败返回 None，不抛异常。

        每次拿到响应都做图片魔数校验：不是图片（img9 的 bot 挑战页）就换 CDN host 重试，
        缓存里只保留能解码的图片。
        """
        if not url:
            return None
        url = self._variant(url, size)
        key = hashlib.md5(url.encode("utf-8")).hexdigest()
        with self._poster_lock:
            hit = self._poster_mem.get(key)
        if hit is not None:
            return hit

        path = os.path.join(self.poster_dir, key + ".img")
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                data = b""
            if _looks_like_image(data):
                with self._poster_lock:
                    self._poster_mem[key] = data
                return data
            # 旧版本把 CDN 的 JS 挑战页当图片存了下来，丢掉重建
            try:
                os.remove(path)
            except OSError:
                pass

        data = None
        for candidate in _image_candidates(url):
            try:
                blob = self.net.get_bytes(candidate, referer="https://movie.douban.com/")
            except Exception:
                continue
            if _looks_like_image(blob):
                data = blob
                break
        if not data:
            return None

        with self._poster_lock:
            self._poster_mem[key] = data
            if len(self._poster_mem) > 400:
                self._poster_mem.pop(next(iter(self._poster_mem)))
        try:
            with open(path, "wb") as f:
                f.write(data)
        except OSError:
            pass
        return data

    # ---- 状态
    @property
    def pow_count(self) -> int:
        return self.net.pow_count
