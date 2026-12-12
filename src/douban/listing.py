"""正在热映列表 + 城市列表解析。

数据源：https://movie.douban.com/cinema/nowplaying/{city_pinyin}/
这一页是服务端直出 HTML，不需要过 PoW（200，约 290KB），
页面里 li.list-item 自带完整的 data-* 属性，不用再逐部请求详情页。

页面结构（2025 稳定）：
  #cities-list a.city-item   -> 343 个城市，id=数字城市 id，uid=拼音
  li.list-item               -> 每部电影，data-category = nowplaying / upcoming
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import List, Optional

from lxml import html as LH

from .net import DoubanError, DoubanNet
from .store import Store

BASE = "https://movie.douban.com/cinema/nowplaying/{city}/"
CITY_REFERER = "https://movie.douban.com/cinema/nowplaying/beijing/"


def resource_dir() -> str:
    """打包资源目录。PyInstaller 解包后在 sys._MEIPASS，源码运行时是 src/。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "assets")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


@dataclass
class Movie:
    """列表里的一部电影（字段直接来自 li.list-item 的 data-*）。"""

    subject_id: str
    title: str
    score: str = ""
    vote_count: int = 0
    release: str = ""
    duration: str = ""
    region: str = ""
    director: str = ""
    actors: str = ""
    category: str = "nowplaying"  # nowplaying / upcoming
    poster: str = ""
    buyable: bool = False

    @property
    def is_now_playing(self) -> bool:
        return self.category == "nowplaying"


@dataclass
class City:
    city_id: str
    pinyin: str
    name: str


# ---- 解析
def dedupe_cities(cities: List[City]) -> List[City]:
    """按 city_id 去重，保持原有顺序。

    豆瓣热映页的城市选择器分两处渲染（顶部热门 25 个 + 按拼音分组全量），
    热门城市在分组里再出现一次，因此原始 DOM 有 371 个 a.city-item、
    实际只有 343 个不同城市（重复 28 个）。
    """
    seen = set()
    out: List[City] = []
    for c in cities:
        if c.city_id in seen:
            continue
        seen.add(c.city_id)
        out.append(c)
    return out


def parse_cities(doc) -> List[City]:
    out: List[City] = []
    for a in doc.cssselect("#cities-list a.city-item"):
        name = "".join(a.text_content().split())
        cid = a.get("id") or ""
        pinyin = a.get("uid") or ""
        if name and pinyin:
            out.append(City(city_id=cid, pinyin=pinyin, name=name))
    return dedupe_cities(out)


def _attr(node, name: str) -> str:
    return (node.get(name) or "").strip()


def parse_listing(html: str) -> tuple[List[Movie], List[City]]:
    doc = LH.fromstring(html)
    movies: List[Movie] = []
    seen = set()

    for li in doc.cssselect("li.list-item"):
        sid = _attr(li, "data-subject") or li.get("id") or ""
        title = _attr(li, "data-title")
        if not sid or not title or sid in seen:
            continue
        seen.add(sid)

        poster = ""
        img = li.cssselect("img")
        if img:
            poster = img[0].get("src") or img[0].get("data-original") or ""

        vote_raw = _attr(li, "data-votecount")
        try:
            vote = int(vote_raw)
        except ValueError:
            vote = 0

        movies.append(
            Movie(
                subject_id=sid,
                title=title,
                score=_attr(li, "data-score"),
                vote_count=vote,
                release=_attr(li, "data-release"),
                duration=_attr(li, "data-duration"),
                region=_attr(li, "data-region"),
                director=_attr(li, "data-director"),
                actors=_attr(li, "data-actors"),
                category=_attr(li, "data-category") or "nowplaying",
                poster=poster,
                buyable=_attr(li, "data-enough").lower() == "true",
            )
        )

    return movies, parse_cities(doc)


