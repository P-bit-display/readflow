"""
pt_source.py
------------
私有追踪器 (PT / NexusPHP) 电子书检索引擎 + 群晖 Transmission RPC 自动下载保种联动。

核心设计原则：
1. 严格遵循 PT 保种礼仪：种子交由 Transmission 下载完成后保留原文件持续做种，绝不删种/删文件（防 H&R）。
2. 仅检索电子书专属分类（如聆音 special.php?cat=500），过滤死种与超大非图书文件。
3. 精准主标题匹配，优先选择 EPUB 格式（专业书/教材支持 PDF），再通过 SSH 从 NAS 拉取副本供 Calibre-Web 入库。
"""

import base64
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

from src.config import Config
from src.http_utils import clean_filename, title_matches, title_similarity
from src.models import BookIntent


def _parse_size_mb(size_str: str) -> float:
    """将 '7.28 MB' / '954.32 KB' / '1.20 GB' 转换为 MB"""
    m = re.search(r"([\d.]+)\s*(KB|MB|GB|TB|B)", size_str, re.I)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "KB":
        return val / 1024.0
    if unit == "MB":
        return val
    if unit == "GB":
        return val * 1024.0
    if unit == "TB":
        return val * 1024.0 * 1024.0
    return val / (1024.0 * 1024.0)


