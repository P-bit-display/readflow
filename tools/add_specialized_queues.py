#!/usr/bin/env python3
"""
add_specialized_queues.py
-------------------------
向 ReadFlow 的 classic_queue.json 注入四大用户专属高优先级专题书单（自动与 NAS 2.39万藏书查重）：
1. 显示技术与半导体显示核心专著（OLED / AMOLED / 柔性显示 / MicroLED / TFT-LCD / 量子点 / 显示光学，支持 PDF+EPUB）
2. 美国 K-12（小学/初中/高中 & AP）经典教材（含 OpenStax 官方免费高清 PDF 直链 + AoPS + Big Fat Notebook 等）
3. 中国小学/初中/高中核心教材（人教版/统编版主科，支持 PDF）
4. 西西弗书店常销与定制书精选补充（对接现有豆瓣 Top 250 + 经典队列）
"""

import json
import sys
import time
from pathlib import Path
from typing import Dict, List
import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
from src.config import Config
from tools.build_top1000_queue import load_nas_calibre_titles, is_owned, normalize_title


# 1. 显示技术与半导体显示核心专著（最高优先级 3000+，支持 PDF+EPUB）
DISPLAY_TECH_BOOKS = [
    ("柔性显示技术", "闫晓林", 3500),
    ("OLED显示技术", "黄春辉", 3490),
    ("平板显示技术", "应根裕", 3480),
    ("TFT-LCD原理与设计", "马群刚", 3470),
    ("液晶显示技术", "田民波", 3460),
    ("半导体器件物理", "施敏", 3450),
    ("现代显示技术", "田民波", 3440),
    ("有机电致发光材料与器件", "黄维", 3430),
    ("Micro-LED显示技术", "", 3420),
    ("量子点显示技术", "", 3410),
    ("OLED Fundamentals: Materials, Devices, and Processing of Organic Light-Emitting Diodes", "Daniel J. Gaspar", 3400),
    ("Organic Light-Emitting Materials and Devices", "Zhigang Rick Li", 3390),
    ("Flexible Flat Panel Displays", "Gregory P. Crawford", 3380),
    ("Introduction to Flat Panel Displays", "Jiun-Haw Lee", 3370),
    ("Fundamentals of Liquid Crystal Devices", "Deng-Ke Yang", 3360),
    ("Active Matrix Liquid Crystal Displays", "Willem den Boer", 3350),
    ("Physics of Organic Semiconductors", "Wolfgang Brütting", 3340),
    ("OLED Displays and Lighting", "Alastair Buckley", 3330),
    ("MicroLEDs", "Hongxing Jiang", 3320),
    ("Display Systems: Design and Applications", "Lindsay W. MacDonald", 3310),
    ("Handbook of Visual Display Technology", "Janglin Chen", 3300),
    ("Liquid Crystal Displays: Addressing Schemes and Electro-Optical Effects", "Ernst Lueder", 3290),
    ("Color Appearance Models", "Mark D. Fairchild", 3280),
    ("Physics of Semiconductor Devices", "Simon M. Sze", 3270),
    ("Organic Electronics: Physics, Materials and Applications", "Hagen Klauk", 3260),
    ("Quantum Dot Displays", "", 3250),
    ("Thin-Film Transistors", "Cherie R. Kagan", 3240),
    ("High Dynamic Range Imaging", "Erik Reinhard", 3230),
]

