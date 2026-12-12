"""豆瓣网络层。

豆瓣详情页的主反爬是 sec.douban.com 的一道 SHA-512 工作量证明（PoW）闸门：
无有效凭证访问详情页会 302 到 https://sec.douban.com/c?r=<原URL>&_s=<64hex>&a=1，
挑战页只有一段内联脚本，要求求出 nonce 使 sha512(cha + nonce) 的前 4 位为 "0000"，
再 POST tok/cha/sol/red 换取通行 cookie（dbsawcv1，:HttpOnly，Max-Age=120）。

本模块把这件事封装进 requests.Session：fetch() 遇到挑战自动解卷并重试，
上层代码拿到的永远是 200 的正常 HTML。
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
import urllib.parse
from typing import Callable, Optional

import requests
from requests.adapters import HTTPAdapter

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:153.0) "
    "Gecko/20100101 Firefox/153.0"
)

DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Connection": "keep-alive",
}

CHALLENGE_HOST = "sec.douban.com"
CHALLENGE_POST = "https://sec.douban.com/c"

# 挑战页特征：一个 id="sec" 的表单 + 内联 sha512 计算
_RE_SEC_FORM = re.compile(r'id="sec"', re.I)
_RE_SHA512 = re.compile(r"sha512", re.I)


class DoubanError(Exception):
    """抓取失败（网络 / 风控 / 结构变化）。"""


def looks_like_challenge(html: str) -> bool:
    return bool(_RE_SEC_FORM.search(html) and _RE_SHA512.search(html))


def parse_challenge(html: str) -> Optional[dict]:
    """从挑战页 HTML 里抠出 tok / cha / sol / red 四个隐藏字段。"""
    if not looks_like_challenge(html):
        return None

    def field(name: str) -> str:
        for pat in (r'id="%s"[^>]*value="([^"]*)"', r'name="%s"[^>]*value="([^"]*)"'):
            m = re.search(pat % name, html)
            if m:
                return m.group(1)
        return ""

    data = {k: field(k) for k in ("tok", "cha", "sol", "red")}
    if not data["cha"] or not data["tok"]:
        return None
    return data


def solve_pow(cha: str, difficulty: int = 4) -> int:
    """找最小 nonce 使 sha512(cha + nonce) 以 difficulty 个 '0' 开头。"""
    target = "0" * difficulty
    prefix = cha.encode("utf-8")
    nonce = 0
    while True:
        nonce += 1
        digest = hashlib.sha512(prefix + str(nonce).encode("ascii")).hexdigest()
        if digest.startswith(target):
            return nonce


class DoubanNet:
    """带 PoW 自动解卷的 HTTP 客户端（线程安全）。"""

    def __init__(self, logger: Optional[Callable[[str], None]] = None, timeout: int = 20):
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        # 海报是并发下载的（16 线程），默认连接池只有 10 个，会互相排队
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=2)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.timeout = timeout
        self._lock = threading.Lock()
        self._log = logger or (lambda msg: None)
        self.pow_count = 0
        self.last_pow_ms = 0

    # ---- 日志
    def log(self, msg: str) -> None:
        try:
            self._log(msg)
        except Exception:
            pass

    # ---- PoW
    def _submit_challenge(self, challenge: dict) -> None:
        t0 = time.time()
        nonce = solve_pow(challenge["cha"], 4)
        payload = {
            "tok": challenge["tok"],
            "cha": challenge["cha"],
            "sol": str(nonce),
            "red": challenge["red"],
        }
        resp = self.session.post(
            CHALLENGE_POST,
            data=payload,
            allow_redirects=False,
            timeout=self.timeout,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "https://sec.douban.com",
                "Referer": "https://sec.douban.com/",
            },
        )
        ms = int((time.time() - t0) * 1000)
        self.pow_count += 1
        self.last_pow_ms = ms
        self.log(f"[PoW] nonce={nonce} {ms}ms -> POST {resp.status_code}")
        if resp.status_code not in (200, 301, 302, 303):
            raise DoubanError(f"PoW 提交失败：HTTP {resp.status_code}")

    # ---- 取页面
    def fetch(
        self,
        url: str,
        *,
        referer: Optional[str] = None,
        max_hops: int = 8,
        headers: Optional[dict] = None,
    ) -> requests.Response:
        """GET 一个页面，自动跟随重定向并解开 sec.douban.com 的 PoW 挑战。

        返回 status_code == 200 的 Response；其它情况抛 DoubanError。
        """
        with self._lock:
            return self._fetch_locked(url, referer=referer, max_hops=max_hops, headers=headers)

    def _fetch_locked(self, url, *, referer, max_hops, headers) -> requests.Response:
        current = url
        extra = dict(headers or {})
        if referer:
            extra.setdefault("Referer", referer)

        last_status = None
        for _ in range(max_hops):
            try:
                resp = self.session.get(
                    current, allow_redirects=False, timeout=self.timeout, headers=extra
                )
            except requests.RequestException as exc:
                raise DoubanError(f"请求失败：{exc}") from exc

            last_status = resp.status_code

            if resp.status_code == 200:
                challenge = parse_challenge(resp.text)
                if challenge:
                    self._submit_challenge(challenge)
                    continue  # 拿到 cookie 后重试原地址
                return resp

            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location", "")
                if not location:
                    raise DoubanError(f"HTTP {resp.status_code} 但缺少 Location")
                nxt = urllib.parse.urljoin(current, location)

                if CHALLENGE_HOST in nxt:
                    # 落到挑战页：直接取它、解卷，然后回到原 URL
                    chal_resp = self.session.get(
                        nxt, allow_redirects=False, timeout=self.timeout
                    )
                    challenge = parse_challenge(chal_resp.text)
                    if challenge is None:
                        raise DoubanError("挑战页结构变化：未解析到 tok/cha")
                    self._submit_challenge(challenge)
                    continue

                current = nxt
                continue

            raise DoubanError(f"HTTP {last_status}: {url}")

        raise DoubanError(f"重定向/挑战轮次过多：{url}")

    def get_text(self, url: str, **kwargs) -> str:
        return self.fetch(url, **kwargs).text

    # ---- 下载二进制（海报）
    def get_bytes(self, url: str, *, referer: str = "https://movie.douban.com/") -> bytes:
        """图片 CDN（img*.doubanio.com）有防盗链：无 Referer 418，假 Referer 403，
        必须带豆瓣站内的 Referer。"""
        try:
            resp = self.session.get(
                url, timeout=self.timeout, headers={"Referer": referer}
            )
        except requests.RequestException as exc:
            raise DoubanError(f"图片下载失败：{exc}") from exc
        if resp.status_code != 200:
            raise DoubanError(f"图片 HTTP {resp.status_code}")
        return resp.content
