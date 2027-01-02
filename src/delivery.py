import os
import re
import shutil
import smtplib
import subprocess
from pathlib import Path
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email.mime.text import MIMEText
from email.header import Header
from email import encoders
import requests
from src.config import Config

MAX_ATTACH_SIZE = 24 * 1024 * 1024  # 24MB 阈值防爆

def send_email(epub_path: str, book_title: str, target: str) -> bool:
    """邮件静默分发：优先标准 SMTP 本地直发，带群晖 NAS 远程协同兼容"""
    if not target or not epub_path:
        return False

    # 优先使用配置的标准 SMTP
    if Config.SMTP_SERVER and Config.SMTP_USER and Config.SMTP_PASSWORD:
        return _send_local_smtp(epub_path, book_title, target)

    # 远程 NAS 协同发信
    if Config.NAS_SSH_HOST:
        return _send_via_nas(epub_path, book_title, target)

    print("[!] 尚未配置 SMTP 或 NAS 发信通道，跳过邮件推送。")
    return False

def _send_local_smtp(epub_path: str, book_title: str, target: str) -> bool:
    if not os.path.exists(epub_path):
        return False

    file_size = os.path.getsize(epub_path)
    msg = MIMEMultipart()
    msg["From"] = Config.SMTP_USER
    msg["To"] = target
    msg["Subject"] = Header(f"【ReadFlow 图书推送】《{book_title}》", "utf-8").encode()

    if file_size > MAX_ATTACH_SIZE:
        size_mb = file_size / (1024 * 1024)
        body = f"你好！您想读的书籍《{book_title}》已准备就绪。\n\n⚠️ 提示：该书体积为 {size_mb:.1f} MB（超出邮箱附件 25MB 上限），已存入私有云书库。"
        msg.attach(MIMEText(body, "plain", "utf-8"))
    else:
        body = f"你好！您想读的书籍《{book_title}》已准备就绪，附件为最新 EPUB 版本，请在阅读设备查收。"
        msg.attach(MIMEText(body, "plain", "utf-8"))

        with open(epub_path, "rb") as f:
            part = MIMEBase("application", "epub+zip")
            part.set_payload(f.read())
        encoders.encode_base64(part)

        # RFC 2047 双重 Base64 编码，彻底消灭 noname 乱码
        basename = os.path.basename(epub_path)
        encoded_name = Header(basename, "utf-8").encode()
        part.add_header("Content-Disposition", f'attachment; filename="{encoded_name}"')
        part.add_header("Content-Type", "application/epub+zip", name=("utf-8", "", basename))
        msg.attach(part)

    print(f"[*] 正在通过 SMTP ({Config.SMTP_SERVER}:{Config.SMTP_PORT}) 发送《{book_title}》至 {target} ...")
    try:
        if Config.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(Config.SMTP_SERVER, Config.SMTP_PORT, timeout=30) as server:
                server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
                server.sendmail(Config.SMTP_USER, [target], msg.as_string())
        else:
            with smtplib.SMTP(Config.SMTP_SERVER, Config.SMTP_PORT, timeout=30) as server:
                server.starttls()
                server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
                server.sendmail(Config.SMTP_USER, [target], msg.as_string())
        print(f"[+] 邮件已成功送达 {target}！")
        return True
    except Exception as e:
        print(f"[!] SMTP 邮件发送失败: {e}")
        return False

def _send_via_nas(epub_path: str, book_title: str, target: str) -> bool:
    remote_path = epub_path
    if not epub_path.startswith("/volume1"):
        file_name = os.path.basename(epub_path)
        remote_path = f"/tmp/{file_name}"
        try:
            with open(epub_path, "rb") as f:
                subprocess.run(["ssh", Config.NAS_SSH_HOST, f"cat > \"{remote_path}\""], input=f.read(), check=True)
        except Exception as e:
            print(f"[!] 上传发信临时文件失败: {e}")
            return False

    remote_script = os.getenv("NAS_MAILER_SCRIPT") or (str(Path(Config.NAS_CALIBRE_ROOT).parent / "send_book_mail.py") if Config.NAS_CALIBRE_ROOT else "~/Books/send_book_mail.py")
    cmd = ["ssh", Config.NAS_SSH_HOST, f"python3 \"{remote_script}\" \"{remote_path}\" \"{book_title}\" \"{target}\""]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=35)
        if res.returncode == 0:
            print(f"[+] 邮件已成功发送至 {target}！")
            return True
        else:
            print(f"[!] 邮件发送报错: {res.stderr}")
            return False
    except Exception as e:
        print(f"[!] 邮件发送异常: {e}")
        return False

