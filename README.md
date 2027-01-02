# 📖 ReadFlow

> **Universal Zero-UI Book Acquisition & Delivery Engine**  
> *在豆瓣或 Goodreads 随手点「想读」，电子书自动多源搜寻、入库群晖 NAS / Calibre 并秒级送达你的电纸书与邮箱！*

<p align="center">
  <img src="https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square" alt="License" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-brightgreen.svg?style=flat-square" alt="Python" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED.svg?style=flat-square&logo=docker&logoColor=white" alt="Docker" />
  <img src="https://img.shields.io/badge/WebUI-Apple%20Dark-black.svg?style=flat-square" alt="WebUI" />
  <img src="https://img.shields.io/badge/PRs-Welcome-brightgreen.svg?style=flat-square" alt="PRs Welcome" />
</p>

<p align="center">
  <img src="docs/images/dashboard.png" alt="ReadFlow WebUI Bento Dashboard" width="95%" />
</p>

---

## 💡 为什么需要 ReadFlow？

传统的找书与传书体验繁琐且充满摩擦力：
```text
手机刷到好书 ➔ 复制书名 ➔ 打开网页搜索资源 ➔ 鉴别真伪与广告弹窗 ➔ 下载 EPUB ➔ 找数据线/网盘/传输网页 ➔ 导入电纸书 ➔ 手动整理书架
```
**在这个跨越 7 个环节、多台设备的过程中，绝大多数阅读兴趣都被繁琐的操作消磨殆尽。**

### ReadFlow 的第一性原理（First Principles）：
1. **零摩擦意图捕捉（Zero-UI Intent Capture）**：人在做决策的一瞬间动作最自然。手机豆瓣随手点击「想读」，或在 Goodreads 随手标记「Want to Read」，流程即刻全自动触发。
2. **静默软件哲学（Quiet Software）**：无需机器人繁琐汇报，不打扰你的专注。**当你拿起电纸书（汉王/Kindle/文石）或打开邮箱看到推送时，书已经静静躺在你的原生书架上了**。
3. **双重安全网资产闭环**：
   * **资产终身归档**：新书自动录入群晖 NAS / Calibre，永久保存原生元数据，防网络失效与平台下架。
   * **最后一公里直达**：利用 RFC 2047 兼容编码邮件自动推送，电纸书开机即读。

---

## 🏗️ 架构流向图

```mermaid
flowchart TD
    subgraph Intent["1. 多源意图捕获层 (Intent Capture)"]
        D["🇨🇳 豆瓣 (Douban)<br/>个人「想读」书单"] 
        G["🌐 Goodreads<br/>个人「Want to Read」"]
        B["🌸 Bangumi (番组计划)<br/>ACG/轻小说「想读」书单"]
        R["📡 自定义图书 RSS<br/>微信读书/少数派/个人书单"]
        K["📱 iOS 快捷指令 / Webhook<br/>手机一键分享即刻传书"]
        W["🖥️ WebUI 即时点播<br/>无需标记，即搜即投"]
    end

    subgraph Resolution["2. 实体消歧与规范化 (Entity Resolution)"]
        E["提取图书标题 / 作者 / 语言偏好<br/>24h智能冷却与去重哈希校验"]
    end

    subgraph Waterfall["3. 聚合书源瀑布流 (Fulfillment Waterfall Chain)"]
        direction TB
        S0["Priority 0: 群晖 NAS / 本地 Calibre 藏书库<br/>(0ms 远程查重，直接搬运)"]
        S1["Priority 1: 合法开放获取与官方教材矩阵 (0 配额)<br/>(ChinaTextbook / OpenStax / LibreTexts / Core Knowledge /<br/>OpenAlex OA / 书格 / 维基文库 / Standard Ebooks / 古腾堡 / IA / arXiv)"]
        S2["Priority 2: Z-Library<br/>(多镜像自动故障转移 + 50ms PoW + 严格标题/蜜罐过滤)"]
        S3["Priority 3: Library Genesis (Libgen)<br/>(外文原版与学术专著兜底)"]
    end

    subgraph Delivery["4. 终端交付与资产入库 (Quiet Delivery)"]
        CW["🏛️ Calibre-Web /upload API 直传<br/>零锁表直入主库 + 自动增量刷新中文硬链接书架"]
        Mail["📬 邮件直推 (RFC 2047 MIME 编码)<br/>直达汉王 / Kindle / 文石 / 常用邮箱 (策展模式静默不发邮件)"]
    end

    D --> E
    G --> E
    B --> E
    R --> E
    K --> E
    W --> E

    E --> S0
    S0 -- 未命中 --> S1
    S1 -- 未命中 --> S2
    S2 -- 未命中 --> S3

    S0 -- 命中已有原档 --> Delivery
    S1 -- 成功下载 EPUB/PDF --> Delivery
    S2 -- 成功下载 EPUB/PDF --> Delivery
    S3 -- 成功下载 EPUB/PDF --> Delivery

    Delivery --> CW
    Delivery --> Mail
```

