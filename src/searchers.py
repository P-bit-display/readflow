import os
import re
import time
import hashlib
import sqlite3
import subprocess
from typing import Optional, Tuple, Dict
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from src.config import Config
from src.models import BookIntent
from src.http_utils import (
    download_book_file,
    has_cjk,
    http_get,
    normalize_text,
    title_matches,
    title_similarity,
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# Gutenberg 中文目录以繁体标题为主，常见简体书名用静态映射转换后搜索
_SIMPLIFIED_TO_TRADITIONAL_TITLES = {
    "红楼梦": "紅樓夢", "三国演义": "三國志演義", "三国志演义": "三國志演義",
    "西游记": "西遊記", "水浒传": "水滸傳", "聊斋志异": "聊齋志異", "论语": "論語",
    "道德经": "道德經", "呐喊": "吶喊", "山海经": "山海經", "史记": "史記",
    "孙子兵法": "孫子兵法", "庄子": "莊子", "诗经": "詩經", "楚辞": "楚辭",
    "世说新语": "世說新語", "搜神记": "搜神記", "镜花缘": "鏡花緣", "儒林外史": "儒林外史",
    "老残游记": "老殘遊記", "官场现形记": "官場現形記", "二十年目睹之怪现状": "二十年目睹之怪現狀",
    "西厢记": "西廂記", "牡丹亭": "牡丹亭", "桃花扇": "桃花扇", "长生殿": "長生殿",
    "三字经": "三字經", "千字文": "千字文", "百家姓": "百家姓", "唐诗三百首": "唐詩三百首",
    "宋词三百首": "宋詞三百首", "古文观止": "古文觀止", "东周列国志": "東周列國志",
    "封神演义": "封神演義", "隋唐演义": "隋唐演義", "说岳全传": "說岳全傳",
    "七侠五义": "七俠五義", "儿女英雄传": "兒女英雄傳", "济公全传": "濟公全傳",
    "水浒后传": "水滸後傳", "补红楼梦": "補紅樓夢", "故事新编": "故事新編",
}


def _to_traditional_title(title: str) -> str:
    return _SIMPLIFIED_TO_TRADITIONAL_TITLES.get((title or "").strip(), "")

# ========================================================
# 0. 检索渠道健康状态（供策展器区分“真未命中”与“源故障”）
# ========================================================
class SearchHealth:
    """记录最近一次多源检索中各渠道的健康状态。

    curator 在一次归档尝试前调用 reset()，失败后通过 is_degraded() 判断是否
    存在超时/断连等暂时性源故障，避免把源故障误记成“书不存在”。
    只有渠道正常响应但没有命中（ok）才算一次有效失败。
    """

    status: Dict[str, str] = {}
    # 只有这些渠道的故障才说明“可能漏掉了本来存在的书”，需要暂停队列；
    # Anna's Archive / Libgen 为可选兜底源，在本机网络常不可达，不阻塞主队列。
    GATING_SOURCES = {"zlib", "calibre_web"}

    @classmethod
    def reset(cls):
        cls.status = {}

    @classmethod
    def record(cls, source: str, state: str):
        cls.status[source] = state

    @classmethod
    def is_degraded(cls) -> bool:
        return any(
            state == "error" and source in cls.GATING_SOURCES
            for source, state in cls.status.items()
        )

    @classmethod
    def degraded_sources(cls) -> list:
        return sorted(
            s for s, st in cls.status.items()
            if st == "error" and s in cls.GATING_SOURCES
        )

# ========================================================
# 1. Calibre 本地/NAS 藏书库检索
# ========================================================
def search_calibre(intent: BookIntent) -> Optional[str]:
    """优先查重 Calibre 书库 (自适应本地 SQLite / NAS SSH 远程)"""
    if not Config.NAS_CALIBRE_DB:
        return None

    def query_sql(title_query: str):
        safe_title = title_query.replace("'", "''")
        # 严格精确匹配：1. 全字完全匹配 ➔ 2. 副标题与版本前缀匹配
        sql = (
            f"SELECT b.id, b.title, b.path, d.name, d.format "
            f"FROM books b "
            f"LEFT JOIN data d ON b.id = d.book AND UPPER(d.format) = 'EPUB' "
            f"WHERE b.title = '{safe_title}' "
            f"   OR b.title LIKE '{safe_title}:%' "
            f"   OR b.title LIKE '{safe_title}：%' "
            f"   OR b.title LIKE '{safe_title} (%' "
            f"   OR b.title LIKE '{safe_title}（%' "
            f"   OR b.title LIKE '{safe_title}——%' "
            f"   OR b.title LIKE '{safe_title} - %' "
            f"ORDER BY (b.title = '{safe_title}') DESC, (d.format IS NOT NULL) DESC, b.id DESC LIMIT 1;"
        )
        # 远程 NAS 模式
        if Config.NAS_SSH_HOST:
            cmd = ["ssh", "-o", "ConnectTimeout=5", Config.NAS_SSH_HOST, f"sqlite3 -separator '|||' \"{Config.NAS_CALIBRE_DB}\""]
            try:
                res = subprocess.run(cmd, input=sql, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=12)
                line = res.stdout.strip()
                if line:
                    parts = line.split("|||")
                    if len(parts) >= 5 and parts[4].upper() == "EPUB":
                        return parts[1], parts[2], parts[3]
            except Exception:
                pass
            return None

        # 本地 SQLite 模式
        if os.path.exists(Config.NAS_CALIBRE_DB):
            try:
                with sqlite3.connect(Config.NAS_CALIBRE_DB, timeout=5) as conn:
                    cur = conn.cursor()
                    cur.execute(sql)
                    row = cur.fetchone()
                    if row and len(row) >= 5 and row[4] and row[4].upper() == "EPUB":
                        return row[1], row[2], row[3]
            except Exception:
                pass
        return None

    match = query_sql(intent.clean_title) or (query_sql(intent.base_title) if intent.base_title else None)
    if not match:
        return None

    matched_title, rel_path, file_name = match
    epub_rel = f"{rel_path}/{file_name}.epub"

    # 磁盘存在性校验
    if Config.NAS_SSH_HOST:
        nas_path = f"{Config.NAS_CALIBRE_ROOT}/{epub_rel}"
        check = subprocess.run(["ssh", "-o", "ConnectTimeout=5", Config.NAS_SSH_HOST, f"test -s \"{nas_path}\""], timeout=8)
        if check.returncode == 0:
            print(f"[+] [Calibre 查重命中] 《{matched_title}》在私有书库中已收录: {nas_path}")
            return nas_path
    elif Config.NAS_CALIBRE_ROOT:
        local_path = os.path.join(Config.NAS_CALIBRE_ROOT, epub_rel)
        if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
            print(f"[+] [Calibre 查重命中] 《{matched_title}》在本地书库中已收录: {local_path}")
            return local_path

    return None

# ========================================================
# 2. Z-Library 检索 (支持多镜像/备份站点故障自动转移)
# ========================================================
class ZLibEngine:
    session = cffi_requests.Session()
    cookies: Dict[str, str] = {}
    active_domain: Optional[str] = None

    @classmethod
    def get_domains(cls) -> List[str]:
        domains = []
        # 优先主站与高命中镜像（避免单次超时后长期粘滞在低命中率的 z-lib.is）
        preferred = [Config.ZLIB_DOMAIN, "1lib.sk", "z-library.sk"]
        if cls.active_domain and cls.active_domain not in ("z-lib.is", "singlelogin.re"):
            domains.append(cls.active_domain)
        for d in preferred:
            if d and d not in domains:
                domains.append(d)
        for d in Config.ZLIB_BACKUP_DOMAINS:
            if d and d not in domains:
                domains.append(d)
        return domains

    @classmethod
    def _init_cookies(cls):
        if Config.ZLIB_USER_ID and Config.ZLIB_USER_KEY:
            cls.cookies["remix_userid"] = Config.ZLIB_USER_ID
            cls.cookies["remix_userkey"] = Config.ZLIB_USER_KEY

    @classmethod
    def _get_proxies(cls):
        p = Config.HTTP_PROXY
        return {"http": p, "https": p} if p else None

    @classmethod
    def _solve_pow(cls, html: str) -> bool:
        """客户端快速计算 SHA-1 PoW 挑战应答"""
        try:
            m = re.search(r"['\"]([0-9A-Fa-f]{40})['\"]", html) or re.search(r"c\s*=\s*['\"]([0-9A-Fa-f]{30,64})['\"]", html)
            if not m:
                return False
            c = m.group(1)
            n1 = int(c[0], 16)
            t0 = time.time()
            for i in range(10000000):
                h = hashlib.sha1((c + str(i)).encode("utf-8")).digest()
                if h[n1] == 0xb0 and h[n1 + 1] == 0x0b:
                    cls.cookies["c_token"] = c + str(i)
                    cls.cookies["c_time"] = f"{time.time() - t0:.3f}"
                    return True
        except Exception:
            pass
        return False

    @classmethod
    def _get_page(cls, url: str) -> Optional[cffi_requests.Response]:
        cls._init_cookies()
        for _ in range(2):
            try:
                resp = cls.session.get(url, cookies=cls.cookies, proxies=cls._get_proxies(), impersonate="chrome120", timeout=20)
                if resp.status_code == 503 and "Checking your browser" in resp.text:
                    if cls._solve_pow(resp.text):
                        continue
                return resp
            except Exception:
                pass
        return None

def _extract_main_title(text: str) -> str:
    """提取主书名（剥离括号宣传语与副标题），用于严格标题比对"""
    if not text:
        return ""
    # 去掉括号内副标题/作者简介，如 (《小王子》作者...)、（共3册）、【精排】
    s = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", text)
    # 去掉冒号/破折号后的副标题
    s = re.split(r"[:：—–]", s, maxsplit=1)[0]
    # 仅保留中英文与数字
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", s).lower()
    return s


def _normalize_author(text: str) -> str:
    """去除国籍标签与标点，提取核心作者名"""
    if not text:
        return ""
    s = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", text)
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", s).lower()
    return s


def _select_best_zlib_card(cards, intent: BookIntent, allowed_exts: tuple = ("epub",)):
    """从 Z-Library 搜索卡片中严格校验并选出最佳匹配的卡片，过滤蜜罐与无关书"""
    target_main = _extract_main_title(intent.base_title or intent.clean_title)
    target_author = _normalize_author(intent.author or "")
    best_card = None
    best_score = 0

    for c in cards:
        ext = (c.get("extension") or "").lower()
        if ext not in allowed_exts:
            continue

        title_el = c.find("div", {"slot": "title"})
        author_el = c.find("div", {"slot": "author"})
        raw_title = (title_el.get_text(strip=True) if title_el else (c.get("title") or "")).strip()
        raw_author = (author_el.get_text(strip=True) if author_el else "").strip()

        if not raw_title:
            continue
        # 过滤 Z-Lib 无结果蜜罐占位卡片（书名与作者完全相同）
        if raw_author and raw_title.lower() == raw_author.lower():
            continue

        card_main = _extract_main_title(raw_title)
        if not card_main or not target_main:
            continue

        score = 0
        if card_main == target_main:
            score = 100
        elif card_main.startswith(target_main) and len(card_main) <= len(target_main) + 6:
            score = 75
        elif len(card_main) >= 2 and target_main.startswith(card_main):
            score = 65
        else:
            # 主标题不匹配（即使副标题里提到了也不采纳）
            continue

        # 作者加分校验
        if target_author and raw_author:
            card_author = _normalize_author(raw_author)
            if card_author and (target_author in card_author or card_author in target_author):
                score += 30
            else:
                # 英文姓氏匹配（如 Jane Austen -> austen）
                parts = [p.lower() for p in re.findall(r"[A-Za-z]{3,}", intent.author or "")]
                if parts and any(p in card_author for p in parts):
                    score += 20

        if score > best_score:
            best_score = score
            best_card = c

    return best_card if best_score >= 65 else None


def search_zlib(intent: BookIntent, allow_pdf: bool = False) -> Optional[str]:
    """通过 Z-Library 检索并校验下载 EPUB（专业书/教材支持放宽至 PDF，支持多备份站点自动切换）"""
    if not Config.ZLIB_USER_ID or not Config.ZLIB_USER_KEY:
        SearchHealth.record("zlib", "disabled")
        return None

    queries = [intent.isbn] if intent.isbn else []
    if intent.base_title:
        if intent.author:
            queries.append(f"{intent.base_title} {intent.author}".strip())
        queries.append(intent.base_title)
    if intent.clean_title not in queries:
        queries.append(intent.clean_title)

    ext_query = "extensions%5B0%5D=epub&extensions%5B1%5D=pdf" if allow_pdf else "extensions%5B0%5D=epub"
    allowed_exts = ("epub", "pdf") if allow_pdf else ("epub",)

    domains = ZLibEngine.get_domains()
    reachable = False
    download_failed = False
    for domain_name in domains:
        domain = f"https://{domain_name}"
        selected_card = None
        domain_failed = False
        domain_ok = False
        for q in queries:
            search_url = f"{domain}/s/{cffi_requests.utils.quote(q)}?{ext_query}"
            print(f"[*] [Z-Lib ({domain_name})] 正在检索: {q} ...")
            try:
                resp = ZLibEngine._get_page(search_url)
                if resp and resp.status_code == 200:
                    domain_ok = True
                    reachable = True
                    ZLibEngine.active_domain = domain_name
                    soup = BeautifulSoup(resp.text, "html.parser")
                    cards = soup.select("z-bookcard")
                    selected_card = _select_best_zlib_card(cards, intent, allowed_exts=allowed_exts)
                    if selected_card:
                        title_el = selected_card.find("div", {"slot": "title"})
                        matched_t = title_el.get_text(strip=True) if title_el else selected_card.get("href")
                        print(f"[+] [Z-Lib ({domain_name})] 精准命中: {matched_t} ({selected_card.get('extension', 'epub')})")
                        break
                elif not resp or resp.status_code in (403, 429, 502, 503, 504):
                    code = resp.status_code if resp else "TIMEOUT"
                    print(f"[!] [Z-Lib] 站点 {domain_name} 响应异常 ({code})，切换至备份站点...")
                    domain_failed = True
                    break
            except Exception as e:
                print(f"[!] [Z-Lib] 站点 {domain_name} 连接异常: {e}，切换至备份站点...")
                domain_failed = True
                break

        if domain_failed:
            continue
        if domain_ok and not selected_card:
            # 站点正常响应但无精准匹配，避免在同库镜像上重复空跑
            break
        if not selected_card:
            continue

        selected_ext = (selected_card.get("extension") or "epub").lower()
        if selected_ext not in ("epub", "pdf"):
            selected_ext = "epub"
        selected_href = selected_card.get("href")
        detail_url = f"{domain}{selected_href}"
        detail_resp = ZLibEngine._get_page(detail_url)
        if not detail_resp or detail_resp.status_code != 200:
            download_failed = True
            continue

        soup = BeautifulSoup(detail_resp.text, "html.parser")
        dl_btn = soup.select_one("a.addDownloadedBook") or soup.select_one('a[href*="/dl/"]')
        if not dl_btn:
            download_failed = True
            continue

        dl_path = dl_btn.get("href")
        dl_url = f"{domain}{dl_path}" if dl_path.startswith("/") else dl_path

        local_file = Config.CACHE_DIR / f"{intent.clean_title}.{selected_ext}"
        part_file = Config.CACHE_DIR / f"{intent.clean_title}.{selected_ext}.part"

        try:
            r = ZLibEngine.session.get(
                dl_url,
                cookies=ZLibEngine.cookies,
                proxies=ZLibEngine._get_proxies(),
                impersonate="chrome120",
                timeout=(45, 240)
            )
            if r.status_code != 200 or not r.content:
                download_failed = True
                continue
            valid_magic = r.content.startswith(b"%PDF-") if selected_ext == "pdf" else r.content.startswith(b"PK\x03\x04")
            if not valid_magic:
                continue

            if len(r.content) > 1024:
                with open(part_file, "wb") as f:
                    f.write(r.content)
                if local_file.exists():
                    local_file.unlink()
                part_file.rename(local_file)
                print(f"[+] [Z-Lib ({domain_name})] 下载成功并落盘: {local_file}")
                SearchHealth.record("zlib", "ok")
                return str(local_file)
        except Exception as e:
            print(f"[!] [Z-Lib ({domain_name})] 下载中断: {e}")
            if part_file.exists():
                part_file.unlink()
            download_failed = True
            continue

    if not reachable:
        # 所有镜像都无法打开检索页：属于源故障，不计入书的失败次数
        SearchHealth.record("zlib", "error")
    elif download_failed:
        # 检索页可达但某本命中后下载失败：单本问题，不暂停整条队列
        SearchHealth.record("zlib", "download_failed")
    else:
        SearchHealth.record("zlib", "ok")
    return None

# ========================================================
# 3. Standard Ebooks (公版经典高品质排版)
# ========================================================
def search_standard_ebooks(intent: BookIntent) -> Optional[str]:
    """通过 Standard Ebooks 检索公版高品质制作电子书"""
    if not Config.ENABLE_STANDARD_EBOOKS:
        return None

    q = intent.base_title or intent.clean_title
    if not any(ord(c) < 128 for c in q):
        return None

    proxy = Config.HTTP_PROXY
    proxies = {"http": proxy, "https": proxy} if proxy else None
    search_url = f"https://standardebooks.org/ebooks?query={requests.utils.quote(q)}"

    print(f"[*] [Standard Ebooks] 正在检索: {q} ...")
    try:
        resp = requests.get(search_url, headers=HEADERS, proxies=proxies, timeout=12)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            book_links = soup.select("a[property='schema:url']")
            if book_links:
                detail_path = book_links[0].get("href")
                detail_url = f"https://standardebooks.org{detail_path}" if detail_path.startswith("/") else detail_path
                d_resp = requests.get(detail_url, headers=HEADERS, proxies=proxies, timeout=12)
                if d_resp.status_code == 200:
                    d_soup = BeautifulSoup(d_resp.text, "html.parser")
                    epub_a = d_soup.select_one("a[href$='.epub']")
                    if epub_a:
                        epub_href = epub_a.get("href")
                        dl_url = f"https://standardebooks.org{epub_href}" if epub_href.startswith("/") else epub_href
                        if "source=download" not in dl_url:
                            dl_url += ("&" if "?" in dl_url else "?") + "source=download"
                        target_file = Config.CACHE_DIR / f"{intent.clean_title}.epub"
                        r = requests.get(dl_url, headers=HEADERS, proxies=proxies, timeout=60)
                        if r.status_code == 200 and r.content and r.content.startswith(b"PK\x03\x04") and len(r.content) > 1024:
                            with open(target_file, "wb") as f:
                                f.write(r.content)
                            print(f"[+] [Standard Ebooks] 下载成功: {target_file}")
                            return str(target_file)
    except Exception:
        pass
    return None

# ========================================================
# 4. Project Gutenberg (古腾堡世界名著计划)
# ========================================================
def search_gutenberg(intent: BookIntent) -> Optional[str]:
    """通过 Project Gutenberg 古腾堡计划检索公版世界名著"""
    if not Config.ENABLE_GUTENBERG:
        return None

    q = intent.base_title or intent.clean_title
    if not q.strip():
        return None

    queries = [q]
    if has_cjk(q):
        trad = _to_traditional_title(q)
        if trad and trad != q:
            queries.append(trad)
    print(f"[*] [Project Gutenberg] 正在检索: {q} ...")
    try:
        candidates = []
        for query in queries:
            resp = http_get(
                "https://www.gutenberg.org/ebooks/search/",
                params={"query": query},
                timeout=20,
                retries=1,
            )
            if not resp or resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            for li in soup.select("li.booklink"):
                a = li.select_one("a.link")
                if not a or not a.get("href"):
                    continue
                m = re.search(r"/ebooks/(\d+)", a["href"])
                if not m:
                    continue
                title_el = li.select_one(".title")
                cand_title = title_el.get_text(" ", strip=True) if title_el else a.get_text(" ", strip=True)
                title_clean = re.sub(
                    r"\s*\((?:Chinese|English|French|German|Spanish|Italian|Portuguese|Dutch|Finnish|Latin)\)\s*$",
                    "", cand_title,
                ).strip()
                score = title_similarity(query, title_clean)
                if has_cjk(query) and len(normalize_text(title_clean)) == len(normalize_text(query)):
                    # 繁体/简体字形不同，长度一致时放宽匹配
                    score = max(score, 0.8)
                if score < 0.7:
                    continue
                candidates.append((score, int(m.group(1)), title_clean))
            if candidates:
                break
        candidates.sort(key=lambda x: -x[0])
        for score, book_id, cand_title in candidates[:3]:
            for ext in (f"{book_id}.epub3.images", f"{book_id}.epub.images", f"{book_id}.epub.noimages"):
                dl_url = f"https://www.gutenberg.org/ebooks/{ext}"
                path = download_book_file(
                    dl_url, base_name=intent.clean_title, allowed_exts=("epub",), timeout=(15, 90)
                )
                if path:
                    print(f"[+] [Project Gutenberg] 下载成功: {path}")
                    return path
    except Exception as e:
        print(f"[!] [Project Gutenberg] 检索异常: {e}")
    return None

# ========================================================
# 5. Anna's Archive (安娜档案多镜像聚合搜索)
# ========================================================
def search_annas(intent: BookIntent) -> Optional[str]:
    if not Config.ENABLE_ANNAS_ARCHIVE:
        SearchHealth.record("annas", "disabled")
        return None

    proxy = Config.HTTP_PROXY
    proxies = {"http": proxy, "https": proxy} if proxy else None
    query = intent.isbn or intent.clean_title
    mirrors = ["https://annas-archive.org", "https://annas-archive.li", "https://annas-archive.se", "https://annas-archive.pm"]
    reachable = False
    download_failed = False

    for base_url in mirrors:
        search_url = f"{base_url}/search?q={requests.utils.quote(query)}&ext=epub"
        print(f"[*] [Anna's Archive ({base_url})] 正在检索: {query} ...")
        try:
            resp = requests.get(search_url, headers=HEADERS, proxies=proxies, timeout=15)
            if resp.status_code == 200:
                reachable = True
                soup = BeautifulSoup(resp.text, "html.parser")
                links = soup.select("a[href^='/md5/']")
                if links:
                    detail_url = base_url + links[0]["href"]
                    d_resp = requests.get(detail_url, headers=HEADERS, proxies=proxies, timeout=15)
                    if d_resp.status_code == 200:
                        d_soup = BeautifulSoup(d_resp.text, "html.parser")
                        dl_links = d_soup.select("a[href*='/slow_download/'], a[href*='download']")
                        if dl_links:
                            dl = dl_links[0]["href"]
                            dl_url = dl if dl.startswith("http") else base_url + dl
                            target_file = Config.CACHE_DIR / f"{intent.clean_title}.epub"
                            with requests.get(dl_url, headers=HEADERS, proxies=proxies, timeout=60, stream=True) as r:
                                if r.status_code == 200:
                                    first = True
                                    with open(target_file, "wb") as f:
                                        for c in r.iter_content(32768):
                                            if first:
                                                first = False
                                                if not c.startswith(b"PK\x03\x04"):
                                                    break
                                            f.write(c)
                                    if target_file.exists() and target_file.stat().st_size > 1024:
                                        print(f"[+] [Anna's Archive] 下载成功: {target_file}")
                                        SearchHealth.record("annas", "ok")
                                        return str(target_file)
                                download_failed = True
                    else:
                        download_failed = True
        except Exception:
            download_failed = True
            continue
    SearchHealth.record("annas", "ok" if (reachable and not download_failed) else "error")
    return None

# ========================================================
# 6. Library Genesis (Libgen 学术/外文多镜像兜底)
# ========================================================
def search_libgen(intent: BookIntent) -> Optional[str]:
    if not Config.ENABLE_LIBGEN:
        SearchHealth.record("libgen", "disabled")
        return None

    proxy = Config.HTTP_PROXY
    proxies = {"http": proxy, "https": proxy} if proxy else None
    query = intent.isbn or intent.clean_title
    mirrors = ["https://libgen.is", "https://libgen.rs", "https://libgen.st", "https://libgen.li"]
    reachable = False
    download_failed = False

    print(f"[*] [Libgen] 正在检索: {query} ...")
    for mirror in mirrors:
        try:
            url = f"{mirror}/search.php?req={requests.utils.quote(query)}&res=25&column=def"
            resp = requests.get(url, headers=HEADERS, proxies=proxies, timeout=12)
            if resp.status_code == 200:
                reachable = True
                soup = BeautifulSoup(resp.text, "html.parser")
                table = soup.find("table", {"class": "c"})
                if table:
                    for row in table.find_all("tr")[1:]:
                        cols = row.find_all("td")
                        if len(cols) > 8 and cols[8].text.strip().lower() == "epub":
                            a_tag = cols[9].find("a")
                            if a_tag:
                                gw_resp = requests.get(a_tag["href"], headers=HEADERS, proxies=proxies, timeout=12)
                                if gw_resp.status_code == 200:
                                    gw_soup = BeautifulSoup(gw_resp.text, "html.parser")
                                    dl_a = gw_soup.find("h2").find("a") if gw_soup.find("h2") else None
                                    if dl_a:
                                        target_file = Config.CACHE_DIR / f"{intent.clean_title}.epub"
                                        with requests.get(dl_a["href"], headers=HEADERS, proxies=proxies, timeout=60, stream=True) as r:
                                            with open(target_file, "wb") as f:
                                                for c in r.iter_content(32768):
                                                    f.write(c)
                                        if target_file.exists() and target_file.stat().st_size > 1024:
                                            print(f"[+] [Libgen] 下载成功: {target_file}")
                                            SearchHealth.record("libgen", "ok")
                                            return str(target_file)
                                        download_failed = True
                                else:
                                    download_failed = True
        except Exception:
            download_failed = True
            continue
    SearchHealth.record("libgen", "ok" if (reachable and not download_failed) else "error")
    return None

# ========================================================
# 7. 级联责任链 (瀑布流执行入口)
# ========================================================
def cascade_search(intent: BookIntent) -> Tuple[Optional[str], Optional[str]]:
    """
    全源瀑布流执行链：
    Priority 0: Calibre 藏书库查重 (0ms 搬运)
    Priority 1: Z-Library (多镜像故障自动转移 + 50ms PoW)
    Priority 2: Standard Ebooks (高品质制作公版经典)
    Priority 3: Project Gutenberg (古腾堡世界名著计划)
    Priority 4: Anna's Archive (安娜档案多镜像聚合)
    Priority 5: Library Genesis (创世纪学术外文图书馆)
    """
    # 元数据增强：补全 ISBN（失败不阻塞）
    try:
        from src.metadata import enrich_isbn
        enrich_isbn(intent)
    except Exception:
        pass

    # 0. Calibre 私有库查重
    if res := search_calibre(intent):
        return res, "Calibre Library"

    # 0.5 私有电子书 PT（聆音 Soulvoice + Transmission 自动下载保种，不占 Z-Lib 配额）
    try:
        from src.pt_source import search_soulvoice_pt
        if res := search_soulvoice_pt(intent, allow_pdf=False):
            return res, "聆音 PT"
    except Exception as e:
        print(f"[!] [聆音 PT] 检索异常: {e}")

    # 1. Z-Lib 主站与备份镜像
    if res := search_zlib(intent):
        domain = ZLibEngine.active_domain or "Z-Library"
        return res, f"Z-Library ({domain})"

    # 2. Standard Ebooks 公版经典
    if res := search_standard_ebooks(intent):
        return res, "Standard Ebooks"

    # 3. Project Gutenberg 古腾堡
    if res := search_gutenberg(intent):
        return res, "Project Gutenberg"

    # 4. 开放获取书源（维基文库/Wikibooks/书格/Internet Archive/Open Library/开放教材等）
    try:
        from src.open_sources import search_open_sources
        res, source_label = search_open_sources(intent)
        if res:
            return res, source_label or "Open Sources"
    except Exception as e:
        print(f"[!] [Open Sources] 检索异常: {e}")

    # 5. Anna's Archive
    if res := search_annas(intent):
        return res, "Anna's Archive"

    # 6. Libgen
    if res := search_libgen(intent):
        return res, "Library Genesis"

    return None, None
