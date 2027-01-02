import os
from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

class Config:
    # 意图捕获源 (豆瓣 / Goodreads / Bangumi / 自定义 RSS / Webhook)
    DOUBAN_USER_ID = os.getenv("DOUBAN_USER_ID", "").strip()
    GOODREADS_USER_ID = os.getenv("GOODREADS_USER_ID", "").strip()
    BANGUMI_USER_ID = os.getenv("BANGUMI_USER_ID", "").strip()
    CUSTOM_RSS_URLS = [u.strip() for u in os.getenv("CUSTOM_RSS_URLS", "").split(",") if u.strip()]
    WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "").strip()
    CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "600"))

    # 邮件分发目标与凭据
    TARGET_EMAIL = os.getenv("TARGET_EMAIL", "").strip()
    SMTP_SERVER = os.getenv("SMTP_SERVER", "").strip()
    SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
    SMTP_USER = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()

    # 群晖 NAS / Calibre 配置 (可选)
    NAS_SSH_HOST = os.getenv("NAS_SSH_HOST", "").strip()
    NAS_CALIBRE_ROOT = os.getenv("NAS_CALIBRE_ROOT", "").strip()
    NAS_CALIBRE_DB = os.getenv("NAS_CALIBRE_DB", "").strip()
    NAS_INBOX_DIR = os.getenv("NAS_INBOX_DIR", "").strip()
    NAS_PUSH_DIR = os.getenv("NAS_PUSH_DIR", "").strip()

    # Calibre-Web 自动上传入库 API 配置 (推荐，零并发锁表风险)
    CALIBRE_WEB_URL = os.getenv("CALIBRE_WEB_URL", "").strip().rstrip("/")
    CALIBRE_WEB_USER = os.getenv("CALIBRE_WEB_USER", "").strip()
    CALIBRE_WEB_PASS = os.getenv("CALIBRE_WEB_PASS", "").strip()
    NAS_SHELF_SYNC_SCRIPT = os.getenv("NAS_SHELF_SYNC_SCRIPT", "").strip()

    # 私有追踪器 (PT: 聆音 Soulvoice) 与群晖 Transmission 自动下载保种配置 (可选)
    ENABLE_SOULVOICE_PT = os.getenv("ENABLE_SOULVOICE_PT", "true").lower() == "true"
    SOULVOICE_URL = os.getenv("SOULVOICE_URL", "https://pt.soulvoice.club").strip().rstrip("/")
    SOULVOICE_COOKIE = os.getenv("SOULVOICE_COOKIE", "").strip()
    SOULVOICE_UA = os.getenv("SOULVOICE_UA", "").strip()
    TRANSMISSION_URL = os.getenv("TRANSMISSION_URL", "").strip()
    TRANSMISSION_USER = os.getenv("TRANSMISSION_USER", "").strip()
    TRANSMISSION_PASS = os.getenv("TRANSMISSION_PASS", "").strip()
    TRANSMISSION_BOOK_DIR = os.getenv("TRANSMISSION_BOOK_DIR", "/downloads/readflow_books").strip()
    TRANSMISSION_HOST_BOOK_DIR = os.getenv("TRANSMISSION_HOST_BOOK_DIR", "/volume1/video/downloads/readflow_books").strip()

    # 多检索源与网络
    ZLIB_EMAIL = os.getenv("ZLIB_EMAIL", "").strip()
    ZLIB_PASSWORD = os.getenv("ZLIB_PASSWORD", "").strip()
    ZLIB_USER_ID = os.getenv("ZLIB_USER_ID", "").strip()
    ZLIB_USER_KEY = os.getenv("ZLIB_USER_KEY", "").strip()
    ZLIB_DOMAIN = os.getenv("ZLIB_DOMAIN", "z-library.sk").strip()
    ZLIB_BACKUP_DOMAINS = [
        d.strip() for d in os.getenv(
            "ZLIB_BACKUP_DOMAINS",
            "z-lib.gs,z-library.do,z-lib.is,singlelogin.re,z-lib.id,1lib.sk"
        ).split(",") if d.strip()
    ]
    HTTP_PROXY = os.getenv("HTTP_PROXY") or os.getenv("http_proxy") or ""
    # Anna's Archive 已于 2026-12-16 正式关停，默认关闭避免无谓超时
    ENABLE_ANNAS_ARCHIVE = os.getenv("ENABLE_ANNAS_ARCHIVE", "false").lower() == "true"
    ENABLE_LIBGEN = os.getenv("ENABLE_LIBGEN", "true").lower() == "true"
    ENABLE_STANDARD_EBOOKS = os.getenv("ENABLE_STANDARD_EBOOKS", "true").lower() == "true"
    ENABLE_GUTENBERG = os.getenv("ENABLE_GUTENBERG", "true").lower() == "true"
    ENABLE_OPEN_LIBRARY = os.getenv("ENABLE_OPEN_LIBRARY", "true").lower() == "true"

    # 日志文件路径 (可选)
    LOG_FILE = os.getenv("LOG_FILE", "").strip()

    # 数据与缓存
    DATA_DIR = Path(__file__).parent.parent / "data"
    CACHE_DIR = Path(__file__).parent.parent / "cache"

Config.DATA_DIR.mkdir(parents=True, exist_ok=True)
Config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