---

## ✨ 核心特性

- 📱 **6 大意图捕获来源**：
  * 原生适配 **豆瓣想读**、**Goodreads Want-to-Read**、**Bangumi 番组计划**、**自定义图书 RSS 订阅流**（如微信读书书架）、**iOS 快捷指令/Webhook 接口** 以及 **WebUI 即时找书**。
- 🔄 **Z-Library 多镜像站点故障转移与严格防错配校验**：
  * 支持主域名与备份站点池（`z-library.sk`、`1lib.sk`、`z-lib.gs`、`z-library.do` 等）智能调度，避开低命中镜像，内置纯 Python 快速 SHA-1 PoW 解算器（50ms 通过）。
  * 内置**主标题严格校验与蜜罐假卡片过滤器**，剥离括号宣传语与副标题进行精确比对，拦截“借《小王子》作者宣传语误下《夜航》”等模糊错配，同时支持专业书/教材自动放宽下载 PDF 并校验文件幻数（`PK\x03\x04` / `%PDF-`）。
- 📚 **TOP 1000 经典与专属专题自动策展（静默滴灌 + 热门新书雷达）**：
  * 内置每日**热门新书雷达**：自动追踪**豆瓣新书速递 / 一周热门（评分 ≥ 8.0）**、**微信读书新书榜 / 飙升榜**与 **Goodreads 热门英文新书**。
  * 按知名度优先级从 `data/classic_queue.json` 低速补齐缺失经典与专题队列（支持豆瓣 Top 250、西西弗精选、显示技术专著、中美 K-12 教材、作家全集等），纯静默归档不发邮件轰炸，受 `CURATOR_DAILY_ZLIB_LIMIT` 日配额保护。
  * 渠道超时/断连等暂时性故障不计入失败次数；未找到书目按 `TOP_RETRY_AFTER_DAYS` 天退避重试，最多 `TOP_MAX_RETRIES` 轮。
- 🌐 **20+ 合法开放获取书源与官方教材矩阵（0 配额限制）**：
  * **中国 K-12 教材**：`ChinaTextbook`（直连 `TapXWorld/ChinaTextbook` 开源仓库，本地缓存目录树、优先匹配人教/统编版并自动拼合大文件分片 PDF）。
  * **美国 K-12 / AP / 高校教材**：`OpenStax`（官方免费高清 PDF 直链）、`LibreTexts`（4,200+ 本开放 STEM 教材官方 API）、`Core Knowledge Foundation`（美国 K-8 免费彩印学生读本）、`Open Textbook Library`。
  * **科技与工程专著**：`OpenAlex OA Books`（聚合 MDPI Books / IntechOpen / SpringerOpen / Zenodo 等开放获取整本 PDF）、`OAPEN`、`DOAB`、`NCBI Bookshelf`、`arXiv`。
  * **中外公版与古籍**：**书格**（古籍/善本扫描 PDF）、**维基文库**（自动合并子页面并自建 EPUB）、**Wikibooks**、**Standard Ebooks**（校验真实 EPUB 幻数）、**Project Gutenberg**（支持中文简转繁检索）、**Internet Archive**、**Open Library**。
  * **ISBN 元数据增强**：用 Open Library / Google Books 按书名+作者自动补全 ISBN，提升检索精准度。
