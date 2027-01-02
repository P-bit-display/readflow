"""
radar.py
--------
热门新书雷达：
1. 豆瓣「新书速递」与「一周热门图书」高分筛选（默认评分 >= 8.0）
2. Goodreads 热门英文新书（New Releases / Popular）
输出去重后的 BookIntent 列表，供静默归档引擎自动补入 Calibre 主库。
"""

import re
from typing import List, Set
import requests
from bs4 import BeautifulSoup
from src.config import Config
from src.models import BookIntent

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def fetch_douban_hot_new_books(min_rating: float = 8.0) -> List[BookIntent]:
    """抓取豆瓣新书速递与一周热门图书（评分 >= min_rating）"""
    intents: List[BookIntent] = []
    seen: Set[str] = set()
    sess = requests.Session()
    sess.trust_env = False  # 国内直连豆瓣

    # 1. 豆瓣新书速递（虚构 + 非虚构全部）
    latest_urls = [
        "https://book.douban.com/latest?subcat=%E5%85%A8%E9%83%A8",
        "https://book.douban.com/latest?subcat=%E5%85%A8%E9%83%A8&p=2",
    ]
    for url in latest_urls:
        try:
            r = sess.get(url, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for li in soup.select("ul.chart-dashed-list > li"):
                a = li.select_one("h2 a")
                if not a:
                    continue
                title = a.get_text(strip=True)
                rating_el = li.select_one(".font-small")
                rating_text = rating_el.get_text(strip=True) if rating_el else ""
                m_rat = re.search(r"(\d+\.\d+)", rating_text)
                rating = float(m_rat.group(1)) if m_rat else 0.0
                if rating < min_rating:
                    continue

                info_el = li.select_one("p.subject-abstract")
                author = info_el.get_text(strip=True).split("/")[0].strip() if info_el else None
                key = title.lower()
                if title and key not in seen:
                    seen.add(key)
                    intents.append(BookIntent(title=title, author=author, source="radar_douban"))
        except Exception as e:
            print(f"[!] 豆瓣新书速递拉取异常 ({url}): {e}")

    # 2. 豆瓣热门图书排行（虚构 + 非虚构）
    chart_urls = [
        "https://book.douban.com/chart?subcat=F",
        "https://book.douban.com/chart?subcat=I",
    ]
    for url in chart_urls:
        try:
            r = sess.get(url, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for li in soup.select("ul.chart-dashed-list > li"):
                a = li.select_one("h2 a")
                if not a:
                    continue
                title = a.get_text(strip=True)
                rating_el = li.select_one(".font-small")
                rating_text = rating_el.get_text(strip=True) if rating_el else ""
                m_rat = re.search(r"(\d+\.\d+)", rating_text)
                rating = float(m_rat.group(1)) if m_rat else 0.0
                if rating < min_rating:
                    continue

                info_el = li.select_one("p.subject-abstract")
                author = info_el.get_text(strip=True).split("/")[0].strip() if info_el else None
                key = title.lower()
                if title and key not in seen:
                    seen.add(key)
                    intents.append(BookIntent(title=title, author=author, source="radar_douban"))
        except Exception as e:
            print(f"[!] 豆瓣热门榜拉取异常 ({url}): {e}")

    return intents


def fetch_goodreads_hot_new_books(limit: int = 15) -> List[BookIntent]:
    """抓取 Goodreads 近期热门英文新书（走配置的代理）"""
    intents: List[BookIntent] = []
    seen: Set[str] = set()
    proxy = Config.HTTP_PROXY
    proxies = {"http": proxy, "https": proxy} if proxy else None

    urls = [
        "https://www.goodreads.com/book/popular_by_date/2026",
        "https://www.goodreads.com/new_releases",
    ]
    for url in urls:
        if len(intents) >= limit:
            break
        try:
            r = requests.get(url, headers=HEADERS, proxies=proxies, timeout=18)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            # 适配 Goodreads 新版与经典版页面结构
            cards = soup.select("article.BookListItem, .BookCard, .bookBox")
            for c in cards:
                t_el = c.select_one("h3 a, .BookTitle a, a.bookTitle, img[alt]")
                a_el = c.select_one(".ContributorLink__name, a.authorName")
                if not t_el:
                    continue
                title = (t_el.get("alt") if t_el.name == "img" else t_el.get_text(strip=True)) or ""
                title = title.strip()
                author = a_el.get_text(strip=True) if a_el else None
                key = title.lower()
                if title and len(title) > 1 and key not in seen:
                    seen.add(key)
                    intents.append(BookIntent(title=title, author=author, source="radar_goodreads"))
                    if len(intents) >= limit:
                        break
        except Exception as e:
            print(f"[!] Goodreads 热门新书拉取异常 ({url}): {e}")

    return intents


def fetch_weread_hot_new_books(limit: int = 15) -> List[BookIntent]:
    """抓取微信读书飙升榜与新书榜（捕捉中文热门新书最敏捷）"""
    intents: List[BookIntent] = []
    seen: Set[str] = set()
    sess = requests.Session()
    sess.trust_env = False  # 国内直连微信读书

    urls = [
        "https://weread.qq.com/web/category/newbook",
        "https://weread.qq.com/web/category/rising",
    ]
    for url in urls:
        if len(intents) >= limit:
            break
        try:
            r = sess.get(url, headers=HEADERS, timeout=12)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for item in soup.select(".wr_bookList_item"):
                t_el = item.select_one(".wr_bookList_item_title")
                a_el = item.select_one(".wr_bookList_item_author")
                if not t_el:
                    continue
                raw_title = t_el.get_text(strip=True)
                # 剔除期刊与纯影视宣传副标题括号
                if re.search(r"20\d\d年第\d+期|合订本", raw_title):
                    continue
                title = re.sub(r"（[^）]*(?:影视原著|主演|全\d+册)[^）]*）", "", raw_title).strip()
                author = a_el.get_text(strip=True) if a_el else None
                key = title.lower()
                if title and len(title) > 1 and key not in seen:
                    seen.add(key)
                    intents.append(BookIntent(title=title, author=author, source="radar_weread"))
                    if len(intents) >= limit:
                        break
        except Exception as e:
            print(f"[!] 微信读书热榜拉取异常 ({url}): {e}")

    return intents


def fetch_all_hot_new_books(min_douban_rating: float = 8.0) -> List[BookIntent]:
    """聚合所有热门新书雷达源（豆瓣高分新书 + 微信读书新书/飙升榜 + Goodreads 热门英文新书）"""
    books = []
    books.extend(fetch_douban_hot_new_books(min_rating=min_douban_rating))
    books.extend(fetch_weread_hot_new_books(limit=15))
    books.extend(fetch_goodreads_hot_new_books(limit=12))
    return books
