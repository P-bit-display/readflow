"""
curator.py
----------
ReadFlow 自动化书库策展与静默滴灌归档引擎：
1. Top 1000 经典书单补齐队列（classic_queue.json）每日低速静默滴灌
2. 热门新书雷达（豆瓣 >= 8.0 高分新书 + Goodreads 热门英文新书）定时自动发现与归档
3. 纯静默归档：直接通过 Calibre-Web /upload API 写入主库并刷新中文书架，不发邮件轰炸
4. 严格日配额保护：默认每天最多占用 8 个 Z-Library 下载名额（为个人随时点击「想读」预留配额）
"""

import datetime
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional
import requests

from src.config import Config
from src.db import Database
from src.delivery import _upload_to_calibre_web, _trigger_nas_chinese_shelf_sync
from src.models import BookIntent
from src.radar import fetch_all_hot_new_books
from src.searchers import (
    search_calibre,
    search_zlib,
    search_standard_ebooks,
    search_gutenberg,
    search_annas,
    search_libgen,
)


CURATOR_STATE_FILE = Config.DATA_DIR / "curator_state.json"
CLASSIC_QUEUE_FILE = Config.DATA_DIR / "classic_queue.json"


def _today_str() -> str:
    return datetime.date.today().isoformat()


def _load_state() -> Dict:
    if CURATOR_STATE_FILE.exists():
        try:
            with open(CURATOR_STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "last_radar_date": "",
        "daily_date": _today_str(),
        "daily_zlib_used": 0,
        "daily_total_ingested": 0,
        "total_curated_ingested": 0,
        "radar_seen": {},
    }


def _save_state(state: Dict):
    tmp = CURATOR_STATE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CURATOR_STATE_FILE)


def _reset_daily_if_needed(state: Dict):
    today = _today_str()
    if state.get("daily_date") != today:
        state["daily_date"] = today
        state["daily_zlib_used"] = 0
        state["daily_total_ingested"] = 0