- 🏛️ **群晖 NAS / Calibre-Web 零锁表直传闭环**：
  * 支持远程 SSH 直查群晖 NAS 上的 `metadata.db`，已有图书零流量复用。
  * 支持直接对接 **Calibre-Web `/upload` 官方上传接口**（自动提取 CSRF Token，支持 EPUB 与 PDF），由 Calibre-Web 自身写入 `metadata.db`，**0 SQLite 并发锁表风险**，网页端与 OPDS 秒级可见；入库后后台自动触发中文硬链接书架增量刷新（未配置 API 时自动回退至 `/05-inbox` 保底）。
- 🧲 **私有电子书 PT 站（聆音 Club / NexusPHP）+ Transmission 自动下载保种联动**：
  * 原生支持检索聆音 Club 电子书专区（`special.php?cat=500`），精准匹配活种后通过 **Transmission JSON-RPC** 自动推送至群晖专用电子书目录下载。
  * **严守 PT 保种规则**：下载完成后自动提取 EPUB/PDF 上传至 Calibre-Web 入库，**原文件保留在 Transmission 持续做种**（绝不删种/防 H&R），且完全不消耗 Z-Library 每日配额。
- 🗂️ **零额外空间中文分类书架（Hardlink Mirror）**：
  * 内置 [`tools/sync_chinese_shelf.py`](tools/sync_chinese_shelf.py) 工具，利用 Linux / 群晖 Btrfs 底层硬链接（`os.link`）瞬间生成纯正中文「作者/书名.epub」目录树（如 `/Books/中文书架/`）。
  * **0 风险**，完全不破坏 Calibre 内部数据库与拼音目录映射；**0 额外磁盘占用**，便于在 Mac 访达（SMB）、手机网盘或群晖 File Station 中直接浏览阅读。
- 📬 **国内邮箱附件 100% 兼容（告别 noname）**：
  * 严格遵循 **RFC 2047 MIME Base64 规范** 对中文附件名进行双重编码，完美兼容网易 163、QQ 邮箱、Gmail、Outlook 等，在汉王、Kindle、文石设备上直接显示完整中文书名并自动上架。
- 📦 **大附件智能防爆降级**：
  * 单本图书体积超过 25MB 时，自动截断避免邮件退信，图书安全归入 NAS 书库并向设备发送纯文本提醒。
- 🖥️ **Apple 风格极简 Web 控制中心（WebUI）**：
  * **Bento Grid 仪表盘**：实时查看守护状态、即时任务步骤与呼吸灯、藏书量全景统计，以及 TOP 经典补齐队列的已入库 / 待补 / 未找到进度与分组明细。
  * **图书账本**：全量历史检索，支持快捷键 `/` 瞬时过滤。
  * **即时找书**：临时想看无需去豆瓣打标记，在网页直接搜书直达。
  * **配置中心**：全字段可视化热更新，采用原子写入保障配置安全。
  * **内置终端日志**：实时滚动查看守护日志。

---

## 🖥️ Web 控制中心一览

运行服务后，访问 `http://localhost:8765` 即可打开控制中心：

### 1. 实时概览（Apple Bento Grid 仪表盘）
动态呼吸灯脉冲、当前正在巡检/解密/投递进度、私有藏书量与多渠道命中占比统计。

<p align="center">
  <img src="docs/images/dashboard.png" alt="ReadFlow 实时概览仪表盘" width="92%" />
</p>

### 2. 图书账本（全量交付记录与即时过滤）
完整记录每本图书的来源渠道（豆瓣想读、Goodreads、快捷指令、番组计划）、命中资源、文件体积、目标邮箱及交付状态。支持按键 `/` 瞬时过滤搜索。

<p align="center">
  <img src="docs/images/history.png" alt="ReadFlow 历史账本" width="92%" />
</p>

### 3. 即时找书（即搜即投零等待）
临时想看好书无需打开豆瓣打标记，在控制中心输入书名或作者，后台自动走 6 级瀑布流检索并秒级推送到电纸书。

<p align="center">
  <img src="docs/images/manual_search.png" alt="ReadFlow 即时搜书" width="92%" />
</p>

### 4. 生产配置管理（全字段可视化与热生效）
可视化编辑豆瓣 ID、Goodreads ID、邮箱 SMTP、Z-Library 主域名与多备份站点池、群晖 NAS 路径等，配置原子化落盘并即时热重载。

