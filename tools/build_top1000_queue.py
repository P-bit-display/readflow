#!/usr/bin/env python3
"""
build_top1000_queue.py
----------------------
采集「华语与国际名著中译本 Top 1000」权威经典书单（豆瓣 Top 250 + 16 大核心领域高分经典），
自动连接群晖 NAS Calibre metadata.db 进行主书名规范化查重，
输出真正缺失的书目队列至 data/classic_queue.json，供 ReadFlow 每日静默滴灌补库。
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Set, Tuple
import requests
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
from src.config import Config

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# 核心大类标签（用于补齐 Top 250 之后的 750 本各领域必读经典）
CORE_TAGS = [
    "经典", "名著", "外国文学", "中国文学", "历史", "哲学",
    "心理学", "社会学", "经济学", "商业", "科幻", "传记",
    "科普", "推理", "管理", "计算机", "政治", "艺术", "散文", "思维"
]


def normalize_title(text: str) -> str:
    """剥离括号副标题与标点，提取纯主书名用于高精度查重"""
    if not text:
        return ""
    s = re.sub(r"[\(（\[【《][^\)）\]】》]*[\)）\]】》]", "", text)
    s = re.split(r"[:：—–\-]", s, maxsplit=1)[0]
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", s).lower()
    return s


def fetch_douban_top250() -> List[Dict]:
    """抓取豆瓣图书 Top 250 全量（10 页）"""
    books = []
    sess = requests.Session()
    sess.trust_env = False  # 直连豆瓣更快更稳
    for page in range(10):
        start = page * 25
        url = f"https://book.douban.com/top250?start={start}"
        try:
            r = sess.get(url, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                print(f"[!] Top250 第 {page+1} 页返回 HTTP {r.status_code}")
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for item in soup.select("tr.item"):
                a = item.select_one(".pl2 a")
                if not a:
                    continue
                title = (a.get("title") or a.get_text(strip=True)).strip()
                pl = item.select_one("p.pl")
                author = pl.get_text(strip=True).split("/")[0].strip() if pl else ""
                rating_el = item.select_one(".rating_nums")
                rating = float(rating_el.get_text(strip=True)) if rating_el else 8.5
                books.append({
                    "title": title,
                    "author": author,
                    "rating": rating,
                    "category": "豆瓣Top250",
                    "priority": 2000 - len(books),  # Top250 绝对最高优先级
                })
            print(f"[+] 豆瓣 Top250 第 {page+1}/10 页完成，累计 {len(books)} 本")
            time.sleep(0.4)
        except Exception as e:
            print(f"[!] 抓取 Top250 第 {page+1} 页异常: {e}")
    return books


def fetch_douban_tag_classics(existing_keys: Set[str], target_total: int = 1000) -> List[Dict]:
    """按核心领域标签抓取豆瓣高分经典（按评价排序 type=S），补齐至 target_total 本"""
    books = []
    sess = requests.Session()
    sess.trust_env = False

    for tag in CORE_TAGS:
        if len(existing_keys) + len(books) >= target_total:
            break
        # 每个标签抓前 3 页（按评价最高排序 type=S），每页 20 本
        for page in range(3):
            if len(existing_keys) + len(books) >= target_total:
                break
            start = page * 20
            # 使用综合最热门排序 (type=T)，过滤掉冷门漫画单行本与教材
            url = f"https://book.douban.com/tag/{requests.utils.quote(tag)}?start={start}&type=T"
            try:
                r = sess.get(url, headers=HEADERS, timeout=15)
                if r.status_code != 200:
                    break
                soup = BeautifulSoup(r.text, "html.parser")
                items = soup.select("li.subject-item")
                if not items:
                    break
                added_page = 0
                for item in items:
                    a = item.select_one("h2 a")
                    if not a:
                        continue
                    title = (a.get("title") or a.get_text(strip=True)).strip()
                    # 过滤常见漫画分卷/套书重复/词典教材
                    if re.search(r"(完全版|新装再编版|卷\d+|\d+卷|Book\s*\d+|辞典|词典|全\d+册)", title):
                        continue
                    norm = normalize_title(title)
                    if not norm or norm in existing_keys:
                        continue
                    rating_el = item.select_one(".rating_nums")
                    try:
                        rating = float(rating_el.get_text(strip=True)) if rating_el else 0.0
                    except ValueError:
                        rating = 0.0
                    if rating < 8.0:
                        continue
                    pub_el = item.select_one(".pub")
                    author = pub_el.get_text(strip=True).split("/")[0].strip() if pub_el else ""
                    existing_keys.add(norm)
                    books.append({
                        "title": title,
                        "author": author,
                        "rating": rating,
                        "category": f"经典-{tag}",
                        "priority": int(rating * 100) - page * 15,
                    })
                    added_page += 1
                    if len(existing_keys) >= target_total:
                        break
                time.sleep(0.75)
            except Exception as e:
                print(f"[!] 标签 [{tag}] 第 {page+1} 页异常: {e}")
                break
        print(f"[+] 标签 [{tag}] 扫描完毕，书单累计: {len(existing_keys)} 本")
    return books


def load_nas_calibre_titles() -> Set[str]:
    """从群晖 NAS Calibre metadata.db 拉取全部 2.39 万本书的规范化主标题集合"""
    if Config.NAS_SSH_HOST and Config.NAS_CALIBRE_DB:
        py = (
            "import sqlite3, json; "
            f"conn = sqlite3.connect('{Config.NAS_CALIBRE_DB}'); "
            "rows = [r[0] for r in conn.execute('SELECT title FROM books').fetchall()]; "
            "print(json.dumps(rows, ensure_ascii=False))"
        )
        res = subprocess.run(
            ["ssh", Config.NAS_SSH_HOST, f"python3 -c \"{py}\""],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30
        )
        if res.returncode == 0 and res.stdout.strip():
            raw_titles = json.loads(res.stdout)
            norm_set = set()
            for t in raw_titles:
                n = normalize_title(t)
                if n:
                    norm_set.add(n)
                # 同时保留原始小写去标点版本，防止副标题差异漏判
                raw_n = re.sub(r"[^\w\u4e00-\u9fff]", "", t).lower()
                if raw_n:
                    norm_set.add(raw_n)
            print(f"[+] 已加载群晖 Calibre 现有书库: {len(raw_titles)} 本 (规范化索引 {len(norm_set)} 条)")
            return norm_set
    print("[!] 无法连接 NAS Calibre DB，查重集合为空")
    return set()


def is_owned(title: str, owned_set: Set[str]) -> bool:
    norm = normalize_title(title)
    if not norm:
        return False
    if norm in owned_set:
        return True
    # 常见“全集/三部曲”前缀兼容
    if len(norm) >= 3:
        for suffix in ("全集", "全三册", "全二册", "全两册", "合集", "典藏版", "精装版", "纪念版", "修订版"):
            if norm.endswith(suffix) and norm[:-len(suffix)] in owned_set:
                return True
    return False


def main():
    print("🚀 开始构建「Top 1000 权威经典书单」并与私有书库查重...")
    top250 = fetch_douban_top250()
    seen_keys = set()
    all_books = []
    for b in top250:
        n = normalize_title(b["title"])
        if n and n not in seen_keys:
            seen_keys.add(n)
            all_books.append(b)

    more = fetch_douban_tag_classics(seen_keys, target_total=1000)
    all_books.extend(more)
    print(f"\n📚 权威经典书单采集完成，共计: {len(all_books)} 本")

    owned_set = load_nas_calibre_titles()
    missing = []
    owned_count = 0
    for b in all_books:
        if is_owned(b["title"], owned_set):
            owned_count += 1
        else:
            b["status"] = "pending"
            b["attempts"] = 0
            missing.append(b)

    # 按优先级降序（Top250 排最前，其余按评分降序）
    missing.sort(key=lambda x: (-x.get("priority", 0), -x.get("rating", 0)))

    out_path = Config.DATA_DIR / "classic_queue.json"
    summary = {
        "updated_at": int(time.time()),
        "total_curated": len(all_books),
        "already_owned": owned_count,
        "missing_count": len(missing),
        "queue": missing,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 56)
    print(f"✅ Top 1000 经典书单盘点完成！")
    print(f"• 权威精选总数: {len(all_books)} 本")
    print(f"• 您书库已收录: {owned_count} 本 ({owned_count / max(len(all_books), 1) * 100:.1f}%)")
    print(f"• 真正缺失待补: {len(missing)} 本")
    print(f"• 队列已保存至: {out_path}")
    print("• 待补前 15 本预览:")
    for i, b in enumerate(missing[:15], 1):
        print(f"   {i:2d}. 《{b['title']}》 - {b['author']} ({b['category']}, ★{b['rating']})")
    print("=" * 56)


if __name__ == "__main__":
    main()
