"""通用 HTTP 工具：直连/代理双通道、流式下载与文件魔数校验、标题匹配。"""

import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

import requests

from src.config import Config

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def _proxy_routes(prefer_proxy: bool = False) -> List[Optional[dict]]:
    """返回按优先级排列的代理路由列表。None 表示直连（忽略系统代理环境变量）。"""
    proxy = (Config.HTTP_PROXY or "").strip()
    if not proxy:
        return [None]
    proxy_map = {"http": proxy, "https": proxy}
    return [proxy_map, None] if prefer_proxy else [None, proxy_map]


def make_session() -> requests.Session:
    sess = requests.Session()
    sess.trust_env = False  # 只使用显式配置的代理，避免环境代理干扰
    return sess


def http_get(
    url: str,
    *,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: float = 15,
    prefer_proxy: bool = False,
    session: Optional[requests.Session] = None,
    retries: int = 1,
    allow_redirects: bool = True,
) -> Optional[requests.Response]:
    """GET 请求，自动在直连/代理之间回退；返回首个 2xx/3xx 响应，否则返回最后一个响应或 None。"""
    sess = session or make_session()
    hdrs = {**HEADERS, **(headers or {})}
    last_response = None
    for proxies in _proxy_routes(prefer_proxy):
        for attempt in range(max(0, retries) + 1):
            try:
                resp = sess.get(
                    url, params=params, headers=hdrs, proxies=proxies,
                    timeout=timeout, allow_redirects=allow_redirects,
                )
                if 200 <= resp.status_code < 400:
                    return resp
                last_response = resp
                if resp.status_code == 429 and attempt < retries:
                    try:
                        wait = float(resp.headers.get("retry-after", "2"))
                    except (TypeError, ValueError):
                        wait = 2.0
                    time.sleep(min(max(wait, 1.0), 15.0))
                    continue
                break
            except Exception:
                break
    return last_response


def http_post_json(
    url: str,
    payload: dict,
    *,
    headers: Optional[dict] = None,
    timeout: float = 20,
    prefer_proxy: bool = False,
    session: Optional[requests.Session] = None,
    retries: int = 0,
) -> Optional[requests.Response]:
    """POST JSON 请求，自动在直连/代理之间回退。"""
    sess = session or make_session()
    hdrs = {**HEADERS, "Content-Type": "application/json", "Accept": "application/json", **(headers or {})}
    last_response = None
    for proxies in _proxy_routes(prefer_proxy):
        for attempt in range(max(0, retries) + 1):
            try:
                resp = sess.post(url, json=payload, headers=hdrs, proxies=proxies, timeout=timeout)
                if 200 <= resp.status_code < 400:
                    return resp
                last_response = resp
                if resp.status_code == 429 and attempt < retries:
                    try:
                        wait = float(resp.headers.get("retry-after", "2"))
                    except (TypeError, ValueError):
                        wait = 2.0
                    time.sleep(min(max(wait, 1.0), 15.0))
                    continue
                break
            except Exception:
                break
    return last_response


def _detect_extension(url: str, content_type: str, allowed: Iterable[str]) -> Optional[str]:
    allowed = tuple(a.lower() for a in allowed)
    path = url.split("?", 1)[0].lower()
    for ext in allowed:
        if path.endswith(f".{ext}"):
            return ext
    ctype = (content_type or "").lower()
    if "epub" in ctype and "epub" in allowed:
        return "epub"
    if "pdf" in ctype and "pdf" in allowed:
        return "pdf"
    return None


def _magic_ok(path: Path, ext: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(8)
        if ext == "pdf":
            return head.startswith(b"%PDF-")
        if ext == "epub":
            return head.startswith(b"PK\x03\x04")
    except Exception:
        return False
    return False


def download_book_file(
    url: str,
    base_name: str,
    *,
    allowed_exts: Iterable[str] = ("epub", "pdf"),
    headers: Optional[dict] = None,
    timeout: Tuple[float, float] = (15, 90),
    prefer_proxy: bool = False,
    max_mb: Optional[int] = None,
    min_bytes: int = 2048,
) -> Optional[str]:
    """流式下载书籍文件到缓存目录并校验魔数；失败时清理临时文件并返回 None。"""
    allowed = tuple(e.lower() for e in allowed_exts)
    if max_mb is None:
        try:
            max_mb = int(os.getenv("OPEN_SOURCE_MAX_DOWNLOAD_MB", "200"))
        except ValueError:
            max_mb = 200
    max_bytes = max(1, max_mb) * 1024 * 1024

    sess = make_session()
    hdrs = {**HEADERS, **(headers or {})}
    for proxies in _proxy_routes(prefer_proxy):
        try:
            with sess.get(url, headers=hdrs, proxies=proxies, timeout=timeout, stream=True) as r:
                if r.status_code != 200:
                    continue
                ext = _detect_extension(url, r.headers.get("content-type", ""), allowed)
                # 有些站点（如 archive.org 下载重定向）不给后缀，按响应头判断失败后再尝试流内容
                tmp = Config.CACHE_DIR / f".rf_download_{os.getpid()}_{abs(hash(url)) & 0xFFFFFFFF}.part"
                written = 0
                first = b""
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        if not first:
                            first = chunk[:8]
                        f.write(chunk)
                        written += len(chunk)
                        if written > max_bytes:
                            break
                if written > max_bytes:
                    tmp.unlink(missing_ok=True)
                    continue
                if ext is None:
                    if first.startswith(b"%PDF-"):
                        ext = "pdf"
                    elif first.startswith(b"PK\x03\x04"):
                        ext = "epub"
                if ext is None or written < min_bytes or not _magic_ok(tmp, ext):
                    tmp.unlink(missing_ok=True)
                    continue
                safe = "".join(c if c not in r'\/:*?"<>|' else "_" for c in base_name).strip() or "book"
                target = Config.CACHE_DIR / f"{safe}.{ext}"
                if target.exists():
                    target.unlink()
                tmp.rename(target)
                print(f"[+] [{os.path.basename(url.split('?')[0]) or '下载'}] 下载成功并落盘: {target}")
                return str(target)
        except Exception:
            continue
    return None


def normalize_text(text: Optional[str]) -> str:
    """归一化文本用于书名/作者匹配：去括号副标题、标点、空白，转小写。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    s = re.sub(r"[\(（\[【《][^\)）\]】》]*[\)）\]】》]", "", s)
    s = re.split(r"[:：—–\-]", s, maxsplit=1)[0]
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", s).lower()
    return s


def title_similarity(query: str, candidate: str) -> float:
    """0~1 的书名匹配度：完全相等 1.0，包含关系 0.85，否则按字符二元组 Dice 系数。"""
    a = normalize_text(query)
    b = normalize_text(candidate)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 3 and len(b) >= 3 and (a in b or b in a):
        return 0.85
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ga = {a[i : i + 2] for i in range(len(a) - 1)}
    gb = {b[i : i + 2] for i in range(len(b) - 1)}
    return 2 * len(ga & gb) / (len(ga) + len(gb))


def title_matches(query: str, candidate: str, threshold: float = 0.55) -> bool:
    return title_similarity(query, candidate) >= threshold


def has_cjk(text: Optional[str]) -> bool:
    return bool(text) and bool(re.search(r"[\u4e00-\u9fff]", str(text)))


def clean_filename(name: str) -> str:
    return "".join(c if c not in r'\/:*?"<>|' else "_" for c in name).strip() or "book"