<p align="center">
  <img src="docs/images/config.png" alt="ReadFlow 系统配置" width="92%" />
</p>

### 5. 实时运行日志（原生暗黑终端）
黑底终端极简设计，实时排查抓取、解密、下载与推送各环节底层输出。

<p align="center">
  <img src="docs/images/logs.png" alt="ReadFlow 运行日志" width="92%" />
</p>

---

## 🚀 详细安装与部署指南

### 前置准备
1. **Python 环境**：Python 3.10 及以上（若使用 Docker 或群晖套件，直接一键安装即可）。
2. **发信邮箱**：准备一个支持 SMTP 的邮箱（如网易 163 授权码、QQ 邮箱授权码、Gmail 应用专用密码）。
3. **电纸书收件邮箱**：汉王电纸书投递邮箱、Kindle 个人文档邮箱、或常用接收邮箱。

---

### 🤖 方式一：AI 编程助手一键全自动安装（最快最省心，强烈推荐！）

如果你正在使用 **Cursor、Claude Code、Windsurf、Cline、GitHub Copilot CLI 或任意支持终端执行的本地 AI Agent**，无需逐行敲命令！直接**复制下方这串提示词发给你的 AI 助手**，AI 将自动探测你的操作系统、拉取代码、构建虚拟环境、引导配置并启动守护进程：

> 💡 完整独立提示词文档亦可查阅：[docs/AI_INSTALL_PROMPT.md](docs/AI_INSTALL_PROMPT.md)

````markdown
请帮我在当前机器上全自动安装并常驻运行 ReadFlow（https://github.com/P-bit-display/readflow.git）：
1. 检测当前操作系统与环境（macOS / Linux / Windows / 群晖）。
2. 克隆代码仓库并建立 Python 虚拟环境，安装依赖 `requirements.txt`。
3. 询问并引导我配置 3 个核心参数（豆瓣数字 ID、电纸书接收邮箱、发信 SMTP 密码），原子化生成 `.env`。
4. 根据当前系统配置自启动守护进程（macOS 使用 LaunchAgent，Linux 使用 systemd，或 Docker 容器）。
5. 启动后检查 `http://localhost:8765/api/status` 确认服务存活，并向我展示 WebUI 链接。
````

---

### 🏛️ 方式二：群晖 NAS 原生套件安装（SPK 一键安装包）

专为群晖用户设计，**无需使用 Docker 或敲击 SSH 命令行**，支持 DSM 7.x 与 DSM 6.x：

> 💡 详见群晖套件专题文档：[docs/SYNOLOGY_INSTALL.md](docs/SYNOLOGY_INSTALL.md)

1. **准备 Python**：在群晖 **套件中心** 搜索安装官方 **Python 3** 套件。
2. **安装套件**：
   * 从 Releases 或 `dist/` 下载 `readflow_1.0.0_noarch.spk`。
   * 打开群晖 **套件中心** ➔ 点击右上角 **「手动安装」** ➔ 上传 `readflow_1.0.0_noarch.spk`。
   * 按照弹出的图形化安装向导，输入你的豆瓣 ID、Goodreads ID 与接收邮箱。
3. **桌面图标直达**：
   * 安装完成后，群晖 DSM 桌面与主菜单将自动生成 **ReadFlow** 专属图标。
   * 点击图标直接打开 Web 控制中心（默认端口 `8765`），支持在套件中心直接启停与看日志。

---

### 🐳 方式三：Docker Compose 部署（NAS / 云服务器推荐）

1. **克隆代码库**：
   ```bash
   git clone https://github.com/P-bit-display/readflow.git
   cd readflow
   ```

2. **配置环境变量**：
   ```bash
   cp .env.example .env
   vim .env
   ```
   *填入你的豆瓣 ID、Goodreads ID、发信邮箱授权码与收件邮箱（详细配置说明见后文）。*

3. **启动容器**：
   ```bash
   docker compose up -d
   ```

4. **查看运行状态**：
   ```bash
   docker compose logs -f
   ```
   打开浏览器访问 `http://<你的NAS或服务器IP>:8765` 进入控制中心。