# 2. 美国小学 / 初中 / 高中 (K-12) 经典必读教材（支持 PDF+EPUB）
US_K12_BOOKS = [
    # 初中神级通识教材系列 (Big Fat Notebook)
    ("Everything You Need to Ace Math in One Big Fat Notebook", "Ouida Newton", 2900),
    ("Everything You Need to Ace Science in One Big Fat Notebook", "Michael Geisen", 2895),
    ("Everything You Need to Ace World History in One Big Fat Notebook", "Ximena Vengoechea", 2890),
    ("Everything You Need to Ace American History in One Big Fat Notebook", "Philip Bigler", 2885),
    ("Everything You Need to Ace English Language Arts in One Big Fat Notebook", "Jen Haberling", 2880),
    ("Everything You Need to Ace Computer Science and Coding in One Big Fat Notebook", "Grant Smith", 2875),
    # 高中神级通识教材系列
    ("Everything You Need to Ace Geometry in One Big Fat Notebook", "Christy Needham", 2870),
    ("Everything You Need to Ace Chemistry in One Big Fat Notebook", "Jennifer Swanson", 2865),
    ("Everything You Need to Ace Biology in One Big Fat Notebook", "Matthew Brown", 2860),
    ("Everything You Need to Ace Pre-Algebra and Algebra I in One Big Fat Notebook", "Jason Wang", 2855),
    # 美国中小学王牌数学 (AoPS / Beast Academy / Saxon)
    ("Prealgebra", "Richard Rusczyk", 2850),
    ("Introduction to Algebra", "Richard Rusczyk", 2845),
    ("Introduction to Geometry", "Richard Rusczyk", 2840),
    ("Introduction to Counting and Probability", "David Patrick", 2835),
    ("Introduction to Number Theory", "Mathew Crawford", 2830),
    # 美国高中理科三大圣经
    ("Conceptual Physics", "Paul G. Hewitt", 2825),
    ("Campbell Biology", "Lisa A. Urry", 2820),
    ("Chemistry: The Central Science", "Theodore E. Brown", 2815),
    ("Calculus: Early Transcendentals", "James Stewart", 2810),
    # 美国小学经典阅读与写作
    ("What Your First Grader Needs to Know", "E. D. Hirsch", 2805),
    ("What Your Second Grader Needs to Know", "E. D. Hirsch", 2800),
    ("What Your Third Grader Needs to Know", "E. D. Hirsch", 2795),
    ("What Your Fourth Grader Needs to Know", "E. D. Hirsch", 2790),
    ("What Your Fifth Grader Needs to Know", "E. D. Hirsch", 2785),
    ("What Your Sixth Grader Needs to Know", "E. D. Hirsch", 2780),
    ("Spectrum Math Workbook Grade 3", "Spectrum", 2775),
    ("Spectrum Math Workbook Grade 5", "Spectrum", 2770),
    ("Reading Wonders Literature Anthology Grade 3", "McGraw-Hill", 2765),
    ("Reading Wonders Literature Anthology Grade 5", "McGraw-Hill", 2760),
]

# 3. 中国小学 / 初中 / 高中核心统编人教版教材（支持 PDF）
CN_K12_BOOKS = [
    ("义务教育教科书 数学 一年级上册", "人民教育出版社", 2700),
    ("义务教育教科书 语文 一年级上册", "人民教育出版社", 2695),
    ("义务教育教科书 数学 三年级上册", "人民教育出版社", 2690),
    ("义务教育教科书 语文 三年级上册", "人民教育出版社", 2685),
    ("义务教育教科书 英语 三年级上册", "人民教育出版社", 2680),
    ("义务教育教科书 数学 六年级上册", "人民教育出版社", 2675),
    ("义务教育教科书 语文 六年级上册", "人民教育出版社", 2670),
    ("义务教育教科书 数学 七年级上册", "人民教育出版社", 2665),
    ("义务教育教科书 语文 七年级上册", "人民教育出版社", 2660),
    ("义务教育教科书 物理 八年级上册", "人民教育出版社", 2655),
    ("义务教育教科书 化学 九年级上册", "人民教育出版社", 2650),
    ("普通高中教科书 数学 必修 第一册", "人民教育出版社", 2645),
    ("普通高中教科书 物理 必修 第一册", "人民教育出版社", 2640),
    ("普通高中教科书 化学 必修 第一册", "人民教育出版社", 2635),
    ("普通高中教科书 语文 必修 上册", "人民教育出版社", 2630),
    ("普通高中教科书 英语 必修 第一册", "人民教育出版社", 2625),
    ("普通高中教科书 生物学 必修1 分子与细胞", "人民教育出版社", 2620),
    ("普通高中教科书 中外历史纲要 上", "人民教育出版社", 2615),
    ("普通高中教科书 地理 必修 第一册", "人民教育出版社", 2610),
]

