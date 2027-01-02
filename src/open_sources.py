"""合法开放获取书源集合：MediaWiki（维基文库/Wikibooks）等。

每个 search_* 函数：接收 BookIntent，成功返回本地 EPUB/PDF 路径，失败返回 None，
并把渠道健康状态记录到 SearchHealth（非门控渠道，仅用于诊断）。
"""

import os
import re
import time
import json
import html as html_lib
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import quote, unquote, urljoin

import requests
from bs4 import BeautifulSoup

from src.config import Config
from src.epub_builder import build_epub
from src.http_utils import (
    HEADERS,
    clean_filename,
    download_book_file,
    has_cjk,
    http_get,
    http_post_json,
    make_session,
    normalize_text,
    title_matches,
    title_similarity,
)
from src.models import BookIntent
from src.searchers import SearchHealth


def _flag(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        v = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        v = default
    return max(v, minimum)


_BORING_PAGE_HINTS = ("消歧義", "消歧义", "考證（", "考证（", "目錄", "目录", "索引")

# 维基媒体要求有辨识度的 User-Agent；通用浏览器 UA 会被 403
_WIKI_HEADERS = {
    "User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_WIKI_LOCK = threading.Lock()
_WIKI_LAST = 0.0


def _wiki_throttle() -> None:
    """维基媒体要求低频访问：全局限速（跨线程），默认 1 秒/次。"""
    global _WIKI_LAST
    try:
        interval = float(os.getenv("WIKI_REQUEST_INTERVAL", "1.0"))
    except ValueError:
        interval = 1.0
    with _WIKI_LOCK:
        wait = interval - (time.time() - _WIKI_LAST)
        if wait > 0:
            time.sleep(wait)
        _WIKI_LAST = time.time()


def _author_present(author: Optional[str], html_text: str) -> bool:
    """校验页面正文是否提到目标作者，避免同名/异地作品误配（如维基文库《小王子》是清代笔记）。"""
    if not author:
        return True
    a = normalize_text(author)
    if not a:
        return True
    t = normalize_text(html_text or "")
    if a in t:
        return True
    if has_cjk(author):
        grams = {a[i:i + 2] for i in range(len(a) - 1)} if len(a) >= 2 else {a}
        return any(g in t for g in grams)
    parts = [normalize_text(p) for p in re.split(r"[\s,，、/]+", author) if p.strip()]
    return any(p and p in t for p in parts)


def _choose_mediawiki_title(query: str, titles: List[str]) -> Optional[str]:
    if not titles:
        return None
    qn = normalize_text(query)
    if has_cjk(query):
        # 中文标题必须精确相等、繁简同长度、或互相包含；禁止按相关度盲选，防止
        # “Micro-LED显示技术”误配到一篇提到该词的税收政策通知。
        if not qn:
            return None
        matches = []
        for t in titles:
            tn = normalize_text(t)
            if not tn:
                continue
            if tn == qn or len(tn) == len(qn) or (len(qn) >= 2 and (qn in tn or tn in qn)):
                matches.append(t)
        if not matches:
            return None
        clean = [t for t in matches if not any(h in t for h in _BORING_PAGE_HINTS)]
        return clean[0] if clean else None
    best = None
    best_score = 0.0
    for t in titles:
        s = title_similarity(query, t)
        if s > best_score:
            best_score, best = s, t
    return best if best_score >= 0.55 else None


def _mediawiki_find_page(host: str, query: str) -> Tuple[Optional[str], bool]:
    """在指定 MediaWiki 站点检索页面：返回 (页面标题, 接口是否可达)。"""
    api = f"https://{host}/w/api.php"
    _wiki_throttle()
    resp = http_get(
        api,
        params={"action": "opensearch", "search": query, "limit": 10, "namespace": 0, "format": "json"},
        headers=_WIKI_HEADERS,
        timeout=12,
    )
    reachable = bool(resp and resp.status_code == 200)
    titles: List[str] = []
    if reachable:
        try:
            data = resp.json()
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
                titles = [str(t) for t in data[1]]
        except Exception:
            pass
    if not titles:
        _wiki_throttle()
        resp2 = http_get(
            api,
            params={
                "action": "query", "list": "search", "srsearch": query,
                "srlimit": 5, "srnamespace": 0, "format": "json",
            },
            headers=_WIKI_HEADERS,
            timeout=12,
        )
        reachable = reachable or bool(resp2 and resp2.status_code == 200)
        if resp2 and resp2.status_code == 200:
            try:
                hits = resp2.json().get("query", {}).get("search", [])
                titles = [str(h.get("title", "")) for h in hits if h.get("title")]
            except Exception:
                pass
    return _choose_mediawiki_title(query, titles), reachable


def _mediawiki_parse(host: str, title: str, language: str = "") -> Tuple[Optional[str], Optional[str], bool]:
    """渲染 MediaWiki 页面为 HTML：返回 (真实标题, html, 是否可达)。"""
    api = f"https://{host}/w/api.php"
    params = {
        "action": "parse", "page": title, "prop": "text", "format": "json",
        "formatversion": 2, "redirects": 1, "disableeditsection": 1,
        "disablelimitreport": 1, "disabletoc": 1,
    }
    if language == "zh":
        params["variant"] = "zh-hans"
    _wiki_throttle()
    resp = http_get(api, params=params, headers=_WIKI_HEADERS, timeout=25)
    if not resp or resp.status_code != 200:
        return None, None, False
    try:
        parse = resp.json().get("parse", {})
        text = parse.get("text")
        if isinstance(text, dict):
            text = text.get("*")
        resolved = parse.get("title") or title
        return resolved, text or "", True
    except Exception:
        return None, None, False


def _collect_subpages(html: str, resolved_title: str, limit: int) -> List[str]:
    """从页面链接中收集同一本书的子页面（如 紅樓夢/第001回），保持出现顺序。"""
    result: List[str] = []
    seen = set()
    try:
        soup = BeautifulSoup(html or "", "html.parser")
    except Exception:
        return result
    prefix = "/wiki/" + resolved_title + "/"
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        if not href.startswith("/wiki/"):
            continue
        path = unquote(href.split("#", 1)[0])
        if not path.startswith(prefix):
            continue
        sub = path[len("/wiki/"):]
        if not sub or sub in seen:
            continue
        if any(bad in sub for bad in ("?action=", "Special:", "File:")):
            continue
        seen.add(sub)
        result.append(sub)
        if len(result) >= limit:
            break
    return result


def _fetch_mediawiki_book(
    host: str,
    resolved_title: str,
    main_html: str,
    language: str,
    intent: BookIntent,
) -> Optional[str]:
    max_subpages = _int_env("WIKI_MAX_SUBPAGES", 200, 1)
    subpages = _collect_subpages(main_html, resolved_title, max_subpages)
    try:
        plain_text = BeautifulSoup(main_html or "", "html.parser").get_text(" ", strip=True)
    except Exception:
        plain_text = ""
    if not subpages and len(plain_text) < 300:
        print(f"[!] [{host}] 页面《{resolved_title}》内容过短（疑似消歧义/目录/通知），跳过。")
        return None
    sections: List[Tuple[str, str]] = []
    if subpages:
        def fetch_one(sp: str):
            t, html, ok = _mediawiki_parse(host, sp, language=language)
            return sp, (html or ""), ok
        workers = min(2, max(1, len(subpages)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            fetched = list(ex.map(fetch_one, subpages))
        for sp, html, ok in fetched:
            if ok and (html or "").strip():
                sections.append((sp.split("/", 1)[-1], html))
        if not sections:
            sections.append((resolved_title, main_html))
        else:
            # 主页面通常是目录/版本说明，放在最前面作为前言
            if (main_html or "").strip():
                sections.insert(0, (resolved_title, main_html))
    else:
        sections.append((resolved_title, main_html))
    source_url = f"https://{host}/wiki/{quote(resolved_title)}"
    body = "".join(f'<h2 class="chapter-title">{t}</h2>{h}' for t, h in sections) + (
        f'<p class="source-note">来源：{html_lib.escape(source_url)}；文本许可以原页面为准'
        "（通常为公版或 CC BY-SA）。</p>"
    )
    out_path = Config.CACHE_DIR / f"{clean_filename(intent.clean_title)}.epub"
    try:
        path = build_epub(
            title=intent.clean_title,
            author=intent.author or "",
            body_html=body,
            out_path=out_path,
            language=language,
            base_url=f"https://{host}",
            source_url=f"https://{host}/wiki/{quote(resolved_title)}",
        )
        print(f"[+] [{host}] 生成 EPUB 成功（{len(sections)} 节）: {path}")
        return path
    except Exception as e:
        print(f"[!] [{host}] 生成 EPUB 失败: {e}")
        return None


def search_wikisource(intent: BookIntent) -> Optional[str]:
    """维基文库（默认中文）：检索页面 + 自动收子页面 + 自建 EPUB。"""
    if not _flag("ENABLE_WIKISOURCE", "true"):
        SearchHealth.record("wikisource", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or not has_cjk(query):
        SearchHealth.record("wikisource", "ok")
        return None
    title, reachable = _mediawiki_find_page("zh.wikisource.org", query)
    if not reachable:
        SearchHealth.record("wikisource", "error")
        return None
    if not title:
        SearchHealth.record("wikisource", "ok")
        return None
    resolved, html, ok = _mediawiki_parse("zh.wikisource.org", title, language="zh")
    if not ok:
        SearchHealth.record("wikisource", "error")
        return None
    if not resolved or not (html or "").strip():
        SearchHealth.record("wikisource", "ok")
        return None
    if "消歧義" in resolved or "消歧义" in resolved:
        SearchHealth.record("wikisource", "ok")
        return None
    if not _author_present(intent.author, html):
        print(f"[!] [维基文库] 页面《{resolved}》作者与《{intent.clean_title}》不匹配，跳过。")
        SearchHealth.record("wikisource", "ok")
        return None
    path = _fetch_mediawiki_book("zh.wikisource.org", resolved, html, "zh", intent)
    SearchHealth.record("wikisource", "ok" if path else "error")
    return path


def search_wikibooks(intent: BookIntent) -> Optional[str]:
    """Wikibooks（中文标题走 zh，其它走 en）：检索 + 自建 EPUB。"""
    if not _flag("ENABLE_WIKIBOOKS", "true"):
        SearchHealth.record("wikibooks", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query:
        return None
    hosts = ["zh.wikibooks.org"] if has_cjk(query) else ["en.wikibooks.org"]
    reachable_any = False
    for host in hosts:
        title, reachable = _mediawiki_find_page(host, query)
        reachable_any = reachable_any or reachable
        if not reachable:
            continue
        if not title:
            continue
        resolved, html, ok = _mediawiki_parse(host, title, language="zh" if host.startswith("zh.") else "en")
        if not ok or not resolved or not (html or "").strip():
            continue
        if "消歧義" in resolved or "消歧义" in resolved:
            continue
        if not _author_present(intent.author, html):
            continue
        path = _fetch_mediawiki_book(host, resolved, html, "zh" if host.startswith("zh.") else "en", intent)
        if path:
            SearchHealth.record("wikibooks", "ok")
            return path
    SearchHealth.record("wikibooks", "ok" if reachable_any else "error")
    return None


# ========================================================
# 书格（中文古籍/善本扫描 PDF，只读 OpenList 风格接口）
# ========================================================
_SHUGE_BASE = "https://shuge.hanjihebi.com"
_SHUGE_HEADERS = {"User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)"}
_SHUGE_BAD = re.compile(r"续编|續編|补编|補編|图咏|圖詠|图册|圖冊|画册|畫冊|残|殘|缺两卷|存半部")
_SHUGE_FULL = re.compile(r"一百二十回|一百回|全本|全传|全傳|足本|普清")


def _shuge_score(filename: str, title: str) -> int:
    norm_name = normalize_text(filename)
    norm_title = normalize_text(title)
    score = 0
    if norm_title and norm_title in norm_name:
        score += 6
    if _SHUGE_FULL.search(filename):
        score += 2
    if _SHUGE_BAD.search(filename):
        score -= 6
    if "普清" in filename:
        score += 1
    return score


def search_shuge(intent: BookIntent) -> Optional[str]:
    if not _flag("ENABLE_SHUGE", "true"):
        SearchHealth.record("shuge", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or not has_cjk(query):
        SearchHealth.record("shuge", "ok")
        return None
    try:
        resp = http_post_json(
            f"{_SHUGE_BASE}/api/fs/search",
            {"parent": "/", "keywords": query, "scope": 0, "page": 1, "per_page": 20},
            headers=_SHUGE_HEADERS, timeout=20, retries=1,
        )
    except Exception as e:
        print(f"[!] [书格] 检索异常: {e}")
        resp = None
    if not resp or resp.status_code != 200:
        SearchHealth.record("shuge", "error")
        return None
    try:
        payload = resp.json()
        if payload.get("code") != 200:
            SearchHealth.record("shuge", "error")
            return None
        content = (payload.get("data") or {}).get("content") or []
    except Exception:
        SearchHealth.record("shuge", "error")
        return None

    max_mb = _int_env("SHUGE_MAX_DOWNLOAD_MB", 300, 1)
    max_bytes = max_mb * 1024 * 1024
    candidates = []
    for item in content:
        name = str(item.get("name") or "")
        if item.get("is_dir") or not name.lower().endswith(".pdf"):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0 or size > max_bytes:
            continue
        score = _shuge_score(name, query)
        if score < 2:
            continue
        candidates.append((score, size, item))
    if not candidates:
        SearchHealth.record("shuge", "ok")
        return None
    candidates.sort(key=lambda t: (-t[0], t[1]))
    for score, size, item in candidates[:2]:
        path = str(item.get("parent") or "").rstrip("/") + "/" + str(item.get("name") or "")
        try:
            resp2 = http_post_json(
                f"{_SHUGE_BASE}/api/fs/get", {"path": path, "password": ""},
                headers=_SHUGE_HEADERS, timeout=20, retries=0,
            )
            if not resp2 or resp2.status_code != 200:
                continue
            payload2 = resp2.json()
            if payload2.get("code") != 200:
                continue
            raw_url = (payload2.get("data") or {}).get("raw_url")
            if not raw_url:
                continue
            print(f"[*] [书格] 准备下载扫描版 PDF（{size / 1024 / 1024:.0f} MB）: {item.get('name')}")
            out = download_book_file(
                raw_url, base_name=intent.clean_title, allowed_exts=("pdf",),
                timeout=(15, 180), max_mb=max_mb,
            )
            if out:
                SearchHealth.record("shuge", "ok")
                return out
        except Exception as e:
            print(f"[!] [书格] 下载异常: {e}")
            continue
    SearchHealth.record("shuge", "download_failed")
    return None


# ========================================================
# Internet Archive / Open Library（仅取公开可下载的公版文件）
# ========================================================
_IA_HEADERS = {
    "User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)",
    "Accept": "application/json",
}
_IA_LAST = 0.0
_IA_CIRCUIT_UNTIL = 0.0


def _ia_get(url: str, params=None, timeout: float = 30) -> Optional[requests.Response]:
    """带全局节流与 429 熔断的 Internet Archive 请求（该站对自动化访问限流严格）。"""
    global _IA_LAST, _IA_CIRCUIT_UNTIL
    if time.time() < _IA_CIRCUIT_UNTIL:
        return None
    try:
        interval = float(os.getenv("INTERNET_ARCHIVE_MIN_INTERVAL", "3.5"))
    except ValueError:
        interval = 3.5
    wait = interval - (time.time() - _IA_LAST)
    if wait > 0:
        time.sleep(wait)
    resp = http_get(url, params=params, headers=_IA_HEADERS, timeout=timeout, retries=0)
    _IA_LAST = time.time()
    if resp is not None and resp.status_code == 429:
        try:
            cooldown = float(os.getenv("INTERNET_ARCHIVE_COOLDOWN_SECONDS", "900"))
        except ValueError:
            cooldown = 900.0
        _IA_CIRCUIT_UNTIL = time.time() + cooldown
        print(f"[!] [Internet Archive] HTTP 429 限流，暂停该源 {int(cooldown // 60)} 分钟。")
        return None
    return resp


def _ia_try_download(identifier: str, intent: BookIntent) -> Tuple[Optional[str], bool]:
    """返回 (本地文件路径或 None, 是否进行过下载尝试)。"""
    resp = _ia_get(f"https://archive.org/metadata/{identifier}")
    if not resp or resp.status_code != 200:
        return None, False
    try:
        data = resp.json()
    except Exception:
        return None, False
    meta = data.get("metadata") or {}
    restricted = meta.get("access-restricted-item")
    if restricted is True or (isinstance(restricted, str) and restricted.strip().lower() == "true"):
        return None, False
    collection = meta.get("collection")
    if isinstance(collection, str):
        collection = [collection]
    collections = {str(c).lower() for c in (collection or [])}
    if collections & {"inlibrary", "printdisabled", "lending library", "inlibrary_gradealigned"}:
        return None, False
    files = data.get("files") or []
    candidates = []
    for f in files:
        name = str(f.get("name") or "")
        if not name or f.get("private"):
            continue
        low = name.lower()
        fmt = str(f.get("format") or "").lower()
        if low.endswith(".epub") or fmt == "epub":
            candidates.append((0, name))
        elif low.endswith(".pdf") and "encrypted" not in low:
            candidates.append((1, name))
    if not candidates:
        return None, False
    candidates.sort(key=lambda x: x[0])
    tried = False
    for _, name in candidates[:2]:
        tried = True
        url = f"https://archive.org/download/{identifier}/{quote(name)}"
        out = download_book_file(
            url, base_name=intent.clean_title, allowed_exts=("epub", "pdf"),
            timeout=(15, 90),
            max_mb=_int_env("OPEN_SOURCE_MAX_DOWNLOAD_MB", 200, 1),
        )
        if out:
            return out, True
    return None, tried


def search_internet_archive(intent: BookIntent) -> Optional[str]:
    if not _flag("ENABLE_INTERNET_ARCHIVE", "true"):
        SearchHealth.record("internet_archive", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query:
        return None
    if intent.isbn:
        q = f"isbn:({intent.isbn}) AND mediatype:texts"
    else:
        safe = query.replace('"', " ")
        q = f'title:("{safe}") AND mediatype:texts AND -collection:inlibrary'
    params = {
        "q": q, "rows": "10", "page": "1", "output": "json",
        "fl[]": ["identifier", "title", "creator", "language", "access-restricted-item", "collection", "downloads"],
        "sort[]": "downloads desc",
    }
    resp = _ia_get("https://archive.org/advancedsearch.php", params=params, timeout=30)
    if not resp or resp.status_code != 200:
        SearchHealth.record("internet_archive", "error")
        return None
    try:
        docs = (resp.json().get("response") or {}).get("docs") or []
    except Exception:
        SearchHealth.record("internet_archive", "error")
        return None
    scored = []
    for d in docs:
        if str(d.get("access-restricted-item", "")).lower() == "true":
            continue
        ident = d.get("identifier")
        if not ident:
            continue
        title = str(d.get("title") or "")
        if not intent.isbn:
            score = title_similarity(query, title)
            if score < 0.55:
                continue
        else:
            score = 1.0
        colls = d.get("collection")
        if isinstance(colls, str):
            colls = [colls]
        if {str(c).lower() for c in (colls or [])} & {"inlibrary", "printdisabled"}:
            continue
        scored.append((score, str(ident), title))
    scored.sort(key=lambda x: -x[0])
    tried = False
    for score, ident, title in scored[:4]:
        out, attempted = _ia_try_download(ident, intent)
        tried = tried or attempted
        if out:
            SearchHealth.record("internet_archive", "ok")
            return out
    SearchHealth.record("internet_archive", "download_failed" if tried else "ok")
    return None


def search_open_library(intent: BookIntent) -> Optional[str]:
    if not _flag("ENABLE_OPEN_LIBRARY", "true"):
        SearchHealth.record("open_library", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or has_cjk(query):
        SearchHealth.record("open_library", "ok")
        return None
    params = {
        "q": f"{query} {intent.author or ''}".strip(),
        "limit": 10,
        "mode": "everything",
        "fields": "key,title,author_name,ia,ebook_access,has_fulltext,public_scan_b,isbn",
    }
    resp = http_get("https://openlibrary.org/search.json", params=params, timeout=25, retries=1)
    if not resp or resp.status_code != 200:
        SearchHealth.record("open_library", "error")
        return None
    try:
        docs = resp.json().get("docs") or []
    except Exception:
        SearchHealth.record("open_library", "error")
        return None
    scored = []
    for d in docs:
        title = str(d.get("title") or "")
        score = title_similarity(query, title)
        if score < 0.55:
            continue
        access = str(d.get("ebook_access") or "").lower()
        if access and access != "public":
            continue
        if d.get("has_fulltext") is False:
            continue
        ias = d.get("ia") or []
        if not ias:
            continue
        scored.append((score, list(ias)[:3]))
    scored.sort(key=lambda x: -x[0])
    tried = False
    for score, ias in scored[:2]:
        for ident in ias[:2]:
            out, attempted = _ia_try_download(str(ident), intent)
            tried = tried or attempted
            if out:
                SearchHealth.record("open_library", "ok")
                return out
    SearchHealth.record("open_library", "download_failed" if tried else "ok")
    return None


# ========================================================
# Open Textbook Library（开放教材，取 302 直链 PDF）
# ========================================================
_OTL_BASE = "https://open.umn.edu/opentextbooks"
_OTL_HEADERS = {
    "User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)",
    "Accept": "text/html,application/xhtml+xml",
}


def search_open_textbook_library(intent: BookIntent) -> Optional[str]:
    if not _flag("ENABLE_OPEN_TEXTBOOK_LIBRARY", "true"):
        SearchHealth.record("open_textbook_library", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or has_cjk(query):
        SearchHealth.record("open_textbook_library", "ok")
        return None
    resp = http_get(
        f"{_OTL_BASE}/textbooks", params={"q": query, "page": 1},
        headers=_OTL_HEADERS, timeout=30, retries=1,
    )
    if not resp or resp.status_code != 200:
        SearchHealth.record("open_textbook_library", "error")
        return None
    soup = BeautifulSoup(resp.text, "html.parser")
    cands = []
    seen = set()
    result_links = soup.select('h2 a[href*="/opentextbooks/textbooks/"]') + soup.select('a[href*="/opentextbooks/textbooks/"]')
    for a in result_links:
        href = a.get("href") or ""
        if "/textbooks/submit" in href:
            continue
        title_text = a.get_text(" ", strip=True)
        if not title_text or title_text.upper() == "READ MORE":
            continue
        if href in seen:
            continue
        seen.add(href)
        score = title_similarity(query, title_text)
        if score >= 0.55:
            cands.append((score, href))
    cands.sort(key=lambda x: -x[0])
    tried = False
    for score, href in cands[:3]:
        detail_url = href if href.startswith("http") else urljoin(_OTL_BASE + "/", href)
        detail = http_get(detail_url, headers=_OTL_HEADERS, timeout=30, retries=1)
        if not detail or detail.status_code != 200:
            continue
        dsoup = BeautifulSoup(detail.text, "html.parser")
        format_links = []
        for fa in dsoup.select('a[href*="/opentextbooks/formats/"]'):
            label = fa.get_text(" ", strip=True)
            if "PDF" not in label.upper():
                continue
            furl = fa.get("href") or ""
            if not furl.startswith("http"):
                furl = urljoin(_OTL_BASE + "/", furl)
            if furl not in format_links:
                format_links.append(furl)
        for fmt in format_links[:2]:
            rr = http_get(fmt, headers=_OTL_HEADERS, timeout=25, retries=0, allow_redirects=False)
            target = None
            if rr and rr.status_code in (301, 302, 303, 307, 308):
                target = urljoin(fmt, rr.headers.get("location") or "")
            elif rr and rr.status_code == 200 and "pdf" in str(rr.headers.get("content-type", "")).lower():
                target = fmt
            if not target:
                continue
            is_pdf_ct = rr is not None and "pdf" in str(rr.headers.get("content-type", "")).lower()
            if not target.split("?")[0].lower().endswith(".pdf") and not is_pdf_ct:
                continue
            tried = True
            out = download_book_file(
                target, base_name=intent.clean_title, allowed_exts=("pdf",),
                timeout=(15, 150), max_mb=_int_env("OPEN_SOURCE_MAX_DOWNLOAD_MB", 200, 1),
            )
            if out:
                SearchHealth.record("open_textbook_library", "ok")
                return out
    SearchHealth.record("open_textbook_library", "download_failed" if tried else "ok")
    return None


# ========================================================
# OAPEN / DOAB（开放获取学术专著；OpenSearch Atom + OAI-PMH ORE）
# ========================================================
_ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
_OAI_HEADERS = {
    "User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)",
    "Accept": "application/xml,application/atom+xml",
}


def _oapen_search(
    intent: BookIntent, base_url: str, oai_prefix: str,
    source_key: str, flag_name: str, label: str,
) -> Optional[str]:
    if not _flag(flag_name, "true"):
        SearchHealth.record(source_key, "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or has_cjk(query):
        SearchHealth.record(source_key, "ok")
        return None
    resp = http_get(
        f"{base_url}/open-search/discover",
        params={"query": query, "format": "atom"},
        headers=_OAI_HEADERS, timeout=35, retries=1,
    )
    if not resp or resp.status_code != 200:
        SearchHealth.record(source_key, "error")
        return None
    try:
        root = ET.fromstring(resp.content)
    except Exception:
        SearchHealth.record(source_key, "error")
        return None
    entries = []
    for entry in root.findall("a:entry", _ATOM_NS):
        title = " ".join((entry.findtext("a:title", "", _ATOM_NS) or "").split())
        link_el = entry.find("a:link", _ATOM_NS)
        href = link_el.get("href") if link_el is not None else ""
        if not title or not href:
            continue
        score = title_similarity(query, title)
        if score >= 0.6:
            entries.append((score, title, href))
    entries.sort(key=lambda x: -x[0])
    tried = False
    for score, title, href in entries[:2]:
        if "/handle/" not in href:
            continue
        handle_path = href.split("/handle/", 1)[-1]
        ore = http_get(
            f"{base_url}/oai/request",
            params={"verb": "GetRecord", "identifier": f"{oai_prefix}{handle_path}", "metadataPrefix": "ore"},
            headers=_OAI_HEADERS, timeout=40, retries=1,
        )
        if not ore or ore.status_code != 200:
            continue
        text = html_lib.unescape(ore.text)
        urls = []
        for u in re.findall(r"https?://[^\"<>\s]+", text):
            low = u.lower()
            if not re.search(r"\.(pdf|epub)(\?|$)", low):
                continue
            if re.search(r"\.(pdf|epub)\.(jpg|txt|xml|ris|tsv)(\?|$)", low):
                continue
            if u not in urls:
                urls.append(u)
        for u in urls[:2]:
            tried = True
            out = download_book_file(
                u, base_name=intent.clean_title, allowed_exts=("epub", "pdf"),
                timeout=(10, 50), max_mb=_int_env("OPEN_SOURCE_MAX_DOWNLOAD_MB", 200, 1),
            )
            if out:
                SearchHealth.record(source_key, "ok")
                return out
    SearchHealth.record(source_key, "download_failed" if tried else "ok")
    return None


def search_oapen(intent: BookIntent) -> Optional[str]:
    return _oapen_search(
        intent, "https://library.oapen.org", "oai:library.oapen.org:",
        "oapen", "ENABLE_OAPEN", "OAPEN",
    )


def search_doab(intent: BookIntent) -> Optional[str]:
    return _oapen_search(
        intent, "https://directory.doabooks.org", "oai:directory.doabooks.org:",
        "doab", "ENABLE_DOAB", "DOAB",
    )


# ========================================================
# NCBI Bookshelf（生物医学开放参考书，整本 PDF 视书而定）
# ========================================================
def search_ncbi_bookshelf(intent: BookIntent) -> Optional[str]:
    if not _flag("ENABLE_NCBI_BOOKSHELF", "true"):
        SearchHealth.record("ncbi_bookshelf", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or has_cjk(query):
        SearchHealth.record("ncbi_bookshelf", "ok")
        return None
    headers = {"User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)"}
    resp = http_get(
        "https://www.ncbi.nlm.nih.gov/books/", params={"term": query},
        headers=headers, timeout=35, retries=1,
    )
    if not resp or resp.status_code != 200:
        SearchHealth.record("ncbi_bookshelf", "error")
        return None
    if "Checking your browser" in resp.text[:6000] or "reCAPTCHA" in resp.text[:6000]:
        print("[!] [NCBI Bookshelf] 触发人机验证，跳过该源。")
        SearchHealth.record("ncbi_bookshelf", "error")
        return None
    soup = BeautifulSoup(resp.text, "html.parser")
    cands = []
    seen = set()
    for a in soup.select('a[href^="/books/NBK"]'):
        href = a.get("href") or ""
        m = re.match(r"/books/(NBK\d+)/", href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        title = a.get_text(" ", strip=True)
        score = title_similarity(query, title)
        if score >= 0.65:
            cands.append((score, m.group(1)))
    cands.sort(key=lambda x: -x[0])
    for score, nbk in cands[:2]:
        time.sleep(2.0)
        pdf_url = f"https://www.ncbi.nlm.nih.gov/books/{nbk}/pdf/Bookshelf_{nbk}.pdf"
        out = download_book_file(
            pdf_url, base_name=intent.clean_title, allowed_exts=("pdf",),
            timeout=(10, 45), max_mb=_int_env("OPEN_SOURCE_MAX_DOWNLOAD_MB", 200, 1),
        )
        if out:
            SearchHealth.record("ncbi_bookshelf", "ok")
            return out
    SearchHealth.record("ncbi_bookshelf", "ok")
    return None


# ========================================================
# arXiv（学术论文 PDF 源；仅严格标题匹配，不是整本书）
# ========================================================
_ARXIV_LAST = 0.0


def search_arxiv(intent: BookIntent) -> Optional[str]:
    global _ARXIV_LAST
    if not _flag("ENABLE_ARXIV", "true"):
        SearchHealth.record("arxiv", "disabled")
        return None
    query = (intent.base_title or intent.clean_title).strip()
    if not query or has_cjk(query):
        SearchHealth.record("arxiv", "ok")
        return None
    wait = 3.0 - (time.time() - _ARXIV_LAST)
    if wait > 0:
        time.sleep(wait)
    safe = query.replace('"', " ").strip()
    resp = http_get(
        "https://export.arxiv.org/api/query",
        params={"search_query": f'ti:"{safe}"', "start": 0, "max_results": 5, "sortBy": "relevance"},
        headers={"User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)"},
        timeout=25, retries=1,
    )
    _ARXIV_LAST = time.time()
    if not resp or resp.status_code != 200:
        SearchHealth.record("arxiv", "error")
        return None
    try:
        root = ET.fromstring(resp.content)
    except Exception:
        SearchHealth.record("arxiv", "error")
        return None
    cands = []
    for entry in root.findall("a:entry", _ATOM_NS):
        title = " ".join((entry.findtext("a:title", "", _ATOM_NS) or "").split())
        pdf_url = ""
        for link in entry.findall("a:link", _ATOM_NS):
            if link.get("title") == "pdf":
                pdf_url = link.get("href") or ""
                break
        if not title or not pdf_url:
            continue
        score = title_similarity(query, title)
        if score >= 0.85:
            cands.append((score, pdf_url))
    cands.sort(key=lambda x: -x[0])
    for score, pdf_url in cands[:2]:
        out = download_book_file(
            pdf_url, base_name=intent.clean_title, allowed_exts=("pdf",),
            timeout=(10, 45), max_mb=_int_env("OPEN_SOURCE_MAX_DOWNLOAD_MB", 200, 1),
        )
        if out:
            SearchHealth.record("arxiv", "ok")
            return out
    SearchHealth.record("arxiv", "ok")
    return None


# ========================================================
# 9. TapXWorld/ChinaTextbook (中国小学/初中/高中开源官方教材 PDF)
# ========================================================
_CHINA_TEXTBOOK_CACHE = Config.DATA_DIR / "china_textbook_tree.json"
_CHINA_TEXTBOOK_LOCK = threading.Lock()


def _load_china_textbook_tree() -> List[str]:
    """拉取并本地缓存 ChinaTextbook 仓库全量 PDF 文件路径（7 天有效期，防 GitHub API 限流）"""
    with _CHINA_TEXTBOOK_LOCK:
        if _CHINA_TEXTBOOK_CACHE.exists():
            try:
                age = time.time() - _CHINA_TEXTBOOK_CACHE.stat().st_mtime
                if age < 7 * 86400:
                    data = json.loads(_CHINA_TEXTBOOK_CACHE.read_text(encoding="utf-8"))
                    if isinstance(data, list) and data:
                        return data
            except Exception:
                pass

        url = "https://api.github.com/repos/TapXWorld/ChinaTextbook/git/trees/master?recursive=1"
        r = http_get(url, headers=_WIKI_HEADERS, timeout=25)
        if not r or r.status_code != 200:
            SearchHealth.record("china_textbook", "error")
            return []
        try:
            tree = r.json().get("tree", [])
            paths = [
                item["path"]
                for item in tree
                if item.get("type") == "blob"
                and (item["path"].lower().endswith(".pdf") or re.search(r"\.pdf\.\d+$", item["path"].lower()))
            ]
            if paths:
                _CHINA_TEXTBOOK_CACHE.write_text(json.dumps(paths, ensure_ascii=False), encoding="utf-8")
            return paths
        except Exception:
            SearchHealth.record("china_textbook", "error")
            return []


def search_china_textbook(intent: BookIntent) -> Optional[str]:
    """从开源 ChinaTextbook 仓库精准匹配中国小学/初中/高中高清 PDF 教材（自动合并分片）"""
    if not _flag("ENABLE_CHINA_TEXTBOOK", "true"):
        return None

    title = intent.clean_title or intent.title or ""
    if intent.source != "cn_textbook" and not any(k in title for k in ("教科书", "课本", "人教版", "统编版", "教材")):
        return None

    paths = _load_china_textbook_tree()
    if not paths:
        return None

    # 提取学段、学科与关键词进行高精准打分
    stage = ""
    if any(k in title for k in ("高中", "必修", "选择性必修")):
        stage = "高中"
    elif any(k in title for k in ("七年级", "八年级", "九年级", "初中")):
        stage = "初中"
    elif any(k in title for k in ("一年级", "二年级", "三年级", "四年级", "五年级", "六年级", "小学")):
        stage = "小学"

    subjects = ("语文", "数学", "英语", "物理", "化学", "生物", "历史", "地理", "道德与法治", "思想政治", "科学")
    subject = next((s for s in subjects if s in title), "")

    # 切分关键 token（年级、上下册、必修一等）
    tokens = []
    for pat in (
        r"[一二三四五六七八九]年级",
        r"上册|下册",
        r"必修\s*第?[一二三123]册?",
        r"选择性必修\s*第?[一二三123]册?",
        r"分子与细胞|遗传与进化|中外历史纲要",
    ):
        for m in re.findall(pat, title):
            tokens.append(re.sub(r"\s+", "", m))
    # 归一化“必修第一册” <-> “必修一”
    norm_title = re.sub(r"[\s·•（）()《》\-_]", "", title)

    # 将分片文件聚合到基路径（xxx.pdf.1 + xxx.pdf.2 -> xxx.pdf）
    grouped = {}
    for p in paths:
        if stage and not p.startswith(stage + "/"):
            continue
        if subject and subject not in p:
            continue
        base_p = re.sub(r"\.\d+$", "", p)
        grouped.setdefault(base_p, []).append(p)

    best_base = None
    best_parts = None
    best_score = 0
    for base_p, parts in grouped.items():
        fname = os.path.basename(base_p)
        norm_fn = re.sub(r"[\s·•（）()《》\-_]", "", fname.replace(".pdf", ""))
        score = 0
        if "人教" in base_p or "统编" in base_p:
            score += 20
        if "五•四" in base_p or "盲校" in base_p or "培智" in base_p or "聋校" in base_p:
            score -= 40
        for tok in tokens:
            if tok in norm_fn:
                score += 35
            elif tok.startswith("必修"):
                num_map = {"一": "1", "二": "2", "三": "3", "1": "一", "2": "二", "3": "三"}
                alt = tok.replace("第", "").replace("册", "")
                if alt in norm_fn or any(alt.replace(k, v) in norm_fn for k, v in num_map.items()):
                    score += 30
        # 额外相似度加权
        sim = title_similarity(norm_title, norm_fn)
        score += int(sim * 40)

        if score > best_score:
            best_score = score
            best_base = base_p
            best_parts = sorted(parts)

    if not best_base or best_score < 60:
        SearchHealth.record("china_textbook", "empty")
        return None

    target_file = Config.CACHE_DIR / f"{clean_filename(title)}.pdf"
    part_file = Config.CACHE_DIR / f"{clean_filename(title)}.pdf.part"
    raw_prefix = "https://raw.githubusercontent.com/TapXWorld/ChinaTextbook/master/"
    print(f"[*] [ChinaTextbook] 命中教材: {best_base} ({len(best_parts)} 个文件)...")

    try:
        sess = make_session()
        with open(part_file, "wb") as out:
            for idx, rel in enumerate(best_parts):
                dl_url = raw_prefix + quote(rel, safe="/")
                r = sess.get(dl_url, headers=HEADERS, timeout=180, stream=True)
                if r.status_code != 200:
                    part_file.unlink(missing_ok=True)
                    SearchHealth.record("china_textbook", "error")
                    return None
                first = (idx == 0)
                for chunk in r.iter_content(chunk_size=65536):
                    if first:
                        first = False
                        if not chunk.startswith(b"%PDF-"):
                            part_file.unlink(missing_ok=True)
                            return None
                    out.write(chunk)
        if part_file.exists() and part_file.stat().st_size > 10240:
            if target_file.exists():
                target_file.unlink()
            part_file.rename(target_file)
            SearchHealth.record("china_textbook", "ok")
            return str(target_file)
    except Exception as e:
        print(f"[!] [ChinaTextbook] 下载失败: {e}")
        part_file.unlink(missing_ok=True)
        SearchHealth.record("china_textbook", "error")
    return None


# ========================================================
# 10. LibreTexts (美国高校与高中 AP 开放 STEM 教材库，直链 PDF)
# ========================================================
def search_libretexts(intent: BookIntent) -> Optional[str]:
    """通过 LibreTexts Commons API 检索官方免费 STEM 整本 PDF 教材"""
    if not _flag("ENABLE_LIBRETEXTS", "true"):
        return None
    q = (intent.base_title or intent.clean_title or "").strip()
    if not q or has_cjk(q):
        return None

    url = f"https://commons.libretexts.org/api/v1/commons/catalog?search={quote(q)}&limit=8"
    r = http_get(url, headers=_WIKI_HEADERS, timeout=15)
    if not r or r.status_code != 200:
        SearchHealth.record("libretexts", "error")
        return None

    try:
        books = r.json().get("books") or []
    except Exception:
        return None

    best_url = None
    best_sim = 0.0
    for b in books:
        bt = (b.get("title") or "").strip()
        pdf_url = ((b.get("links") or {}).get("pdf") or "").strip()
        if not bt or not pdf_url:
            continue
        if not title_matches(q, bt):
            continue
        sim = title_similarity(q, bt)
        if sim > best_sim:
            best_sim = sim
            best_url = pdf_url

    if not best_url:
        SearchHealth.record("libretexts", "empty")
        return None

    path = download_book_file(best_url, intent.clean_title, ext="pdf", timeout=180)
    SearchHealth.record("libretexts", "ok" if path else "error")
    return path


# ========================================================
# 11. Core Knowledge Foundation (美国 K-8 小学至初中官方免费彩印教材)
# ========================================================
def search_core_knowledge(intent: BookIntent) -> Optional[str]:
    """检索 Core Knowledge Foundation 美国 K-8 免费学生读本 PDF"""
    if not _flag("ENABLE_CORE_KNOWLEDGE", "true"):
        return None
    q = (intent.base_title or intent.clean_title or "").strip()
    if not q or has_cjk(q):
        return None
    if intent.source not in ("us_textbook", "manual") and not any(k in q.lower() for k in ("grade", "core knowledge", "ckhg", "cksci", "ckla")):
        return None

    url = f"https://www.coreknowledge.org/wp-json/wp/v2/search?search={quote(q)}&per_page=6"
    r = http_get(url, headers=HEADERS, timeout=15)
    if not r or r.status_code != 200:
        SearchHealth.record("core_knowledge", "error")
        return None

    try:
        items = r.json() or []
    except Exception:
        return None

    for it in items:
        page_url = it.get("url") or ""
        page_title = html_lib.unescape(it.get("title") or "")
        if "/free-resource/" not in page_url:
            continue
        if not title_matches(q, page_title) and title_similarity(q, page_title) < 0.5:
            continue
        pr = http_get(page_url, headers=HEADERS, timeout=15)
        if not pr or pr.status_code != 200:
            continue
        pdfs = re.findall(r'https://www\.coreknowledge\.org/wp-content/uploads/[^"\']+\.pdf', pr.text)
        # 优先选择 Student Reader (SR) 学生读本
        sr_pdfs = [u for u in pdfs if "_SR" in u or "Student" in u or "Reader" in u]
        chosen = sr_pdfs[0] if sr_pdfs else (pdfs[0] if pdfs else None)
        if chosen:
            path = download_book_file(chosen, intent.clean_title, ext="pdf", timeout=180)
            if path:
                SearchHealth.record("core_knowledge", "ok")
                return path

    SearchHealth.record("core_knowledge", "empty")
    return None


# ========================================================
# 12. OpenAlex OA Books (覆盖 MDPI Books / IntechOpen / SpringerOpen / Zenodo 免费科技专著)
# ========================================================
def search_openalex_oa_books(intent: BookIntent) -> Optional[str]:
    """通过 OpenAlex 官方 API 检索全球开放获取科技/工程整本专著 PDF（含 MDPI / IntechOpen / SpringerOpen）"""
    if not _flag("ENABLE_OPENALEX_OA", "true"):
        return None
    q = (intent.base_title or intent.clean_title or "").strip()
    if not q or has_cjk(q):
        return None

    url = f"https://api.openalex.org/works?search={quote(q)}&filter=type:book,is_oa:true&per-page=8"
    r = http_get(url, headers=_WIKI_HEADERS, timeout=15)
    if not r or r.status_code != 200:
        SearchHealth.record("openalex_oa", "error")
        return None

    try:
        results = r.json().get("results") or []
    except Exception:
        return None

    for w in results:
        wt = (w.get("title") or "").strip()
        if not wt or not title_matches(q, wt):
            continue
        oa = w.get("best_oa_location") or {}
        pdf_url = oa.get("pdf_url") or ""
        if not pdf_url or not pdf_url.lower().endswith(".pdf"):
            continue
        path = download_book_file(pdf_url, intent.clean_title, ext="pdf", timeout=180)
        if path:
            SearchHealth.record("openalex_oa", "ok")
            return path

    SearchHealth.record("openalex_oa", "empty")
    return None


OPEN_SOURCE_FUNCS = [
    ("china_textbook", "ChinaTextbook 中国教材", search_china_textbook),
    ("shuge", "书格", search_shuge),
    ("wikisource", "维基文库", search_wikisource),
    ("wikibooks", "Wikibooks", search_wikibooks),
    ("libretexts", "LibreTexts 开放教材", search_libretexts),
    ("core_knowledge", "Core Knowledge 美国K-8教材", search_core_knowledge),
    ("open_textbook_library", "Open Textbook Library", search_open_textbook_library),
    ("openalex_oa", "OpenAlex (MDPI/IntechOpen/Springer OA)", search_openalex_oa_books),
    ("internet_archive", "Internet Archive", search_internet_archive),
    ("open_library", "Open Library", search_open_library),
    ("oapen", "OAPEN", search_oapen),
    ("doab", "DOAB", search_doab),
    ("ncbi_bookshelf", "NCBI Bookshelf", search_ncbi_bookshelf),
    ("arxiv", "arXiv", search_arxiv),
]


def search_open_sources(intent: BookIntent) -> Tuple[Optional[str], Optional[str]]:
    """依次尝试所有已启用的开放书源，返回 (本地文件路径, 来源标签)。"""
    for key, label, fn in OPEN_SOURCE_FUNCS:
        try:
            path = fn(intent)
        except Exception as e:
            SearchHealth.record(key, "error")
            print(f"[!] [{label}] 检索异常: {e}")
            continue
        if path:
            print(f"[+] [{label}] 命中《{intent.clean_title}》")
            return path, label
    return None, None
