"""电影详情页解析。

数据来自三处，各取所需：
1. PC 详情页 /subject/{id}/，提供星级分布、好于百分比、info、演职员、热门短评。
   这一页要过 sec.douban.com 的 PoW，由 net.DoubanNet 自动处理。
2. PC 短评页 /subject/{id}/comments?start=0，一页 20 条完整短评。未登录时
   start >= 105 返回 403，所以只抓首屏。
3. 手机端接口 m.douban.com/rexxar/api/v2/movie/{id}，不需要 cookie 也不过 PoW，
   带上豆瓣 Referer 即可。intro 字段是完整简介，PC 页面的 v:summary 是截断版。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field, fields, asdict
from typing import Dict, List, Optional

from lxml import html as LH

from .net import DoubanError, DoubanNet
from .store import Store

SUBJECT_URL = "https://movie.douban.com/subject/{sid}/"
COMMENTS_URL = (
    "https://movie.douban.com/subject/{sid}/comments"
    "?start={start}&limit=20&status=P&sort=new_score"
)
REXXAR_URL = "https://m.douban.com/rexxar/api/v2/movie/{sid}?ck=&for_mobile=1"
REXXAR_REFERER = "https://m.douban.com/movie/subject/{sid}/"
SUBJECT_REFERER = "https://movie.douban.com/subject/{sid}/"


@dataclass
class Celebrity:
    name: str
    role: str = ""
    url: str = ""
    avatar: str = ""


@dataclass
class Comment:
    user: str
    star: int = 0       # 0=未评分，1-5=星级
    date: str = ""
    useful: int = 0
    text: str = ""
    user_url: str = ""


@dataclass
class MovieDetail:
    subject_id: str
    title: str = ""
    year: str = ""
    rating: str = ""
    rating_count: str = ""
    rating_weight: Dict[str, str] = field(default_factory=dict)   # {"5星": "42.6%", ...}
    better_than: List[str] = field(default_factory=list)
    rank: str = ""
    genres: List[str] = field(default_factory=list)
    info: Dict[str, str] = field(default_factory=dict)            # 导演/编剧/主演/类型/上映...
    summary: str = ""
    summary_complete: bool = False
    poster: str = ""
    celebrities: List[Celebrity] = field(default_factory=list)
    hot_comments: List[Comment] = field(default_factory=list)
    all_comments: List[Comment] = field(default_factory=list)
    recommendations: List[dict] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    comments_total: str = ""
    reviews_total: str = ""
    guest_limited: bool = False
    source_url: str = ""
    from_cache: bool = False          # True = 本次结果来自本地缓存（离线/新鲜命中）


def _detail_from_dict(raw: dict) -> MovieDetail:
    """把磁盘缓存里的 dict 还原成 MovieDetail（含嵌套的演职员 / 短评）。"""
    raw = dict(raw)
    for key, cls in (
        ("celebrities", Celebrity),
        ("hot_comments", Comment),
        ("all_comments", Comment),
    ):
        if raw.get(key):
            raw[key] = [cls(**c) for c in raw[key]]
    known = {f.name for f in fields(MovieDetail)}
    return MovieDetail(**{k: v for k, v in raw.items() if k in known})


# ---- 工具
def _text(node) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.text_content()).strip()


def _first(doc, selector: str):
    found = doc.cssselect(selector)
    return found[0] if found else None


def _pick(doc, *selectors: str):
    """按顺序返回第一个存在的节点（显式 None 判断，避免 lxml 元素真值告警）。"""
    for sel in selectors:
        node = _first(doc, sel)
        if node is not None:
            return node
    return None


def _attr(node, name: str, default: str = "") -> str:
    if node is None:
        return default
    return (node.get(name) or default).strip()


# ---- info 键值
def parse_info(doc) -> Dict[str, str]:
    """把 div#info 里 `<span class="pl">导演</span>: 名字<br/>` 的键值对拆出来。

    lxml 的 text_content() 会丢掉 <br> 边界，所以自己遍历子节点重建行。
    """
    out: Dict[str, str] = {}
    info = _first(doc, "#info")
    if info is None:
        return out

    lines: List[list] = [[]]
    for el in info.iter():
        if el is info:
            continue
        if el.tag == "br":
            lines.append([])
            continue
        if el.tag == "span" and "pl" in (el.get("class") or ""):
            if lines[-1]:
                lines.append([])
            lines[-1].append(("key", el.text_content()))
        else:
            if el.text:
                lines[-1].append(("text", el.text))
            if el.tail:
                lines[-1].append(("text", el.tail))

    for parts in lines:
        if not parts:
            continue
        key = None
        buf: List[str] = []
        for kind, val in parts:
            if kind == "key" and key is None:
                key = re.sub(r"[：:]\s*$", "", re.sub(r"[\s\u00a0]+", " ", val)).strip()
            else:
                buf.append(val)
        if not key:
            continue
        value = re.sub(r"[\s\u00a0]+", " ", "".join(buf)).strip()
        value = re.sub(r"\s*/\s*", " / ", value).lstrip(":：").strip()
        if value:
            out[key] = value
    return out


# ---- 短评
def _parse_comments(doc, selector: str) -> List[Comment]:
    out: List[Comment] = []
    for el in doc.cssselect(selector):
        info_links = el.cssselect(".comment-info a")
        user = _text(info_links[0]) if info_links else ""
        user_url = _attr(info_links[0], "href") if info_links else ""

        rating = _pick(el, ".comment-info .rating", ".rating")
        star = 0
        if rating is not None:
            m = re.search(r"allstar(\d+)", rating.get("class") or "")
            if m:
                star = max(0, min(5, int(m.group(1)) // 10))

        # 优先用 title 属性拿完整时间，否则退回文本
        time_node = _first(el, ".comment-time")
        date = _attr(time_node, "title") or _text(time_node)

        # 有用数：<span class="votes vote-count">857</span>，或按钮里的 "有用 (857)"
        useful = 0
        vote_text = _text(_pick(el, ".votes", ".vote-count"))
        if not vote_text:
            for node in el.cssselect(".btn-use-full, .comment-vote, .use-full"):
                vote_text = _text(node)
                if vote_text:
                    break
        m = re.search(r"(\d[\d,]*)", vote_text)
        if m:
            useful = int(m.group(1).replace(",", ""))

        body = _text(_pick(el, ".short", ".comment-content", "p"))
        if not user and not body:
            continue
        out.append(
            Comment(user=user, star=star, date=date, useful=useful,
                    text=body, user_url=user_url)
        )
    return out


def _celebrity_avatar(el) -> str:
    """演职员头像不是 <img>，而是 .avatar 的 background-image。"""
    avatar = _first(el, ".avatar")
    if avatar is not None:
        style = avatar.get("style") or ""
        m = re.search(r"url\(\s*['\"]?([^)'\"]+)", style)
        if m:
            return m.group(1).strip()
        img = _first(el, ".avatar img")
        return _attr(img, "src")
    return ""


# ---- 详情页
def parse_detail(html: str, subject_id: str) -> MovieDetail:
    doc = LH.fromstring(html)
    d = MovieDetail(subject_id=subject_id, source_url=SUBJECT_URL.format(sid=subject_id))

    d.title = (
        _text(_first(doc, 'h1 span[property="v:itemreviewed"]')) or _text(_first(doc, "h1"))
    )
    d.year = _text(_first(doc, "h1 .year"))
    d.rating = _text(_pick(doc, 'strong[property="v:average"]', ".rating_num"))
    d.rating_count = _text(_first(doc, 'span[property="v:votes"]'))

    for item in doc.cssselect(".ratings-on-weight .item"):
        spans = item.cssselect("span")
        if len(spans) >= 2:
            key, val = _text(spans[0]), _text(spans[1])
            if key:
                d.rating_weight[key] = val

    d.better_than = [_text(a) for a in doc.cssselect(".rating_betterthan a")]
    d.rank = _text(_first(doc, ".top250-no"))
    d.genres = [_text(s) for s in doc.cssselect('span[property="v:genre"]')]
    d.info = parse_info(doc)
    d.summary = _text(_first(doc, 'span[property="v:summary"]')) or _text(
        _first(doc, "#link-report span")
    )

    poster_node = _pick(doc, "#mainpic img", 'img[rel="v:image"]')
    d.poster = _attr(poster_node, "src")

    for el in doc.cssselect(".celebrities .celebrity"):
        name_node = _first(el, ".name a")
        d.celebrities.append(
            Celebrity(
                name=_text(name_node),
                role=_text(_first(el, ".role")),
                url=_attr(name_node, "href"),
                avatar=_celebrity_avatar(el),
            )
        )

    d.hot_comments = _parse_comments(doc, "#hot-comments .comment-item")

    for dl in doc.cssselect(".recommendations-bd dl"):
        a = _first(dl, "dd a")
        if a is not None:
            img = _first(dl, "img")
            d.recommendations.append(
                {
                    "title": _text(a),
                    "url": _attr(a, "href"),
                    "poster": _attr(img, "src"),
                }
            )

    d.tags = [_text(a) for a in doc.cssselect(".tags-body a")]

    total = _first(doc, "#comments-section .mod-hd h2 span.pl a")
    if total is not None:
        d.comments_total = _text(total)
    rv = _first(doc, "#reviews-wrapper h2 span.pl a")
    if rv is not None:
        d.reviews_total = _text(rv)

    d.guest_limited = bool(re.search(r"没有访问权限|登录后重试", html))
    return d


def parse_comments_page(html: str) -> List[Comment]:
    doc = LH.fromstring(html)
    return _parse_comments(doc, ".comment-item")


# ---- 手机端接口
def parse_rexxar(data: dict) -> dict:
    """手机端接口：主打拿完整简介 intro（PC 页面是截断版）。"""
    intro = (data.get("intro") or "").strip()
    rating = data.get("rating") or {}
    pic = (data.get("pic") or {}).get("large", "")
    return {
        "intro": intro,
        "intro_truncated": intro.endswith("...") or intro.endswith("…"),
        "title": data.get("title", ""),
        "original_title": data.get("original_title", ""),
        "year": data.get("year", ""),
        "rating": rating.get("value"),
        "rating_count": rating.get("count"),
        "genres": data.get("genres", []),
        "countries": data.get("countries", []),
        "languages": data.get("languages", []),
        "durations": data.get("durations", []),
        "pubdate": data.get("pubdate", []),
        "aka": data.get("aka", []),
        "tags": data.get("tags", []),
        "directors": [p.get("name") for p in (data.get("directors") or [])],
        "actors": [p.get("name") for p in (data.get("actors") or [])[:12]],
        "pic": pic,
        "comment_count": data.get("comment_count"),
        "review_count": data.get("review_count"),
        "vendor_count": data.get("vendor_count"),
        "sharing_url": data.get("sharing_url", ""),
        "trailer_count": len(data.get("trailers") or []),
    }


# ---- 服务
class DetailService:
    # 详情变化慢，缓存 6 小时；断网时忽略 TTL 直接读旧数据
    DETAIL_TTL = 6 * 3600

    def __init__(self, net: DoubanNet, cache_dir: str, logger=None, store=None):
        self.net = net
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._log = logger or (lambda m: None)
        # 与 ListingService 共用同一个 Store（同一个 douban.db，每线程独立连接）
        self.store = store or Store(os.path.join(cache_dir, "douban.db"), logger=self._log)

    def _load_cache(self, subject_id: str, ttl: int):
        """从 SQLite 读详情。ttl=10**9 表示忽略新鲜度，用于离线回退。"""
        raw = self.store.get_detail(subject_id, ttl=ttl)
        if not raw:
            return None
        try:
            return _detail_from_dict(raw)
        except Exception as exc:
            self._log(f"[detail] 缓存读取失败 {subject_id}: {exc}")
            return None

    def fetch_detail(self, subject_id: str, with_comments: bool = True) -> MovieDetail:
        """三级策略：新鲜缓存 -> 联网抓取 -> 联网失败回退过期缓存。

        旧实现只写缓存不读，等于每个详情都必过 PoW；现在断网也能看历史详情。
        """
        fresh = self._load_cache(subject_id, self.DETAIL_TTL)
        if fresh is not None:
            fresh.from_cache = True
            self._log(f"[detail] 命中磁盘缓存 {subject_id}")
            return fresh

        try:
            return self._fetch_online(subject_id, with_comments)
        except DoubanError as exc:
            stale = self._load_cache(subject_id, 10 ** 9)
            if stale is not None:
                stale.from_cache = True
                self._log(f"[detail] 抓取失败，回退到旧缓存：{exc}")
                return stale
            raise

    def _fetch_online(self, subject_id: str, with_comments: bool = True) -> MovieDetail:
        """走网络抓取（PoW 由 net 自动处理，失败抛 DoubanError）。"""
        html = self.net.fetch(
            SUBJECT_URL.format(sid=subject_id),
            referer="https://movie.douban.com/cinema/nowplaying/beijing/",
        ).text
        d = parse_detail(html, subject_id)

        # ---- 完整简介 + 若干补充字段（手机端接口，不需要 cookie）
        try:
            raw = self.net.fetch(
                REXXAR_URL.format(sid=subject_id),
                referer=REXXAR_REFERER.format(sid=subject_id),
            ).text
            rx = parse_rexxar(json.loads(raw))
            if rx["intro"]:
                # 手机端 intro 是权威完整版；PC 版带 "..." 一律不用
                if len(rx["intro"]) >= len(d.summary):
                    d.summary = rx["intro"]
                d.summary_complete = not rx["intro_truncated"]
            if rx["tags"] and not d.tags:
                d.tags = list(rx["tags"])[:12]
            if rx["comment_count"] is not None and not d.comments_total:
                d.comments_total = f"全部 {rx['comment_count']} 条"
            if rx["review_count"] is not None and not d.reviews_total:
                d.reviews_total = f"全部 {rx['review_count']} 条"
            if not d.poster and rx["pic"]:
                d.poster = rx["pic"]
            for key, val in (("制片国家/地区", rx["countries"]), ("语言", rx["languages"])):
                if key not in d.info and val:
                    d.info[key] = " / ".join(val)
            if "片长" not in d.info and rx["durations"]:
                d.info["片长"] = " / ".join(rx["durations"])
            if "又名" not in d.info and rx["aka"]:
                d.info["又名"] = " / ".join(rx["aka"][:4])
        except Exception as exc:
            self._log(f"[detail] rexxar 失败（简介可能是截断版）：{exc}")

        # ---- 短评首屏（未登录最多约 100 条，这里只抓第一页 20 条）
        if with_comments:
            try:
                ch = self.net.fetch(
                    COMMENTS_URL.format(sid=subject_id, start=0),
                    referer=SUBJECT_REFERER.format(sid=subject_id),
                ).text
                d.all_comments = parse_comments_page(ch)
            except DoubanError as exc:
                self._log(f"[detail] 短评抓取失败：{exc}")

        try:
            self.store.save_detail(d)
        except Exception as exc:
            self._log(f"[detail] 写入数据库失败 {subject_id}: {exc}")
        return d