# ---- 抓取（带缓存）
class ListingService:
    """热映列表 + 城市列表，缓存落 SQLite（城市 7 天，列表 10 分钟）。

    存储层从「一 URL 一个 JSON 文件」换成了 SQLite（见 store.py），对外方法
    签名保持不变，调用方（service.py / UI）无感知。
    """

    CITIES_TTL = 7 * 24 * 3600
    LISTING_TTL = 10 * 60

    def __init__(self, net: DoubanNet, cache_dir: str, logger=None, store=None):
        self.net = net
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._log = logger or (lambda m: None)
        self.store = store or Store(os.path.join(cache_dir, "douban.db"), logger=self._log)
        self._mem: dict[str, tuple[float, list[Movie]]] = {}
        # 数据来源，供 UI 标注「离线数据」：net / cache / stale / bundled
        self.last_source = "net"
        self.last_city_source = "net"

    def cache_mtime(self, city_pinyin: str) -> float:
        """片单的抓取时间（Unix 秒），0 表示没有。"""
        return self.store.listing_fetched_at(city_pinyin or "beijing")

    def _bundled_cities(self) -> List[City]:
        """打包内置的城市表，断网且本地无缓存时使用。"""
        p = os.path.join(resource_dir(), "cities.json")
        if not os.path.exists(p):
            return []
        try:
            with open(p, encoding="utf-8") as f:
                return [City(**c) for c in json.load(f)]
        except Exception as exc:
            self._log(f"[cities] 内置表读取失败：{exc}")
            return []

    # -- 城市 --
    def _cities_impl(self, allow_stale: bool = True) -> List[City]:
        """新鲜缓存 -> 联网刷新 -> 过期缓存 -> 打包内置表。

        过期缓存不再优先于联网（旧实现会让城市表永不刷新），
        但联网失败时仍改用这份表，断网也能切换城市。
        """
        if not self.store.cities_stale(self.CITIES_TTL):
            rows = self.store.get_cities()
            if rows:
                self.last_city_source = "cache"
                return [City(**r) for r in rows]

        try:
            html = self.net.fetch(BASE.format(city="beijing"), referer=CITY_REFERER).text
            _, cities = parse_listing(html)
            if cities:
                self.store.save_cities(cities)
                self.last_city_source = "net"
                return cities
        except DoubanError as exc:
            self._log(f"[cities] 抓取失败：{exc}")

        if allow_stale:
            rows = self.store.get_cities()        # 忽略 TTL
            if rows:
                self._log("[cities] 回退到过期缓存")
                self.last_city_source = "stale"
                return [City(**r) for r in rows]

        bundled = self._bundled_cities()
        if bundled:
            self._log(f"[cities] 回退到内置城市表（{len(bundled)} 个）")
            self.last_city_source = "bundled"
            return bundled
        return []

    # -- 热映列表 --
    def cities(self, allow_stale: bool = True) -> List[City]:
        """对外接口：始终去重（兼容旧缓存里含重复项的情况）。"""
        return dedupe_cities(self._cities_impl(allow_stale))

    def listing(self, city_pinyin: str = "beijing", force: bool = False) -> List[Movie]:
        now = time.time()
        city_pinyin = city_pinyin or "beijing"

        if not force:
            hit = self._mem.get(city_pinyin)
            if hit and now - hit[0] < self.LISTING_TTL:
                self.last_source = "cache"
                return hit[1]
            rows = self.store.get_listing(city_pinyin, ttl=self.LISTING_TTL)
            if rows:
                movies = [Movie(**m) for m in rows]
                self._mem[city_pinyin] = (now, movies)
                self.last_source = "cache"
                return movies

        url = BASE.format(city=city_pinyin)
        try:
            html = self.net.fetch(url, referer=CITY_REFERER).text
            movies, cities = parse_listing(html)
            if not movies:
                raise DoubanError("页面结构变化：未解析到 li.list-item")
        except DoubanError as exc:
            self._log(f"[listing] 抓取失败：{exc}")
            stale = self.store.get_listing(city_pinyin)     # 忽略 TTL
            if stale:
                self._log("[listing] 回退到过期缓存（离线模式）")
                self.last_source = "stale"
                return [Movie(**m) for m in stale]
            raise

        self.store.save_listing(city_pinyin, movies)
        if cities:
            self.store.save_cities(cities)
        self._mem[city_pinyin] = (now, movies)
        self.last_source = "net"
        return movies