---

### 🍏 方式四：macOS 本地常驻服务（LaunchAgent 推荐）

适合放在 Mac mini、MacBook 或家庭常开的 Mac 电脑上静默运行：

1. **克隆并安装依赖**：
   ```bash
   git clone https://github.com/P-bit-display/readflow.git
   cd readflow
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

2. **生成配置文件**：
   ```bash
   cp .env.example .env
   # 编辑填入个人配置
   vim .env
   ```

3. **配置 macOS LaunchAgent 守护进程**：
   创建 `~/Library/LaunchAgents/com.user.readflow.plist` 文件：
   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
       <key>Label</key>
       <string>com.user.readflow</string>
       <key>ProgramArguments</key>
       <array>
           <string>/path/to/readflow/venv/bin/python</string>
           <string>-u</string>
           <string>/path/to/readflow/main.py</string>
       </array>
       <key>WorkingDirectory</key>
       <string>/path/to/readflow</string>
       <key>RunAtLoad</key>
       <true/>
       <key>KeepAlive</key>
       <true/>
       <key>StandardOutPath</key>
       <string>/Users/your_username/.readflow/logs/readflow.log</string>
       <key>StandardErrorPath</key>
       <string>/Users/your_username/.readflow/logs/readflow.error.log</string>
   </dict>
   </plist>
   ```

4. **加载并运行服务**：
   ```bash
   launchctl load ~/Library/LaunchAgents/com.user.readflow.plist
   ```
   此时服务已在后台静默启动，开机自启，并自动开放 `http://localhost:8765`。

---

### 🐧 方式五：Linux systemd 守护服务部署

适合 Ubuntu / Debian / CentOS 主机：

1. **创建服务单元文件** `/etc/systemd/system/readflow.service`：
   ```ini
   [Unit]
   Description=ReadFlow Quiet Book Engine
   After=network.target

   [Service]
   Type=simple
   User=your_user
   WorkingDirectory=/opt/readflow
   ExecStart=/opt/readflow/venv/bin/python -u /opt/readflow/main.py
   Restart=always
   RestartSec=10
   Environment=PYTHONUNBUFFERED=1

   [Install]
   WantedBy=multi-user.target
   ```

