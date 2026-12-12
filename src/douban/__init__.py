"""豆瓣数据抓取层（纯 Python，不依赖界面、可单独跑）。"""

from .net import DoubanNet, DoubanError, solve_pow, parse_challenge
from .listing import City, Movie, ListingService, parse_listing, parse_cities
from .detail import (
    MovieDetail,
    Comment,
    Celebrity,
    DetailService,
    parse_detail,
    parse_comments_page,
    parse_rexxar,
)
from .store import Store
from .service import AppService

__all__ = [
    "DoubanNet",
    "DoubanError",
    "solve_pow",
    "parse_challenge",
    "City",
    "Movie",
    "ListingService",
    "parse_listing",
    "parse_cities",
    "MovieDetail",
    "Comment",
    "Celebrity",
    "DetailService",
    "parse_detail",
    "parse_comments_page",
    "parse_rexxar",
    "Store",
    "AppService",
]