def _extract_csrf_token(html: str) -> str:
    """从 Calibre-Web 页面提取 Flask-WTF csrf_token"""
    m = re.search(r'name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m2 = re.search(r'value=["\']([^"\']+)["\'][^>]*name=["\']csrf_token["\']', html)
    return m2.group(1) if m2 else ""


def _upload_to_calibre_web(epub_path: str, book_title: str) -> bool:
    """通过 Calibre-Web 官方 /upload 接口直接安全入库（零 SQLite 锁表风险）"""
    base_url = (os.getenv("CALIBRE_WEB_URL", "") or Config.CALIBRE_WEB_URL).strip().rstrip("/")
    username = (os.getenv("CALIBRE_WEB_USER", "") or Config.CALIBRE_WEB_USER).strip()
    password = (os.getenv("CALIBRE_WEB_PASS", "") or Config.CALIBRE_WEB_PASS).strip()

    if not base_url or not username or not password:
        return False
    if not os.path.exists(epub_path):
        return False

    try:
        sess = requests.Session()
        # 内网访问 Calibre-Web 不走代理
        sess.trust_env = False
        verify_env = os.getenv("CALIBRE_WEB_VERIFY_SSL", "").strip().lower()
        if verify_env in ("0", "false", "no"):
            sess.verify = False
        elif verify_env in ("1", "true", "yes"):
            sess.verify = True
        elif base_url.startswith("https://") and re.match(r"^https://(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.|localhost)", base_url):
            sess.verify = False
        if not sess.verify:
            requests.packages.urllib3.disable_warnings()
        headers = {
            "User-Agent": "ReadFlow/1.0 (+https://github.com/P-bit-display/readflow)"
        }

        # 1. 拉取登录页获取 CSRF Token
        login_url = f"{base_url}/login"
        r_get = sess.get(login_url, headers=headers, timeout=15)
        if r_get.status_code != 200:
            print(f"[!] Calibre-Web 登录页访问失败: HTTP {r_get.status_code}")
            return False

        csrf_token = _extract_csrf_token(r_get.text)
        login_data = {
            "username": username,
            "password": password,
            "next": "/",
            "remember_me": "on",
            "submit": "",
        }
        if csrf_token:
            login_data["csrf_token"] = csrf_token

        r_login = sess.post(login_url, data=login_data, headers=headers, timeout=15, allow_redirects=True)
        if "/login" in r_login.url and "Wrong Username or Password" in r_login.text:
            print("[!] Calibre-Web 登录失败：用户名或密码错误，请检查 CALIBRE_WEB_USER / CALIBRE_WEB_PASS。")
            return False

        # 2. 获取登录后首页最新的 CSRF Token
        upload_csrf = _extract_csrf_token(r_login.text)
        if not upload_csrf:
            r_home = sess.get(f"{base_url}/", headers=headers, timeout=15)
            upload_csrf = _extract_csrf_token(r_home.text) or csrf_token

        # 3. 上传 EPUB 到 /upload
        upload_url = f"{base_url}/upload"
        upload_headers = {
            **headers,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{base_url}/",
        }
        if upload_csrf:
            upload_headers["X-CSRFToken"] = upload_csrf

        filename = os.path.basename(epub_path)
        ext = os.path.splitext(filename)[1].lower()
        mime_type = "application/pdf" if ext == ".pdf" else "application/epub+zip"
        form_data = {"csrf_token": upload_csrf} if upload_csrf else {}

        print(f"[*] 正在通过 Calibre-Web API 直接入库《{book_title}》({base_url}) ...")
        with open(epub_path, "rb") as f:
            files = {"btn-upload": (filename, f, mime_type)}
            r_up = sess.post(upload_url, data=form_data, files=files, headers=upload_headers, timeout=180)

        if r_up.status_code in (200, 302):
            book_loc = ""
            try:
                j = r_up.json()
                book_loc = j.get("location", "")
            except Exception:
                pass
            print(f"[+] Calibre-Web 直接入库成功！{f'({book_loc})' if book_loc else ''}")
            return True
        else:
            print(f"[!] Calibre-Web 上传返回 HTTP {r_up.status_code}: {r_up.text[:200]}")
            return False
    except Exception as e:
        print(f"[!] Calibre-Web API 入库异常: {e}")
        return False


def _trigger_nas_chinese_shelf_sync():
    """后台异步增量刷新 NAS 上的中文分类硬链接书架（不阻塞主流程）"""
    if not Config.NAS_SSH_HOST:
        return
    script_path = (
        os.getenv("NAS_SHELF_SYNC_SCRIPT", "")
        or Config.NAS_SHELF_SYNC_SCRIPT
        or (str(Path(Config.NAS_CALIBRE_ROOT).parent / "sync_chinese_shelf.py") if Config.NAS_CALIBRE_ROOT else "")
    )
    if not script_path:
        return
    try:
        # 使用 nohup 后台增量同步，瞬间返回不拖慢交付
        remote_cmd = f"[ -f \"{script_path}\" ] && nohup python3 \"{script_path}\" >/dev/null 2>&1 &"
        subprocess.Popen(["ssh", Config.NAS_SSH_HOST, remote_cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("[+] 已在后台触发中文分类书架增量刷新！")
    except Exception:
        pass


def ingest_to_calibre(epub_path: str, book_title: str) -> bool:
    """数字资产入库：优先通过 Calibre-Web API 直接入主库，同时同步至最新推送网盘"""
    if not epub_path:
        return False

    clean_title = book_title.replace("/", "_").replace("\\", "_")
    file_name = os.path.basename(epub_path)
    is_new_download = not epub_path.startswith("/volume1")

    # 1. 优先尝试 Calibre-Web API 直接归档入主库（仅针对新下载的外部图书）
    api_ingested = False
    if is_new_download:
        api_ingested = _upload_to_calibre_web(epub_path, book_title)
        if api_ingested:
            _trigger_nas_chinese_shelf_sync()

    # 2. 远程 NAS 协同（同步至最新推送网盘，若 API 未配置/失败则回退到 05-inbox 保底）
    if Config.NAS_SSH_HOST:
        target_push_path = f"{Config.NAS_PUSH_DIR}/{clean_title}.epub" if Config.NAS_PUSH_DIR else ""
        if is_new_download:
            if not api_ingested:
                remote_inbox_path = f"{Config.NAS_INBOX_DIR}/{file_name}" if Config.NAS_INBOX_DIR else f"/tmp/{file_name}"
                try:
                    with open(epub_path, "rb") as f:
                        subprocess.run(["ssh", Config.NAS_SSH_HOST, f"cat > \"{remote_inbox_path}\""], input=f.read(), check=True)
                    print(f"[+] 新书已上传至 NAS 入库收件箱 (保底): {remote_inbox_path}")
                except Exception as e:
                    print(f"[!] 上传 NAS 收件箱跳过: {e}")

            if target_push_path:
                try:
                    with open(epub_path, "rb") as f:
                        subprocess.run(
                            ["ssh", Config.NAS_SSH_HOST, f"cat > \"{target_push_path}\" && chmod 666 \"{target_push_path}\""],
                            input=f.read(),
                            check=True
                        )
                    print(f"[+] 已同步至网盘目录: {target_push_path}")
                except Exception as e:
                    print(f"[!] 同步网盘目录失败: {e}")
        else:
            if target_push_path:
                try:
                    subprocess.run(["ssh", Config.NAS_SSH_HOST, f"cp \"{epub_path}\" \"{target_push_path}\" && chmod 666 \"{target_push_path}\""], check=True)
                    print(f"[+] 已同步副本至网盘目录: {target_push_path}")
                except Exception:
                    pass
        return True

    # 3. 本地 / Docker 目录模式
    if not api_ingested and Config.NAS_INBOX_DIR and os.path.exists(Config.NAS_INBOX_DIR):
        try:
            shutil.copy2(epub_path, Path(Config.NAS_INBOX_DIR) / f"{clean_title}.epub")
            print("[+] 本地已归档至收件箱目录")
        except Exception:
            pass

    if Config.NAS_PUSH_DIR and os.path.exists(Config.NAS_PUSH_DIR):
        try:
            shutil.copy2(epub_path, Path(Config.NAS_PUSH_DIR) / f"{clean_title}.epub")
            print("[+] 本地已归档至推送目录")
        except Exception:
            pass

    return True

    return True
