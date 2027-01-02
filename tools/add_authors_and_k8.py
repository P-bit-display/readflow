#!/usr/bin/env python3
"""
add_authors_and_k8.py
---------------------
将以下三大新增书单与 NAS Calibre 现有 2.39 万藏书精确查重后，高优先级注入 classic_queue.json：
1. 马伯庸作品全集（补齐库里缺失的长安十二时辰、长安的荔枝、大医、食南之徒、桃花源没事儿等 18+ 部）
2. 沈石溪动物小说全集（补齐狼王梦、斑羚飞渡、第七条猎狗、最后一头战象、混血豺王等 25+ 部）
3. Core Knowledge 美国 K-8 小学/初中免费彩印课程读本精选（免 Z-Lib 配额直下）
"""

import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
from src.config import Config
from tools.build_top1000_queue import load_nas_calibre_titles, is_owned, normalize_title


# 1. 马伯庸作品全集补齐清单（优先全集/核心代表作）
MABOYONG_BOOKS = [
    ("长安十二时辰", "马伯庸", 3900),
    ("长安的荔枝", "马伯庸", 3895),
    ("大医·破晓篇", "马伯庸", 3890),
    ("大医·日出篇", "马伯庸", 3885),
    ("食南之徒", "马伯庸", 3880),
    ("桃花源没事儿", "马伯庸", 3875),
    ("见微", "马伯庸", 3870),
    ("七侯笔录", "马伯庸", 3865),
    ("龙与地下铁", "马伯庸", 3860),
    ("草原动物园", "马伯庸", 3855),
    ("四海鲸骑", "马伯庸", 3850),
    ("殷商舰队玛雅征服史", "马伯庸", 3845),
    ("风雨《洛神赋》", "马伯庸", 3840),
    ("文化不苦旅", "马伯庸", 3835),
    ("她死在QQ上", "马伯庸", 3830),
    ("幽陵道", "马伯庸", 3825),
    ("欧罗巴英雄记", "马伯庸", 3820),
    ("马伯庸历史小说全集", "马伯庸", 3815),
]

# 2. 沈石溪动物小说大王全集清单
SHENSHIXI_BOOKS = [
    ("狼王梦", "沈石溪", 3800),
    ("斑羚飞渡", "沈石溪", 3795),
    ("第七条猎狗", "沈石溪", 3790),
    ("最后一头战象", "沈石溪", 3785),
    ("混血豺王", "沈石溪", 3780),
    ("红奶羊", "沈石溪", 3775),
    ("残狼灰满", "沈石溪", 3770),
    ("退役军犬黄狐", "沈石溪", 3765),
    ("鸟奴", "沈石溪", 3760),
    ("警犬拉拉", "沈石溪", 3755),
    ("象母怨", "沈石溪", 3750),
    ("双面猎犬", "沈石溪", 3745),
    ("一只猎雕的遭遇", "沈石溪", 3740),
    ("黑熊舞蹈家", "沈石溪", 3735),
    ("虎女金叶子", "沈石溪", 3730),
    ("狼妻", "沈石溪", 3725),
    ("藏獒渡魂", "沈石溪", 3720),
    ("野马归途", "沈石溪", 3715),
    ("牧羊豹", "沈石溪", 3710),
    ("黑天鹅紫水晶", "沈石溪", 3705),
    ("再被狐狸骗一次", "沈石溪", 3700),
    ("保姆蟒", "沈石溪", 3695),
    ("雪豹悲歌", "沈石溪", 3690),
    ("雄狮去流浪", "沈石溪", 3685),
    ("动物小说大王沈石溪品藏书系", "沈石溪", 3680),
]

