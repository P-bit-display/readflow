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
    SearchHealth,
    search_calibre,
    search_zlib,
    search_standard_ebooks,
    search_gutenberg,
    search_annas,
    search_libgen,
)


CURATOR_STATE_FILE = Config.DATA_DIR / "curator_state.json"
CLASSIC_QUEUE_FILE = Config.DATA_DIR / "classic_queue.json"

TOP_GROUP_LABELS = {
    "classic_top1000": "经典书单",
    "us_textbook": "美国教材",
    "display_tech": "显示技术",
    "cn_textbook": "中国 K12",
    "sisyphe_top": "西西弗精选",
    "author_maboyong": "马伯庸全集",
    "author_shenshixi": "沈石溪全集",
}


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


def _int_env(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(value, minimum)


def _revive_unavailable(queue: List[Dict], today: str) -> int:
    """把超过重试间隔的 unavailable 书目重新放回待补队列。

    此前源故障（Z-Lib 全站超时）也会被记为未命中，导致大量书目被永久标成
    unavailable。现在按 TOP_RETRY_AFTER_DAYS 天退避重试，最多重试
    TOP_MAX_RETRIES 轮，仍未找到才永久放弃。
    """
    retry_days = _int_env("TOP_RETRY_AFTER_DAYS", 7, 1)
    max_retries = _int_env("TOP_MAX_RETRIES", 3, 0)
    try:
        today_date = datetime.date.fromisoformat(today)
    except ValueError:
        today_date = datetime.date.today()
    revived = 0
    for item in queue:
        if item.get("status") != "unavailable":
            continue
        if int(item.get("retries", 0)) >= max_retries:
            continue
        last = item.get("last_checked")
        try:
            last_date = datetime.date.fromisoformat(str(last))
        except ValueError:
            last_date = None
        if last_date is not None and (today_date - last_date).days < retry_days:
            continue
        item["status"] = "pending"
        item["attempts"] = 0
        item["retries"] = int(item.get("retries", 0)) + 1
        item["revived_on"] = today
        item.pop("last_error", None)
        revived += 1
    return revived


def get_classic_queue_summary() -> Dict:
    """读取 classic_queue.json，返回 Top 1000 经典补齐队列实时进度（供状态 API 与 WebUI 使用）。"""
    if not CLASSIC_QUEUE_FILE.exists():
        return {"available": False}
    try:
        with open(CLASSIC_QUEUE_FILE, "r", encoding="utf-8") as f:
            qdata = json.load(f)
    except Exception as e:
        return {"available": False, "error": str(e)}

    queue = qdata.get("queue", []) or []
    statuses = {"pending": 0, "ingested": 0, "unavailable": 0}
    groups: Dict[str, Dict[str, int]] = {}
    retry_days = _int_env("TOP_RETRY_AFTER_DAYS", 7, 1)
    max_retries = _int_env("TOP_MAX_RETRIES", 3, 0)
    today_date = datetime.date.today()
    upcoming_retry = None

    for item in queue:
        st = str(item.get("status") or "unknown")
        if st in statuses:
            statuses[st] += 1
        group = item.get("source_tag") or "classic_top1000"
        bucket = groups.setdefault(group, {"pending": 0, "ingested": 0, "unavailable": 0, "total": 0})
        bucket["total"] += 1
        if st in bucket:
            bucket[st] += 1
        if st == "unavailable" and int(item.get("retries", 0)) < max_retries:
            try:
                last_date = datetime.date.fromisoformat(str(item.get("last_checked")))
            except ValueError:
                last_date = today_date
            due = last_date + datetime.timedelta(days=retry_days)
            if due <= today_date:
                due = today_date
            if upcoming_retry is None or due < upcoming_retry:
                upcoming_retry = due

    total = len(queue)
    ingested = statuses["ingested"]
    by_group = [
        {
            "key": key,
            "label": TOP_GROUP_LABELS.get(key, key),
            "pending": data.get("pending", 0),
            "ingested": data.get("ingested", 0),
            "unavailable": data.get("unavailable", 0),
            "total": data.get("total", 0),
        }
        for key, data in sorted(groups.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    ]
    return {
        "available": True,
        "updated_at": qdata.get("updated_at"),
        "total_curated": qdata.get("total_curated"),
        "already_owned": qdata.get("already_owned"),
        "queue_total": total,
        "pending": statuses["pending"],
        "ingested": ingested,
        "unavailable": statuses["unavailable"],
        "other": total - sum(statuses.values()),
        "completion_percent": round(ingested / total * 100, 1) if total else 0.0,
        "retry_after_days": retry_days,
        "max_retries": max_retries,
        "next_retry_date": upcoming_retry.isoformat() if upcoming_retry else None,
        "groups": by_group,
    }


def _download_direct_pdf(url: str, title: str) -> Optional[str]:
    """直链下载官方免费 PDF（如 OpenStax 美国教材），不消耗 Z-Lib 配额"""
    safe_name = "".join(c if c not in r'\/:*?"<>|' else "_" for c in title).strip()
    target = Config.CACHE_DIR / f"{safe_name}.pdf"
    proxies = {"http": Config.HTTP_PROXY, "https": Config.HTTP_PROXY} if Config.HTTP_PROXY else None
    try:
        print(f"[*] [直链官方源] 正在下载《{title}》PDF ...")
        with requests.get(url, proxies=proxies, timeout=180, stream=True) as r:
            if r.status_code != 200:
                if r.status_code == 429 or r.status_code >= 500:
                    SearchHealth.record("direct_pdf", "error")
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
        SearchHealth.record("direct_pdf", "error")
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
    SearchHealth.reset()

    # 元数据增强：用 Open Library / Google Books 补全 ISBN（失败不阻塞）
    try:
        from src.metadata import enrich_isbn
        enrich_isbn(intent)
    except Exception:
        pass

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

    # 1. 公版优先走无配额限制渠道（不消耗 Z-Lib 次数；Gutenberg 支持中文繁体检索）
    if not local_file:
        for fn, name in ((search_standard_ebooks, "Standard Ebooks"), (search_gutenberg, "Project Gutenberg")):
            f = fn(intent)
            if f:
                local_file = f
                matched_by = name
                break

    # 2. 合法开放获取书源（书格/维基文库/Wikibooks/Internet Archive/Open Library/开放教材/学术）
    if not local_file:
        try:
            from src.open_sources import search_open_sources
            f, label = search_open_sources(intent)
            if f:
                local_file = f
                matched_by = label or "Open Sources"
        except Exception as e:
            print(f"[!] [Open Sources] 检索异常: {e}")

    # 2.5 私有 PT 电子书源（聆音 Soulvoice + Transmission 自动下载保种，不消耗 Z-Lib 配额）
    if not local_file:
        try:
            from src.pt_source import search_soulvoice_pt
            f = search_soulvoice_pt(intent, allow_pdf=allow_pdf)
            if f:
                local_file = f
                matched_by = "聆音 PT"
        except Exception as e:
            print(f"[!] [聆音 PT] 检索异常: {e}")

    # 3. Z-Library（受日配额保护，专业书/教材支持 PDF）
    if not local_file and allow_zlib:
        f = search_zlib(intent, allow_pdf=allow_pdf)
        if f:
            local_file = f
            matched_by = "Z-Library"
            used_zlib = True

    # 4. 兜底公版/元搜索源（不消耗 Z-Lib 配额）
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

    SearchHealth.record("calibre_web", "error")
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
            changed = False

            # 把早先未找到（含源故障误判）的书目按退避间隔重新放回待补队列
            revived = _revive_unavailable(queue, today)
            if revived:
                changed = True
                print(
                    f"[Curator] ♻️ {revived} 本此前未找到的经典书目已放回待补队列"
                    f"（退避 {_int_env('TOP_RETRY_AFTER_DAYS', 7, 1)} 天，"
                    f"最多重试 {_int_env('TOP_MAX_RETRIES', 3, 0)} 轮）"
                )

            pending_count = sum(1 for x in queue if x.get("status") == "pending")
            if pending_count:
                max_checks = _int_env("TOP_MAX_CHECKS_PER_RUN", 20, 1)
                time_budget = _int_env("TOP_TIME_BUDGET_SECONDS", 300, 30)
                started_at = time.monotonic()
                print(f"\n[Curator] 📚 启动 Top 1000 经典补齐滴灌（待补 {pending_count} 本，剩余今日 Z-Lib 配额: {max_zlib_per_day - state['daily_zlib_used']} 本）...")
                checked = 0
                for item in queue:
                    if state["daily_zlib_used"] >= max_zlib_per_day:
                        break
                    if time.monotonic() - started_at >= time_budget:
                        print(f"[Curator] ⏱️ 本轮滴灌已用满 {time_budget} 秒时间上限，剩余待补顺延至下次巡检。")
                        break
                    if item.get("status") != "pending":
                        continue
                    # 每轮最多检查 max_checks 本待补项，避免长时间阻塞主引擎
                    if checked >= max_checks:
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
                    item["last_checked"] = today
                    changed = True

                    if ok:
                        item["attempts"] = item.get("attempts", 0) + 1
                        item["status"] = "ingested"
                        item["matched_by"] = source_name
                        item.pop("last_error", None)
                        if source_name != "Calibre Library (Already Owned)":
                            ingested_this_run += 1
                            classic_ingested += 1
                            state["daily_total_ingested"] += 1
                            state["total_curated_ingested"] += 1
                            print(f"[Curator] ✅ 经典书已静默入库: 《{item['title']}》 ({source_name})")
                    elif SearchHealth.is_degraded():
                        # 源超时/断连等暂时性故障：不计入 attempts，也不标 unavailable，
                        # 保持 pending 等下一轮巡检重试；本轮立即停止，避免在源故障期间
                        # 把整条队列刷成永久 unavailable（此前 505 本停滞即由此导致）。
                        degraded = ",".join(SearchHealth.degraded_sources())
                        item["last_error"] = f"source_error:{degraded}"
                        _save_state(state)
                        remaining = sum(1 for x in queue if x.get("status") == "pending")
                        print(f"[Curator] ⚠️ 检索源暂时不可用（{degraded}），本轮滴灌暂停；剩余 {remaining} 本保持待补，下次巡检自动重试。")
                        break
                    else:
                        item["attempts"] = item.get("attempts", 0) + 1
                        item.pop("last_error", None)
                        # 未命中标记 skipped_once（超过 2 次标记 unavailable）
                        if item["attempts"] >= 2:
                            item["status"] = "unavailable"
                    _save_state(state)
                    time.sleep(1.5)

            if changed:
                qdata["updated_at"] = int(time.time())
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