def _download_direct_pdf(url: str, title: str) -> Optional[str]:
    """直链下载官方免费 PDF（如 OpenStax 美国教材），不消耗 Z-Lib 配额"""
    safe_name = "".join(c if c not in r'\/:*?"<>|' else "_" for c in title).strip()
    target = Config.CACHE_DIR / f"{safe_name}.pdf"
    proxies = {"http": Config.HTTP_PROXY, "https": Config.HTTP_PROXY} if Config.HTTP_PROXY else None
    try:
        print(f"[*] [直链官方源] 正在下载《{title}》PDF ...")
        with requests.get(url, proxies=proxies, timeout=180, stream=True) as r:
            if r.status_code != 200:
                return None
            first = True
            with open(target, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if first:
                        first = False
                        if not chunk.startswith(b"%PDF-"):
                            target.unlink(missing_ok=True)
                            return None
                    f.write(chunk)
        if target.exists() and target.stat().st_size > 4096:
            return str(target)
    except Exception as e:
        print(f"[!] 官方直链下载异常: {e}")
        target.unlink(missing_ok=True)
    return None


def _silent_archive_book(
    intent: BookIntent,
    allow_zlib: bool = True,
    allow_pdf: bool = False,
    direct_url: Optional[str] = None,
    direct_source: str = "OpenStax Official",
) -> tuple[bool, Optional[str], bool]:
    """
    静默搜寻并直接归档到 Calibre 主库（不发邮件）。
    返回: (是否成功入库或已存在, 命中来源, 是否消耗了 Z-Library 配额)
    """
    # 0. 先查 Calibre 私有库，已存在直接跳过
    existing = search_calibre(intent)
    if existing:
        return True, "Calibre Library (Already Owned)", False

    local_file = None
    matched_by = None
    used_zlib = False

    # 0.5 官方免费直链 PDF（OpenStax 等，不消耗 Z-Lib 配额）
    if direct_url:
        f = _download_direct_pdf(direct_url, intent.clean_title)
        if f:
            local_file = f
            matched_by = direct_source

    # 1. 英文公版优先走无配额限制渠道（不消耗 Z-Lib 次数）
    if not local_file and not allow_pdf and any(ord(c) < 128 for c in (intent.base_title or intent.clean_title)):
        for fn, name in ((search_standard_ebooks, "Standard Ebooks"), (search_gutenberg, "Project Gutenberg")):
            f = fn(intent)
            if f:
                local_file = f
                matched_by = name
                break

    # 2. Z-Library（受日配额保护，专业书/教材支持 PDF）
    if not local_file and allow_zlib:
        f = search_zlib(intent, allow_pdf=allow_pdf)
        if f:
            local_file = f
            matched_by = "Z-Library"
            used_zlib = True

    # 3. 兜底公版/元搜索源（不消耗 Z-Lib 配额）
    if not local_file:
        for fn, name in ((search_annas, "Anna's Archive"), (search_libgen, "Libgen")):
            f = fn(intent)
            if f:
                local_file = f
                matched_by = name
                break

    if not local_file or not os.path.exists(local_file):
        return False, None, False

    # 4. 直接通过 Calibre-Web API 静默入库（不发邮件）
    size_mb = round(os.path.getsize(local_file) / (1024 * 1024), 2)
    ok = _upload_to_calibre_web(local_file, intent.clean_title)
    if ok:
        Database.record_book(
            title=intent.title,
            clean_title=intent.clean_title,
            base_title=intent.base_title,
            author=intent.author,
            isbn=intent.isbn,
            source=intent.source,
            status="ingested_only",
            matched_by=matched_by or "Curator",
            size_mb=size_mb,
            recipient="Calibre 主库 (静默归档)",
        )
        # 清理本地缓存减少空间占用
        try:
            os.remove(local_file)
        except Exception:
            pass
        return True, matched_by, used_zlib

    return False, None, used_zlib


def run_daily_curation(max_zlib_per_day: Optional[int] = None, force_radar: bool = False) -> Dict:
    """
    执行一轮静默书库策展：
    1. 每天拉取一次热门新书雷达（豆瓣 >= 8.0 + Goodreads 热门新书），优先静默归档
    2. 用剩余的日配额，从 Top 1000 缺失经典队列中按知名度顺序滴灌补齐
    3. 本轮如有任何新书入库，统一在末尾触发一次 NAS 中文硬链接书架增量刷新
    """
    if max_zlib_per_day is None:
        max_zlib_per_day = int(os.getenv("CURATOR_DAILY_ZLIB_LIMIT", "8"))

    state = _load_state()
    _reset_daily_if_needed(state)
    today = _today_str()

    ingested_this_run = 0
    radar_ingested = 0
    classic_ingested = 0

    # --- 阶段 A：热门新书雷达（每天一次，或手动强制） ---
    if force_radar or state.get("last_radar_date") != today:
        print(f"\n[Curator] 🛰️ 启动今日热门新书雷达（豆瓣 ≥8.0 + Goodreads 热门新书）...")
        min_rating = float(os.getenv("RADAR_DOUBAN_MIN_RATING", "8.0"))
        hot_books = fetch_all_hot_new_books(min_douban_rating=min_rating)
        print(f"[Curator] 雷达发现候选热门新书: {len(hot_books)} 本")

        radar_seen = state.setdefault("radar_seen", {})
        for intent in hot_books:
            key = intent.clean_title.lower()
            if key in radar_seen:
                continue
            allow_zlib = state["daily_zlib_used"] < max_zlib_per_day
            ok, source_name, used_zlib = _silent_archive_book(intent, allow_zlib=allow_zlib)
            if used_zlib:
                state["daily_zlib_used"] += 1
            if ok:
                radar_seen[key] = {"status": "ingested", "source": source_name, "date": today}
                if source_name != "Calibre Library (Already Owned)":
                    ingested_this_run += 1
                    radar_ingested += 1
                    state["daily_total_ingested"] += 1
                    state["total_curated_ingested"] += 1
                    print(f"[Curator] ✅ 热门新书已静默入库: 《{intent.clean_title}》 ({source_name})")
            else:
                # 暂未收录的新书记录尝试日期，7 天后可再次重试（等电子书资源流出）
                radar_seen[key] = {"status": "not_found", "date": today}
            _save_state(state)
            if state["daily_zlib_used"] >= max_zlib_per_day:
                print(f"[Curator] 已达今日 Z-Lib 保护配额 ({max_zlib_per_day} 本)，热门新书雷达暂停至明日。")
                break
            time.sleep(1.5)

        state["last_radar_date"] = today
        _save_state(state)

    # --- 阶段 B：Top 1000 缺失经典队列静默滴灌补齐 ---
    if CLASSIC_QUEUE_FILE.exists() and state["daily_zlib_used"] < max_zlib_per_day:
        try:
            with open(CLASSIC_QUEUE_FILE, "r", encoding="utf-8") as f:
                qdata = json.load(f)
            queue = qdata.get("queue", [])
            print(f"\n[Curator] 📚 启动 Top 1000 经典补齐滴灌（剩余今日 Z-Lib 配额: {max_zlib_per_day - state['daily_zlib_used']} 本）...")

            changed = False
            checked = 0
            for item in queue:
                if state["daily_zlib_used"] >= max_zlib_per_day:
                    break
                if item.get("status") != "pending":
                    continue
                # 每轮最多检查 20 本待补项，避免长时间阻塞主引擎
                if checked >= 20:
                    break
                checked += 1

                intent = BookIntent(
                    title=item["title"],
                    author=item.get("author") or None,
                    source=item.get("source_tag") or "classic_top1000",
                )
                allow_pdf = bool(item.get("allow_pdf", False))
                direct_url = item.get("direct_url")
                direct_source = item.get("direct_source", "OpenStax Official")
                ok, source_name, used_zlib = _silent_archive_book(
                    intent,
                    allow_zlib=True,
                    allow_pdf=allow_pdf,
                    direct_url=direct_url,
                    direct_source=direct_source,
                )
                if used_zlib:
                    state["daily_zlib_used"] += 1
                item["attempts"] = item.get("attempts", 0) + 1
                item["last_checked"] = today
                changed = True

                if ok:
                    item["status"] = "ingested"
                    item["matched_by"] = source_name
                    if source_name != "Calibre Library (Already Owned)":
                        ingested_this_run += 1
                        classic_ingested += 1
                        state["daily_total_ingested"] += 1
                        state["total_curated_ingested"] += 1
                        print(f"[Curator] ✅ 经典书已静默入库: 《{item['title']}》 ({source_name})")
                else:
                    # 未命中标记 skipped_once（超过 2 次标记 unavailable）
                    if item["attempts"] >= 2:
                        item["status"] = "unavailable"
                _save_state(state)
                time.sleep(1.5)

            if changed:
                qdata["missing_count"] = sum(1 for x in queue if x.get("status") == "pending")
                tmp_q = CLASSIC_QUEUE_FILE.with_suffix(".tmp")
                with open(tmp_q, "w", encoding="utf-8") as f:
                    json.dump(qdata, f, ensure_ascii=False, indent=2)
                os.replace(tmp_q, CLASSIC_QUEUE_FILE)
        except Exception as e:
            print(f"[Curator] 经典队列处理异常: {e}")

    # --- 阶段 C：如有新书落库，统一增量刷新一次 NAS 中文硬链接书架 ---
    if ingested_this_run > 0:
        _trigger_nas_chinese_shelf_sync()

    return {
        "date": today,
        "ingested_this_run": ingested_this_run,
        "radar_ingested": radar_ingested,
        "classic_ingested": classic_ingested,
        "daily_zlib_used": state["daily_zlib_used"],
        "daily_zlib_limit": max_zlib_per_day,
    }