# 4. 西西弗书店高人气常销/推石定制精选书目代表（补充豆瓣 Top 250 之外的西西弗高频榜）
SISYPHE_CURATED_BOOKS = [
    ("西西弗神话", "阿尔贝·加缪", 2200),
    ("长安的荔枝", "马伯庸", 2195),
    ("太白金星有点烦", "马伯庸", 2190),
    ("食南之徒", "马伯庸", 2185),
    ("法治的细节", "罗翔", 2180),
    ("圆圈正义", "罗翔", 2175),
    ("被讨厌的勇气", "岸见一郎", 2170),
    ("幸福的勇气", "岸见一郎", 2165),
    ("蛤蟆先生去看心理医生", "罗伯特·戴博德", 2160),
    ("置身事内", "兰小欢", 2155),
    ("翦商", "李硕", 2150),
    ("可能性的艺术", "刘瑜", 2145),
    ("也许你该找个人聊聊", "洛莉·戈特利布", 2140),
    ("纳瓦尔宝典", "埃里克·乔根森", 2135),
    ("认知觉醒", "周岭", 2130),
    ("金钱心理学", "摩根·豪泽尔", 2125),
    ("芯片战争", "克里斯·米勒", 2120),
    ("底层逻辑", "刘润", 2115),
    ("额尔古纳河右岸", "迟子建", 2110),
    ("我的阿勒泰", "李娟", 2105),
    ("遥远的向日葵地", "李娟", 2100),
    ("冬牧场", "李娟", 2095),
    ("一句顶一万句", "刘震云", 2090),
    ("第七天", "余华", 2085),
    ("文城", "余华", 2080),
    ("许三观卖血记", "余华", 2075),
    ("生死疲劳", "莫言", 2070),
    ("丰乳肥臀", "莫言", 2065),
    ("尘埃落定", "阿来", 2060),
    ("长恨歌", "王安忆", 2055),
    ("繁花", "金宇澄", 2050),
    ("人世间", "梁晓声", 2045),
    ("主角", "陈彦", 2040),
    ("北上", "徐则臣", 2035),
    ("千里江山图", "孙甘露", 2030),
    ("悉达多", "赫尔曼·黑塞", 2025),
    ("荒原狼", "赫尔曼·黑塞", 2020),
    ("德米安", "赫尔曼·黑塞", 2015),
    ("局外人", "阿尔贝·加缪", 2010),
    ("鼠疫", "阿尔贝·加缪", 2005),
]


def fetch_openstax_k12_ap() -> List[Dict]:
    """拉取 OpenStax 美国官方免费高清 K-12 / AP 核心教材直链（0 Z-Lib 配额消耗）"""
    results = []
    try:
        r = requests.get(
            "https://openstax.org/apps/cms/api/v2/pages/?type=books.Book&fields=title,slug,high_resolution_pdf_url&limit=100",
            timeout=20,
        )
        if r.status_code != 200:
            return []
        keywords = [
            "high school", "algebra 1", "prealgebra", "elementary algebra",
            "precalculus", "calculus volume 1", "ap physics", "biology for ap",
            "chemistry 2e", "u.s. history", "world history", "astronomy 2e",
            "psychology 2e", "principles of economics", "american government 3e",
        ]
        for idx, it in enumerate(r.json().get("items", [])):
            title = (it.get("title") or "").strip()
            pdf_url = it.get("high_resolution_pdf_url") or ""
            if not title or not pdf_url:
                continue
            tl = title.lower()
            if any(k in tl for k in keywords):
                results.append({
                    "title": f"{title} (OpenStax)",
                    "author": "OpenStax (Rice University)",
                    "rating": 9.5,
                    "category": "美国教材-OpenStax官方免费",
                    "source_tag": "us_textbook",
                    "priority": 3600 - idx,  # 免配额直链最优先
                    "allow_pdf": True,
                    "direct_url": pdf_url,
                    "direct_source": "OpenStax Official PDF",
                    "status": "pending",
                    "attempts": 0,
                })
    except Exception as e:
        print(f"[!] OpenStax 拉取异常: {e}")
    return results