2. **启动与开机自启**：
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now readflow
   sudo systemctl status readflow
   ```

---

## ⚙️ 配置文件参数详解 (`.env`)

| 参数项 | 说明 | 示例 / 默认值 | 必填 |
| :--- | :--- | :--- | :---: |
| **`DOUBAN_USER_ID`** | 豆瓣用户数字 ID 或个性域名后缀 | `your_douban_id` | 选填 |
| **`GOODREADS_USER_ID`** | Goodreads 用户数字 ID | `your_goodreads_id` | 选填 |
| **`CHECK_INTERVAL_SECONDS`**| 巡查想读动态的周期（秒） | `600` (10分钟) | 否 |
| **`SMTP_SERVER`** | 发信 SMTP 服务器地址 | `smtp.gmail.com` 或 `smtp.163.com` | 是 |
| **`SMTP_PORT`** | 发信 SMTP 端口 | `465` (SSL) 或 `587` (TLS) | 是 |
| **`SMTP_USER`** | 发信邮箱账号 | `your_account@gmail.com` | 是 |
| **`SMTP_PASSWORD`** | 邮箱授权码/应用专用密码（非登录密码） | `xxxx-xxxx-xxxx-xxxx` | 是 |
| **`TARGET_EMAIL`** | 接收电子书的邮箱（电纸书/个人邮箱） | `your_reader@163.com` | 是 |
| **`NAS_SSH_HOST`** | 远程群晖 NAS 的 SSH 别名（如免密登录别名） | `nas` | 否 |
| **`NAS_CALIBRE_ROOT`** | NAS 或本地 Calibre 书库物理根路径 | `/volume1/homes/user/Books/Calibre` | 否 |
| **`NAS_CALIBRE_DB`** | Calibre `metadata.db` SQLite 数据库路径 | `/volume1/homes/user/Books/Calibre/metadata.db` | 否 |
| **`NAS_INBOX_DIR`** | Calibre-Web 备用收件箱目录（API 未配置或异常时保底落盘） | `/volume1/homes/user/Books/05-inbox` | 否 |
| **`CALIBRE_WEB_URL`** | Calibre-Web 内网/公网地址（开启 `/upload` 零锁表直传） | `http://192.168.1.100:8083` | 推荐 |
| **`CALIBRE_WEB_USER`** | Calibre-Web 具有上传权限的登录账号 | `your_username` | 推荐 |
| **`CALIBRE_WEB_PASS`** | Calibre-Web 登录密码 | `your_password` | 推荐 |
| **`NAS_SHELF_SYNC_SCRIPT`** | 入库后自动后台增量刷新中文硬链接书架脚本路径 | `/volume1/homes/user/Books/sync_chinese_shelf.py` | 否 |
| **`ZLIB_EMAIL`** | Z-Library 账号邮箱 | `your_zlib@outlook.com` | 建议 |
| **`ZLIB_PASSWORD`** | Z-Library 账号密码 | `your_zlib_password` | 建议 |
| **`ZLIB_DOMAIN`** | Z-Library 可访问的主镜像或第三方镜像 | `z-library.sk` | 否 |
| **`HTTP_PROXY`** | 本地网络代理（如 Clash / V2Ray） | `http://127.0.0.1:7897` | 否 |
| **`ENABLE_ANNAS_ARCHIVE`**| 安娜档案开关（原站点已于 2026 年 12 月停运，默认关闭） | `false` | 否 |
| **`ENABLE_LIBGEN`** | 是否启用 Library Genesis 学术兜底源 | `true` | 否 |
| **`ENABLE_AUTO_CURATOR`** | 是否启用每日热门新书雷达与专题/经典静默滴灌 | `true` | 否 |
| **`CURATOR_DAILY_ZLIB_LIMIT`** | 每日自动策展最多占用的 Z-Library 下载配额 | `8` | 否 |
| **`RADAR_DOUBAN_MIN_RATING`** | 豆瓣热门新书雷达最低评分门槛 | `8.0` | 否 |
| **`TOP_MAX_CHECKS_PER_RUN`** | 每轮巡检最多检查的 TOP 待补条目数 | `20` | 否 |
| **`TOP_TIME_BUDGET_SECONDS`** | 每轮巡检用于 TOP 滴灌的最长时间（秒），超时后顺延到下一轮 | `300` | 否 |
| **`TOP_RETRY_AFTER_DAYS`** | 未找到书目的退避重试间隔（天） | `7` | 否 |
| **`TOP_MAX_RETRIES`** | 同一书目最多自动重试轮数，超过后保持 `unavailable` | `3` | 否 |
| **`ENABLE_CHINA_TEXTBOOK`** | 中国小学/初中/高中开源官方教材（ChinaTextbook）开关 | `true` | 否 |
| **`ENABLE_LIBRETEXTS` / `ENABLE_CORE_KNOWLEDGE`** | 美国开放教材（LibreTexts / Core Knowledge K-8）开关 | `true` | 否 |
| **`ENABLE_OPENALEX_OA`** | OpenAlex 开放获取科技专著（MDPI/IntechOpen/Springer）开关 | `true` | 否 |
| **`ENABLE_SHUGE` / `ENABLE_WIKISOURCE` / `ENABLE_WIKIBOOKS`** | 中文公版书源开关（书格 / 维基文库 / Wikibooks） | `true` | 否 |
| **`ENABLE_INTERNET_ARCHIVE` / `ENABLE_OPEN_LIBRARY`** | Internet Archive / Open Library 公版书源开关 | `true` | 否 |
| **`ENABLE_OPEN_TEXTBOOK_LIBRARY` / `ENABLE_OAPEN` / `ENABLE_DOAB`** | 开放教材 / 学术专著书源开关 | `true` | 否 |
| **`ENABLE_NCBI_BOOKSHELF` / `ENABLE_ARXIV`** | NCBI Bookshelf 图书与 arXiv 论文源开关 | `true` | 否 |
| **`ENABLE_METADATA_ENRICH`** | 用 Open Library / Google Books 补全 ISBN | `true` | 否 |
| **`GOOGLE_BOOKS_API_KEY`** | Google Books API key（可选，避免匿名配额 429） | 空 | 否 |
| **`SHUGE_MAX_DOWNLOAD_MB`** | 书格扫描 PDF 单文件体积上限（MB），超过则跳过 | `300` | 否 |
| **`OPEN_SOURCE_MAX_DOWNLOAD_MB`** | 其它开放书源下载体积上限（MB） | `200` | 否 |
| **`WIKI_MAX_SUBPAGES`** | 维基文库 / Wikibooks 每本书最多合并的子页面数 | `130` | 否 |
| **`WIKI_REQUEST_INTERVAL`** | 维基媒体请求间隔（秒） | `1.0` | 否 |
| **`INTERNET_ARCHIVE_MIN_INTERVAL`** | Internet Archive 请求间隔（秒） | `3.5` | 否 |
| **`INTERNET_ARCHIVE_COOLDOWN_SECONDS`** | Internet Archive 遇 429 熔断冷却时间（秒） | `900` | 否 |