# 3. Core Knowledge 美国 K-8 免费课程读本精选（走 search_core_knowledge 免配额直下）
CORE_KNOWLEDGE_BOOKS = [
    ("CKSci Grade 3 Investigating Forces", "Core Knowledge Foundation", 3650),
    ("CKSci Grade 4 Energy Transfer and Transformation", "Core Knowledge Foundation", 3645),
    ("CKSci Grade 5 Investigating Matter", "Core Knowledge Foundation", 3640),
    ("CKSci Grade 5 Astronomy Space Systems", "Core Knowledge Foundation", 3635),
    ("CKHG Grade 2 Ancient India", "Core Knowledge Foundation", 3630),
    ("CKHG Grade 3 World Rivers", "Core Knowledge Foundation", 3625),
    ("CKHG Grade 4 Medieval Europe", "Core Knowledge Foundation", 3620),
    ("CKHG Grade 5 The Renaissance", "Core Knowledge Foundation", 3615),
]


def main():
    queue_file = Config.DATA_DIR / "classic_queue.json"
    with open(queue_file, "r", encoding="utf-8") as f:
        qdata = json.load(f)

    queue = qdata.get("queue", [])
    existing_by_norm = {normalize_title(x["title"]): x for x in queue if x.get("title")}
    owned_set = load_nas_calibre_titles()

    stats = {"maboyong_added": 0, "maboyong_boosted": 0, "shenshixi_added": 0, "ck_added": 0}

    def add_or_boost(title: str, author: str, prio: int, category: str, source_tag: str, allow_pdf: bool, stat_key: str):
        norm = normalize_title(title)
        if not norm:
            return
        if is_owned(title, owned_set):
            return
        if norm in existing_by_norm:
            item = existing_by_norm[norm]
            if item.get("status") != "ingested":
                item["priority"] = max(item.get("priority", 0), prio)
                item["source_tag"] = source_tag
                item["category"] = category
                item["status"] = "pending"
                stats["maboyong_boosted" if stat_key == "maboyong_added" else stat_key] = stats.get(
                    "maboyong_boosted" if stat_key == "maboyong_added" else stat_key, 0
                ) + 1
            return
        entry = {
            "title": title,
            "author": author,
            "rating": 9.0,
            "category": category,
            "source_tag": source_tag,
            "priority": prio,
            "allow_pdf": allow_pdf,
            "status": "pending",
            "attempts": 0,
        }
        queue.append(entry)
        existing_by_norm[norm] = entry
        stats[stat_key] += 1

    for t, a, p in MABOYONG_BOOKS:
        add_or_boost(t, a, p, "作家全集-马伯庸", "author_maboyong", False, "maboyong_added")

    for t, a, p in SHENSHIXI_BOOKS:
        add_or_boost(t, a, p, "作家全集-沈石溪", "author_shenshixi", False, "shenshixi_added")

    for t, a, p in CORE_KNOWLEDGE_BOOKS:
        add_or_boost(t, a, p, "美国K8教材-CoreKnowledge", "us_textbook", True, "ck_added")

    # 也把中国 K-12 教材提升到 3950+（免配额走 ChinaTextbook，第一时间自动收割完毕！）
    for item in queue:
        if item.get("source_tag") == "cn_textbook" and item.get("status") == "pending":
            item["priority"] = max(item.get("priority", 0), 3950)

    queue.sort(key=lambda x: (-x.get("priority", 0), -x.get("rating", 0)))
    qdata["queue"] = queue
    qdata["updated_at"] = int(time.time())
    qdata["missing_count"] = sum(1 for x in queue if x.get("status") == "pending")

    with open(queue_file, "w", encoding="utf-8") as f:
        json.dump(qdata, f, ensure_ascii=False, indent=2)

    print("=" * 56)
    print("✅ 马伯庸全集 + 沈石溪全集 + Core Knowledge 读本注入完成！")
    print(f"• 马伯庸全集: 新增 {stats['maboyong_added']} 本，提权 {stats['maboyong_boosted']} 本")
    print(f"• 沈石溪全集: 新增 {stats['shenshixi_added']} 本")
    print(f"• Core Knowledge 美国 K-8 免费读本: 新增 {stats['ck_added']} 本")
    print(f"• 中国 K-12 教材 (19本) 已提权至最前（免配额直连 ChinaTextbook）")
    print(f"• 当前总待补静默队列: {qdata['missing_count']} 本")
    print("=" * 56)


if __name__ == "__main__":
    main()