def main():
    queue_file = Config.DATA_DIR / "classic_queue.json"
    if queue_file.exists():
        with open(queue_file, "r", encoding="utf-8") as f:
            qdata = json.load(f)
    else:
        qdata = {"updated_at": int(time.time()), "total_curated": 0, "already_owned": 0, "missing_count": 0, "queue": []}

    queue = qdata.get("queue", [])
    existing_norms = {normalize_title(x["title"]) for x in queue if x.get("title")}
    owned_set = load_nas_calibre_titles()

    added_stats = {"display": 0, "openstax": 0, "us_k12": 0, "cn_k12": 0, "sisyphe": 0}

    def try_add(entry: Dict, stat_key: str):
        norm = normalize_title(entry["title"])
        if not norm or norm in existing_norms:
            return
        if is_owned(entry["title"], owned_set):
            return
        existing_norms.add(norm)
        queue.append(entry)
        added_stats[stat_key] += 1

    # 1. OpenStax 美国官方免费高清 K-12/AP 教材（0配额直链）
    for item in fetch_openstax_k12_ap():
        try_add(item, "openstax")

    # 2. 显示技术与半导体显示专著
    for title, author, prio in DISPLAY_TECH_BOOKS:
        try_add({
            "title": title, "author": author, "rating": 9.2,
            "category": "专业-显示技术", "source_tag": "display_tech",
            "priority": prio, "allow_pdf": True, "status": "pending", "attempts": 0,
        }, "display")

    # 3. 美国小学/初中/高中经典教材
    for title, author, prio in US_K12_BOOKS:
        try_add({
            "title": title, "author": author, "rating": 9.0,
            "category": "美国K12教材", "source_tag": "us_textbook",
            "priority": prio, "allow_pdf": True, "status": "pending", "attempts": 0,
        }, "us_k12")

    # 4. 中国小学/初中/高中人教版教材
    for title, author, prio in CN_K12_BOOKS:
        try_add({
            "title": title, "author": author, "rating": 9.0,
            "category": "中国K12教材", "source_tag": "cn_textbook",
            "priority": prio, "allow_pdf": True, "status": "pending", "attempts": 0,
        }, "cn_k12")

    # 5. 西西弗书店常销精选
    for title, author, prio in SISYPHE_CURATED_BOOKS:
        try_add({
            "title": title, "author": author, "rating": 8.8,
            "category": "西西弗精选", "source_tag": "sisyphe_top",
            "priority": prio, "allow_pdf": False, "status": "pending", "attempts": 0,
        }, "sisyphe")

    # 按优先级降序排列
    queue.sort(key=lambda x: (-x.get("priority", 0), -x.get("rating", 0)))
    qdata["queue"] = queue
    qdata["updated_at"] = int(time.time())
    qdata["missing_count"] = sum(1 for x in queue if x.get("status") == "pending")

    with open(queue_file, "w", encoding="utf-8") as f:
        json.dump(qdata, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 56)
    print("✅ 四大专属专题书单已查重并高优先级注入队列！")
    print(f"• 美国 OpenStax 官方免费高清教材（免配额直链）: +{added_stats['openstax']} 本")
    print(f"• 显示技术与半导体显示专著（PDF+EPUB）: +{added_stats['display']} 本")
    print(f"• 美国 K-12（小学/初中/高中）经典教材: +{added_stats['us_k12']} 本")
    print(f"• 中国小学/初中/高中人教版核心教材: +{added_stats['cn_k12']} 本")
    print(f"• 西西弗书店常销精选补充: +{added_stats['sisyphe']} 本")
    print(f"• 当前总待补静默队列: {qdata['missing_count']} 本")
    print("=" * 56)


if __name__ == "__main__":
    main()
