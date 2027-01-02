"""ISBN 元数据增强：用 Open Library / Google Books 为阅读意图补全 ISBN（带磁盘缓存与熔断）。"""

import json
import os
import time
from typing import Optional, Tuple

from src.config import Config
from src.http_utils import http_get, normalize_text, title_similarity
from src.models import BookIntent

CACHE_FILE = Config.DATA_DIR / "metadata_cache.json"
CACHE_TTL_SECONDS = 7 * 24 * 3600
CIRCUIT_OPEN_SECONDS = 1800
FAIL_STREAK_LIMIT = 3

_MEM_CACHE: Optional[dict] = None
_FAIL_STREAK = 0
_CIRCUIT_OPEN_UNTIL = 0.0


def _env_enabled(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _load_cache() -> dict:
    global _MEM_CACHE
    if _MEM_CACHE is not None:
        return _MEM_CACHE
    _MEM_CACHE = {}
    try:
        if CACHE_FILE.exists():
            data = json.load(open(CACHE_FILE, "r", encoding="utf-8"))
            if isinstance(data, dict):
                _MEM_CACHE = data
    except Exception:
        _MEM_CACHE = {}
    return _MEM_CACHE


def _save_cache() -> None:
    if _MEM_CACHE is None:
        return
    try:
        tmp = CACHE_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_MEM_CACHE, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def _cache_key(title: str, author: Optional[str]) -> str:
    return f"{normalize_text(title)}|{normalize_text(author or '')}"


def _pick_isbn(values) -> Optional[str]:
    cleaned = []
    for v in values or []:
        s = str(v or "").replace("-", "").strip()
        if s:
            cleaned.append(s)
    for s in cleaned:
        if len(s) == 13 and s.isdigit():
            return s
    for s in cleaned:
        if len(s) == 10 and s[:9].isdigit():
            return s
    return None


def _author_ok(intent_author: Optional[str], candidate_names) -> bool:
    if not intent_author:
        return True
    a = normalize_text(intent_author)
    names = [normalize_text(n) for n in (candidate_names or []) if n]
    if not a or not names:
        return True
    return any(a in n or n in a for n in names)


def _from_openlibrary(title: str, author: Optional[str]) -> Tuple[Optional[str], bool]:
    params = {"title": title, "limit": 5, "fields": "title,author_name,isbn,first_publish_year"}
    if author:
        params["author"] = author
    resp = http_get("https://openlibrary.org/search.json", params=params, timeout=8)
    if not resp or resp.status_code != 200:
        return None, False
    try:
        docs = resp.json().get("docs", [])
    except Exception:
        return None, False
    best_doc = None
    best_score = 0.0
    for doc in docs:
        score = title_similarity(title, doc.get("title", ""))
        if not _author_ok(author, doc.get("author_name")):
            score -= 0.15
        if score > best_score:
            best_score, best_doc = score, doc
    if best_doc and best_score >= 0.55:
        isbn = _pick_isbn(best_doc.get("isbn"))
        if isbn:
            return isbn, True
    return None, True


def _from_google_books(title: str, author: Optional[str]) -> Tuple[Optional[str], bool]:
    q = f'intitle:"{title}"'
    if author:
        q += f' inauthor:"{author}"'
    params = {"q": q, "maxResults": 5, "printType": "books"}
    key = (os.getenv("GOOGLE_BOOKS_API_KEY", "") or "").strip()
    if key:
        params["key"] = key
    resp = http_get(
        "https://www.googleapis.com/books/v1/volumes",
        params=params,
        timeout=8,
    )
    if not resp or resp.status_code != 200:
        return None, False
    try:
        items = resp.json().get("items", [])
    except Exception:
        return None, False
    best_isbn = None
    best_score = 0.0
    for item in items:
        info = item.get("volumeInfo") or {}
        score = title_similarity(title, info.get("title", ""))
        if not _author_ok(author, info.get("authors")):
            score -= 0.15
        if score <= best_score or score < 0.55:
            continue
        ident = []
        for entry in info.get("industryIdentifiers") or []:
            if entry.get("type") in ("ISBN_13", "ISBN_10", "OTHER"):
                ident.append(entry.get("identifier"))
        isbn = _pick_isbn(ident)
        if isbn:
            best_score, best_isbn = score, isbn
    return best_isbn, True


def enrich_isbn(intent: BookIntent) -> bool:
    """为 intent 补全 ISBN（原地修改）。返回是否补全成功。失败/无命中不影响主流程。"""
    global _FAIL_STREAK, _CIRCUIT_OPEN_UNTIL
    if not _env_enabled("ENABLE_METADATA_ENRICH", "true"):
        return False
    if intent.isbn:
        return False
    if _CIRCUIT_OPEN_UNTIL and time.time() < _CIRCUIT_OPEN_UNTIL:
        return False

    cache = _load_cache()
    key = _cache_key(intent.clean_title, intent.author)
    entry = cache.get(key)
    now = time.time()
    if isinstance(entry, dict) and now - float(entry.get("ts", 0)) < CACHE_TTL_SECONDS:
        cached_isbn = entry.get("isbn")
        if cached_isbn:
            intent.isbn = cached_isbn
            return True
        return False

    any_ok = False
    isbn = None
    ol_isbn, ol_ok = _from_openlibrary(intent.clean_title, intent.author)
    any_ok = any_ok or ol_ok
    if ol_isbn:
        isbn = ol_isbn
    else:
        gb_isbn, gb_ok = _from_google_books(intent.clean_title, intent.author)
        any_ok = any_ok or gb_ok
        if gb_isbn:
            isbn = gb_isbn

    if not any_ok:
        _FAIL_STREAK += 1
        if _FAIL_STREAK >= FAIL_STREAK_LIMIT:
            _CIRCUIT_OPEN_UNTIL = time.time() + CIRCUIT_OPEN_SECONDS
            print(f"[!] 元数据源连续 {_FAIL_STREAK} 次不可达，暂停 ISBN 补全 {CIRCUIT_OPEN_SECONDS // 60} 分钟。")
        return False

    _FAIL_STREAK = 0
    cache[key] = {"isbn": isbn or "", "ts": int(now)}
    _save_cache()
    if isbn:
        intent.isbn = isbn
        print(f"[*] 元数据补全 ISBN: 《{intent.clean_title}》 → {isbn}")
        return True
    return False