class TransmissionClient:
    """轻量级 Transmission JSON-RPC 客户端"""

    def __init__(self, rpc_url: str, user: str = "", password: str = ""):
        self.rpc_url = rpc_url.strip()
        self.auth = (user, password) if user else None
        self.session = requests.Session()
        self.session.trust_env = False  # 内网直连 NAS 不走代理
        self.session_id = ""

    def call(self, method: str, arguments: Optional[Dict] = None, timeout: int = 20) -> Dict:
        payload = {"method": method, "arguments": arguments or {}}
        headers = {"X-Transmission-Session-Id": self.session_id} if self.session_id else {}
        r = self.session.post(self.rpc_url, json=payload, auth=self.auth, headers=headers, timeout=timeout)
        if r.status_code == 409:
            self.session_id = r.headers.get("X-Transmission-Session-Id", "")
            headers["X-Transmission-Session-Id"] = self.session_id
            r = self.session.post(self.rpc_url, json=payload, auth=self.auth, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def add_torrent_bytes(self, torrent_bytes: bytes, download_dir: str) -> Optional[int]:
        b64 = base64.b64encode(torrent_bytes).decode("ascii")
        res = self.call("torrent-add", {"metainfo": b64, "download-dir": download_dir})
        args = res.get("arguments") or {}
        added = args.get("torrent-added") or args.get("torrent-duplicate")
        if added and "id" in added:
            return int(added["id"])
        return None

    def wait_for_completion(self, torrent_id: int, timeout_seconds: int = 120) -> Optional[Dict]:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            res = self.call(
                "torrent-get",
                {
                    "ids": [torrent_id],
                    "fields": ["id", "hashString", "name", "percentDone", "status", "downloadDir", "files", "errorString"],
                },
            )
            torrents = (res.get("arguments") or {}).get("torrents") or []
            if not torrents:
                return None
            t = torrents[0]
            if t.get("errorString"):
                print(f"[!] [Transmission] 种子报错: {t['errorString']}")
            if float(t.get("percentDone", 0)) >= 1.0:
                return t
            time.sleep(2.5)
        return None


def _get_soulvoice_config() -> Tuple[str, str, str]:
    base_url = (os.getenv("SOULVOICE_URL", "") or getattr(Config, "SOULVOICE_URL", "")).strip().rstrip("/")
    cookie = (os.getenv("SOULVOICE_COOKIE", "") or getattr(Config, "SOULVOICE_COOKIE", "")).strip()
    ua = (os.getenv("SOULVOICE_UA", "") or getattr(Config, "SOULVOICE_UA", "")).strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    return base_url, cookie, ua


def _get_transmission_config() -> Tuple[str, str, str, str, str]:
    rpc_url = (os.getenv("TRANSMISSION_URL", "") or getattr(Config, "TRANSMISSION_URL", "")).strip()
    user = (os.getenv("TRANSMISSION_USER", "") or getattr(Config, "TRANSMISSION_USER", "")).strip()
    pwd = (os.getenv("TRANSMISSION_PASS", "") or getattr(Config, "TRANSMISSION_PASS", "")).strip()
    dl_dir = (os.getenv("TRANSMISSION_BOOK_DIR", "") or getattr(Config, "TRANSMISSION_BOOK_DIR", "")).strip() or "/downloads/readflow_books"
    host_dir = (os.getenv("TRANSMISSION_HOST_BOOK_DIR", "") or getattr(Config, "TRANSMISSION_HOST_BOOK_DIR", "")).strip() or "/volume1/video/downloads/readflow_books"
    return rpc_url, user, pwd, dl_dir, host_dir


def search_soulvoice_candidates(query: str, max_size_mb: float = 250.0) -> List[Dict]:
    """在聆音 Club 电子书专区 (special.php?cat=500) 检索活种候选列表"""
    base_url, cookie, ua = _get_soulvoice_config()
    if not (base_url and cookie):
        return []

    sess = requests.Session()
    sess.trust_env = False  # 国内直连聆音 PT
    headers = {"User-Agent": ua, "Cookie": cookie}
    search_url = f"{base_url}/special.php?cat=500&search={quote(query)}&search_area=0"

    try:
        r = sess.get(search_url, headers=headers, timeout=15)
        if r.status_code != 200 or "login.php" in r.url:
            print(f"[!] [聆音 PT] 检索失败或 Cookie 失效 (HTTP {r.status_code})")
            return []

        soup = BeautifulSoup(r.text, "html.parser")
        candidates = []
        for tr in soup.select("table.torrents > tr")[1:]:
            tn = tr.select_one("table.torrentname")
            if not tn:
                continue
            a = tn.select_one('a[href*="details.php?id="]')
            dl_a = tr.select_one('a[href*="download.php?id="]')
            if not a or not dl_a:
                continue

            title = (a.get("title") or a.get_text(strip=True)).strip()
            full_text = tn.get_text(" ", strip=True)
            cols = [td.get_text(" ", strip=True) for td in tr.select("td.rowfollow")]
            size_str = cols[4] if len(cols) > 4 else ""
            size_mb = _parse_size_mb(size_str)
            try:
                seeders = int(re.sub(r"[^\d]", "", cols[5])) if len(cols) > 5 else 0
            except ValueError:
                seeders = 0

            if seeders < 1 or (size_mb > max_size_mb > 0):
                continue

            is_free = bool(tr.select_one("img.pro_free, img.pro_free2up, .free"))
            upper_txt = full_text.upper()
            has_epub = "EPUB" in upper_txt
            has_pdf = "PDF" in upper_txt
            has_azw3 = "AZW3" in upper_txt or "MOBI" in upper_txt

            candidates.append({
                "title": title,
                "full_text": full_text,
                "dl_url": urljoin(base_url + "/", dl_a.get("href")),
                "size_mb": round(size_mb, 2),
                "seeders": seeders,
                "is_free": is_free,
                "has_epub": has_epub,
                "has_pdf": has_pdf,
                "has_azw3": has_azw3,
            })
        return candidates
    except Exception as e:
        print(f"[!] [聆音 PT] 检索异常: {e}")
        return []


def download_soulvoice_torrent_files(dl_url: str, allowed_exts: Tuple[str, ...] = (".epub", ".pdf"), timeout_seconds: int = 120) -> List[str]:
    """
    下载指定聆音种子交由群晖 Transmission 完成下载与保种，
    并将种子内匹配的电子书文件复制到本地缓存目录返回（不动 NAS 源文件，持续做种）。
    """
    base_url, cookie, ua = _get_soulvoice_config()
    rpc_url, rpc_user, rpc_pass, dl_dir, host_dir = _get_transmission_config()
    if not (base_url and cookie and rpc_url):
        return []

    sess = requests.Session()
    sess.trust_env = False
    headers = {"User-Agent": ua, "Cookie": cookie, "Referer": f"{base_url}/special.php?cat=500"}
    try:
        r = sess.get(dl_url, headers=headers, timeout=20)
        if r.status_code != 200 or not r.content or not r.content.startswith(b"d"):
            print(f"[!] [聆音 PT] 种子文件下载失败: HTTP {r.status_code}")
            return []
    except Exception as e:
        print(f"[!] [聆音 PT] 获取 .torrent 异常: {e}")
        return []

    # 确保群晖目标保种目录存在
    if Config.NAS_SSH_HOST:
        subprocess.run(["ssh", Config.NAS_SSH_HOST, f"mkdir -p \"{host_dir}\""], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    tr_client = TransmissionClient(rpc_url, rpc_user, rpc_pass)
    try:
        tid = tr_client.add_torrent_bytes(r.content, dl_dir)
        if not tid:
            print("[!] [Transmission] 添加种子失败")
            return []
        print(f"[*] [聆音 PT → Transmission] 种子已入列 (ID={tid})，等待群晖下载完成并保种...")
        done = tr_client.wait_for_completion(tid, timeout_seconds=timeout_seconds)
        if not done:
            print(f"[!] [Transmission] 种子 ID={tid} 等待超时（后台仍在继续下载）")
            return []
        # 同步登记已处理的种子 hash，防止异步收割器重复入库
        done_hash = done.get("hashString")
        if done_hash:
            hmap = _load_harvested()
            hmap[done_hash] = {"name": done.get("name"), "status": "sync_downloaded", "at": int(time.time())}
            _save_harvested(hmap)
    except Exception as e:
        print(f"[!] [Transmission] RPC 通信异常: {e}")
        return []

    # 从 Transmission 返回的文件清单中筛选 EPUB / PDF（优先 EPUB）
    files = done.get("files") or []
    matched_rel = []
    for fobj in files:
        rel = fobj.get("name") or ""
        ext = os.path.splitext(rel)[1].lower()
        if ext in allowed_exts:
            matched_rel.append((0 if ext == ".epub" else 1, rel))
    matched_rel.sort(key=lambda x: x[0])

    if not matched_rel:
        print("[!] [聆音 PT] 种子内未包含 EPUB/PDF 文件（可能为压缩包或纯 AZW3），已保留做种。")
        return []

    local_paths = []
    for _, rel in matched_rel:
        nas_file = f"{host_dir}/{rel}"
        local_name = clean_filename(os.path.basename(rel))
        local_path = Config.CACHE_DIR / local_name
        if Config.NAS_SSH_HOST:
            try:
                res = subprocess.run(
                    ["ssh", Config.NAS_SSH_HOST, f"cat \"{nas_file}\""],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=90,
                )
                if res.returncode == 0 and len(res.stdout) > 1024:
                    ext = os.path.splitext(local_name)[1].lower()
                    valid = res.stdout.startswith(b"%PDF-") if ext == ".pdf" else res.stdout.startswith(b"PK\x03\x04")
                    if valid:
                        with open(local_path, "wb") as out:
                            out.write(res.stdout)
                        local_paths.append(str(local_path))
            except Exception as e:
                print(f"[!] 从 NAS 读取保种文件失败 ({rel}): {e}")
        elif os.path.exists(nas_file):
            local_paths.append(nas_file)

    return local_paths


def search_soulvoice_pt(intent: BookIntent, allow_pdf: bool = False) -> Optional[str]:
    """ReadFlow 瀑布流标准接口：通过聆音 PT 检索并经群晖 Transmission 下载保种，返回单本 EPUB/PDF"""
    if os.getenv("ENABLE_SOULVOICE_PT", "true").lower() not in ("1", "true", "yes"):
        return None
    base_url, cookie, _ = _get_soulvoice_config()
    if not (base_url and cookie):
        return None

    q = (intent.base_title or intent.clean_title or "").strip()
    if not q:
        return None

    print(f"[*] [聆音 PT] 正在电子书专区检索: {q} ...")
    candidates = search_soulvoice_candidates(q)
    if not candidates:
        return None

    allowed_exts = (".epub", ".pdf") if allow_pdf else (".epub",)
    best = None
    best_score = 0

    for c in candidates:
        # 检查格式是否匹配（如果没标注格式也允许尝试，若明确标注纯 AZW3 则跳过除非允许其他）
        if not allow_pdf and c["has_azw3"] and not c["has_epub"]:
            continue

        t_ok = title_matches(q, c["title"]) or (q.lower() in c["full_text"].lower())
        if not t_ok:
            continue

        score = 60
        if title_matches(q, c["title"]):
            score += 40
        if intent.author and intent.author in c["full_text"]:
            score += 25
        if c["has_epub"]:
            score += 25
        elif allow_pdf and c["has_pdf"]:
            score += 15
        if c["is_free"]:
            score += 15
        score += min(c["seeders"], 20)
        # 优先单本（避免检索单本书时拉下几十 MB 的合集包）
        if c["size_mb"] > 20 and "套装" not in q and "全集" not in q:
            score -= 25

        if score > best_score:
            best_score = score
            best = c

    if not best or best_score < 80:
        return None

    print(f"[+] [聆音 PT] 精准命中活种: {best['title']} ({best['size_mb']} MB, {best['seeders']} 做种)")
    downloaded = download_soulvoice_torrent_files(best["dl_url"], allowed_exts=allowed_exts)
    if not downloaded:
        return None

    # 如果种子内有多本，挑选与目标书名最接近的一本
    if len(downloaded) == 1:
        return downloaded[0]
    downloaded.sort(key=lambda p: title_similarity(q, Path(p).stem), reverse=True)
    return downloaded[0]


# ========================================================
# Transmission 异步完成电子书自动收割器（不漏掉任何大合集/慢速种子）
# ========================================================
_PT_HARVEST_FILE = Config.DATA_DIR / "pt_harvested.json"


def _load_harvested() -> Dict[str, Dict]:
    if _PT_HARVEST_FILE.exists():
        try:
            data = json.loads(_PT_HARVEST_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_harvested(data: Dict[str, Dict]):
    tmp = _PT_HARVEST_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _PT_HARVEST_FILE)


def harvest_completed_pt_books() -> int:
    """
    扫描群晖 Transmission 中 readflow_books 目录下已 100% 完成但尚未归档的电子书种子：
    - 自动提取其中的 EPUB/PDF 上传至 Calibre-Web 主库
    - 原文件保留在 Transmission 继续保种（防 H&R）
    - 返回本次新收割入库的电子书数量
    """
    if os.getenv("ENABLE_SOULVOICE_PT", "true").lower() not in ("1", "true", "yes"):
        return 0
    rpc_url, rpc_user, rpc_pass, dl_dir, host_dir = _get_transmission_config()
    if not rpc_url:
        return 0

    from src.db import Database
    from src.delivery import _upload_to_calibre_web, _trigger_nas_chinese_shelf_sync

    try:
        tr = TransmissionClient(rpc_url, rpc_user, rpc_pass)
        res = tr.call(
            "torrent-get",
            {"fields": ["id", "hashString", "name", "percentDone", "downloadDir", "files"]},
            timeout=15,
        )
        torrents = (res.get("arguments") or {}).get("torrents") or []
    except Exception:
        return 0

    harvested = _load_harvested()
    book_dir_marker = os.path.basename(dl_dir.rstrip("/")) or "readflow_books"
    newly_ingested = 0

    for t in torrents:
        t_dir = (t.get("downloadDir") or "").rstrip("/")
        if book_dir_marker not in t_dir:
            continue
        if float(t.get("percentDone", 0)) < 1.0:
            continue

        t_hash = t.get("hashString") or str(t.get("id"))
        if t_hash in harvested:
            continue

        files = t.get("files") or []
        book_files = [
            f.get("name")
            for f in files
            if os.path.splitext(f.get("name") or "")[1].lower() in (".epub", ".pdf")
        ]
        if not book_files:
            harvested[t_hash] = {"name": t.get("name"), "status": "no_book_files", "at": int(time.time())}
            _save_harvested(harvested)
            continue

        uploaded_in_torrent = 0
        for rel in book_files:
            stem = Path(rel).stem
            # 跳过已由主流程入库记账的书目，避免重复上传
            if Database.is_seen(stem, stem):
                uploaded_in_torrent += 1
                continue

            nas_file = f"{host_dir}/{rel}"
            local_name = clean_filename(os.path.basename(rel))
            local_path = Config.CACHE_DIR / local_name
            ext = os.path.splitext(local_name)[1].lower()

            try:
                if Config.NAS_SSH_HOST:
                    r_cat = subprocess.run(
                        ["ssh", Config.NAS_SSH_HOST, f"cat \"{nas_file}\""],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=120,
                    )
                    if r_cat.returncode != 0 or len(r_cat.stdout) <= 1024:
                        continue
                    valid = r_cat.stdout.startswith(b"%PDF-") if ext == ".pdf" else r_cat.stdout.startswith(b"PK\x03\x04")
                    if not valid:
                        continue
                    local_path.write_bytes(r_cat.stdout)
                elif os.path.exists(nas_file):
                    local_path = Path(nas_file)
                else:
                    continue

                size_mb = round(local_path.stat().st_size / (1024 * 1024), 2)
                if _upload_to_calibre_web(str(local_path), stem):
                    Database.record_book(
                        title=stem,
                        clean_title=stem,
                        base_title=stem,
                        author=None,
                        isbn=None,
                        source="pt_harvest",
                        status="ingested_only",
                        matched_by="聆音 PT (异步保种收割)",
                        size_mb=size_mb,
                        recipient="Calibre 主库 (静默归档)",
                    )
                    uploaded_in_torrent += 1
                    newly_ingested += 1
                    print(f"[PT Harvest] ✅ 异步收割已完成 PT 电子书入库: 《{stem}》 ({size_mb} MB)")
                if Config.NAS_SSH_HOST and local_path.exists():
                    local_path.unlink(missing_ok=True)
            except Exception as e:
                print(f"[!] [PT Harvest] 收割 {rel} 异常: {e}")

        if uploaded_in_torrent >= len(book_files):
            harvested[t_hash] = {
                "name": t.get("name"),
                "files": len(book_files),
                "status": "harvested",
                "at": int(time.time()),
            }
            _save_harvested(harvested)

    if newly_ingested > 0:
        _trigger_nas_chinese_shelf_sync()

    return newly_ingested
