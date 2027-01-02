#!/usr/bin/env python3
"""
scan_soulvoice_top.py
---------------------
在聆音 Club 电子书专区 (special.php?cat=500) 中温和、低速扫描 TOP 经典待补队列，
带严格防误配校验、断点续扫缓存与分享率保护（限制单本大小与单批推送上限）。
下载任务交由群晖 Transmission 完成并长期保种，随后由 ReadFlow 异步收割器自动归档至 Calibre 主库。
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, List

RUNTIME_ROOT = Path.cwd() if (Path.cwd() / ".env").exists() else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RUNTIME_ROOT))
from dotenv import load_dotenv
load_dotenv(RUNTIME_ROOT / ".env", override=True)

import requests
from src.config import Config
from src.http_utils import has_cjk, title_matches
from src.pt_source import (
    TransmissionClient,
    _get_soulvoice_config,
    _get_transmission_config,
    search_soulvoice_candidates,
)

QUEUE_FILE = RUNTIME_ROOT / "data" / "classic_queue.json"
CACHE_FILE = RUNTIME_ROOT / "data" / "soulvoice_top_matches.json"


def base_query(title: str) -> str:
    s = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", title or "")
    s = re.split(r"[:：—–]", s, maxsplit=1)[0].strip()
    return s


def pick_strict_candidate(title: str, author: str, candidates: List[Dict], max_mb: float = 35.0):
    q = base_query(title)
    if not q or len(q) < 2:
        return None
    best = None
    best_score = 0
    for c in candidates:
        if c["seeders"] < 2 or c["size_mb"] > max_mb or c["size_mb"] <= 0:
            continue
        # 严格校验：必须主标题匹配（不允许像“空地”误匹配“北方的空地”）
        ct = base_query(c["title"])
        if not title_matches(q, ct):
            # 仅当英文标题+副标题带《中文书名》时放行（如 Litchi from Chang'an + 《长安的荔枝》）
            if f"《{q}》" not in c["full_text"]:
                continue
        # 如果明确标注纯 AZW3 且不含 EPUB/PDF，跳过（避免 Calibre-Web 不支持或需转码）
        if c["has_azw3"] and not c["has_epub"] and not c["has_pdf"]:
            continue

        score = 80
        if c["has_epub"]:
            score += 35
        elif c["has_pdf"]:
            score += 10
        if c["is_free"]:
            score += 25
        if author:
            clean_a = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", author).strip()
            if clean_a and clean_a[:2] in c["full_text"]:
                score += 25
        score += min(c["seeders"], 30)
        if score > best_score:
            best_score = score
            best = c
    return best


def push_torrent_to_transmission(dl_url: str, tr_client: TransmissionClient, dl_dir: str) -> int:
    base_url, cookie, ua = _get_soulvoice_config()
    sess = requests.Session()
    sess.trust_env = False
    r = sess.get(
        dl_url,
        headers={"User-Agent": ua, "Cookie": cookie, "Referer": f"{base_url}/special.php?cat=500"},
        timeout=20,
    )
    if r.status_code != 200 or not r.content or not r.content.startswith(b"d"):
        return 0
    return tr_client.add_torrent_bytes(r.content, dl_dir) or 0


def main():
    parser = argparse.ArgumentParser(description="温和扫描聆音 PT 电子书专区补齐 TOP 1000 经典")
    parser.add_argument("--scan-limit", type=int, default=160, help="本次最多扫描多少本待补书目")
    parser.add_argument("--push-max", type=int, default=25, help="本次最多向 Transmission 推送多少个种子")
    parser.add_argument("--delay", type=float, default=0.7, help="每次检索礼貌间隔（秒）")
    parser.add_argument("--dry-run", action="store_true", help="仅扫描盘点，不推送种子")
    parser.add_argument("--extra-urls", nargs="*", default=[], help="额外直接推送的聆音下载链接列表")
    args = parser.parse_args()

    qdata = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    queue = qdata.get("queue", [])

    cache = {}
    if CACHE_FILE.exists():
        try:
            cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    rpc_url, rpc_user, rpc_pass, dl_dir, _ = _get_transmission_config()
    tr_client = TransmissionClient(rpc_url, rpc_user, rpc_pass) if (rpc_url and not args.dry_run) else None

    # 0. 若指定了额外直推种子（例如先前捞出的 3 本精准活种），先推送
    pushed_count = 0
    if tr_client and args.extra_urls:
        for eu in args.extra_urls:
            tid = push_torrent_to_transmission(eu, tr_client, dl_dir)
            print(f"[+] 额外精准活种推送 Transmission: {eu} -> ID={tid}")
            time.sleep(0.5)

    # 挑选待补队列中的优先中文书（马伯庸、西西弗、豆瓣 Top250、经典文学/社科；跳过已有 26 册全集在下的沈石溪与英文教材）
    candidates_to_scan = []
    for item in queue:
        if item.get("status") != "pending":
            continue
        src = item.get("source_tag") or item.get("category") or ""
        if src in ("us_textbook", "author_shenshixi"):
            continue
        title = item.get("title") or ""
        if not has_cjk(title):
            continue
        candidates_to_scan.append(item)

    print(f"🔍 待扫描中文 TOP 经典共 {len(candidates_to_scan)} 本，本轮温和扫描前 {min(args.scan_limit, len(candidates_to_scan))} 本...")

    hits = []
    scanned = 0
    for item in candidates_to_scan:
        if scanned >= args.scan_limit:
            break
        title = item["title"]
        author = item.get("author") or ""
        cat = item.get("source_tag") or item.get("category") or "classic"
        key = base_query(title)

        if key in cache:
            cached = cache[key]
            if cached.get("hit"):
                hits.append((cat, title, cached["hit"]))
            continue

        scanned += 1
        cands = search_soulvoice_candidates(key, max_size_mb=35.0)
        best = pick_strict_candidate(title, author, cands, max_mb=35.0)
        if best:
            cache[key] = {"title": title, "hit": best, "pushed": False, "at": int(time.time())}
            hits.append((cat, title, best))
            print(f"  🎯 [{cat}] 《{title}》 -> {best['title']} ({best['size_mb']} MB, {best['seeders']}做种, free={best['is_free']})")
        else:
            cache[key] = {"title": title, "hit": None, "at": int(time.time())}

        if scanned % 15 == 0:
            CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  ... 已扫描 {scanned}/{min(args.scan_limit, len(candidates_to_scan))} 本，当前命中 {len(hits)} 本")
        time.sleep(args.delay)

    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

    # 按优先 Free、EPUB、高做种排序，推送前 push_max 个未推送过的命中种子给 Transmission
    if tr_client and not args.dry_run:
        to_push = [
            (k, v)
            for k, v in cache.items()
            if v.get("hit") and not v.get("pushed")
        ]
        to_push.sort(
            key=lambda kv: (
                kv[1]["hit"].get("is_free", False),
                kv[1]["hit"].get("has_epub", False),
                kv[1]["hit"].get("seeders", 0),
            ),
            reverse=True,
        )
        print(f"\n🚀 开始分批推送高做种命中种子至群晖 Transmission（上限 {args.push_max} 个，当前待推 {len(to_push)} 个）...")
        for key, entry in to_push[: args.push_max]:
            h = entry["hit"]
            tid = push_torrent_to_transmission(h["dl_url"], tr_client, dl_dir)
            if tid:
                entry["pushed"] = True
                entry["tr_id"] = tid
                pushed_count += 1
                print(f"  ✅ 已入列 Transmission (ID={tid}): 《{entry['title']}》 ({h['size_mb']} MB, {h['seeders']}做种)")
            time.sleep(0.5)
        CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

    total_hits = sum(1 for v in cache.values() if v.get("hit"))
    total_pushed = sum(1 for v in cache.values() if v.get("pushed"))
    print("\n" + "=" * 60)
    print(f"🎉 聆音 PT TOP 经典扫描完成！")
    print(f"• 本轮新扫描: {scanned} 本 | 累计已扫描: {len(cache)} 本")
    print(f"• 累计精准命中活种: {total_hits} 本")
    print(f"• 本轮新推 Transmission: {pushed_count} 个 | 累计已推保种: {total_pushed} 个")
    print("=" * 60)


if __name__ == "__main__":
    main()