---

## ❓ 常见问题排查 (FAQ)

### Q1: 汉王或网易 163 邮箱收到附件变成了 `noname` 或 `winmail.dat`？
* **A**: 这是传统发信脚本使用不合规的邮件标头（Header）导致的。ReadFlow 采用 **RFC 2047 双重 Base64 编码**规范，附件名称强制以 `utf-8` 标注，彻底解决了汉王电纸书（N10、N10 Pro）、网易 163 邮箱以及 QQ 邮箱将中文字符附件解析为 `noname` 的顽疾。

### Q2: 为什么不用 Telegram Bot 发书，而坚持邮件直推？
* **A**: 
  1. Telegram Bot 发送的书籍往往需要手动保存到手机，再通过数据线或第三方传书网页上传电纸书，割裂感严重；
  2. 邮件推送是电纸书（Kindle / 汉王 / 文石）原生支持的最优雅无感通道，设备连上 Wi-Fi 即可自动收件并完成封面排版上架，实现真正的 **Zero-UI 隐形交付**。

### Q3: 频繁检查会触发豆瓣反爬虫吗？
* **A**: 不会。ReadFlow 默认采用 10 分钟（600秒）保守轮询周期，且仅对个人的公开想读书单发起单次 HTTP GET 请求，附带标准浏览器 User-Agent，不会对豆瓣服务器造成任何压力，生产环境稳定运行验证无阻断。

### Q4: 下载的书籍大于 25MB 无法通过邮件附件发送怎么办？
* **A**: ReadFlow 内置大附件防爆熔断保护。一旦体积超过 24MB，程序会自动截断邮件附件投递，避免邮件服务器退信；同时直接将该 EPUB 归档存入群晖 NAS 书库，并向你的邮箱发送一封友好通知，提醒你该书已入库。

---

## 🧪 实用工具与单元测试

### 内置实用脚本 (`tools/`)
- [`tools/build_top1000_queue.py`](tools/build_top1000_queue.py)：采集豆瓣 Top 250 及 16 大领域高分经典书单，自动与 Calibre `metadata.db` 查重生成待补队列 `data/classic_queue.json`。
- [`tools/add_specialized_queues.py`](tools/add_specialized_queues.py)：向队列注入 OpenStax 美国官方教材（免配额直链）、显示技术专著、中美 K-12 教材及西西弗精选书单。
- [`tools/add_authors_and_k8.py`](tools/add_authors_and_k8.py)：注入作家全集补齐清单及 Core Knowledge 美国 K-8 免费读本。
- [`tools/sync_chinese_shelf.py`](tools/sync_chinese_shelf.py)：零额外磁盘占用、零数据库风险的纯中文硬链接分类书架生成器（`os.link`）。

### 运行核心单元测试
```bash
python3 -m unittest discover -s tests -v
```

---

## 📄 免责声明 (Disclaimer)

本项目仅供个人学术研究、自动化技术学习及自建家庭媒体库探索交流使用。所有网络检索逻辑均基于第三方开放接口与用户个人合法账户。请尊重知识产权，支持正版图书出版物。

---

## 📜 开源许可证 (License)

本项目基于 [MIT License](LICENSE) 开源。欢迎提交 Pull Request 和 Issue！
