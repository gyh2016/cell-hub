# CellHub

运行在 Docker 中的 **移远 EC20 4G 模组 Web 管理门户（Portal）**。全程通过用户态 `libusb` 直接操作 USB Bulk 端点，**无需宿主机 `/dev/ttyUSB*` 或 `/dev/snd` 内核驱动**，开箱兼容无 USB 串口驱动的 **群晖 DSM 7.x Docker** 与任意标准 Linux / macOS 环境。

## 特性一览（Phase 1 MVP）

- **用户态 `libusb` 双口分流与自愈**：
  - **Interface 2（主 AT 口）**：独立后台读线程，URC（`+CMTI`/`RING`/`+CLIP`）与同步 AT 响应严格分离，负责短信收发与实时事件。
  - **Interface 3（副 AT 口）**：定时状态轮询与网页原始 AT 控制台。
  - **Interface 1（PCM 语音口）**：底层预留引用与 `AT+QPCMV=1,0` 开关钩子。
  - 支持 `usbnet=0`（RMNET）与 `usbnet=1`（ECM）模式；热插拔或软重启（`AT+CFUN=1,1`）后自动重连并重新初始化（含 `AT+QURCCFG="urcport","usbat"`、`AT+CMGF=0`、`AT+CNMI=2,1,0,0,0`、`AT+CLIP=1`）。
- **状态监控与管理**：型号、固件、IMEI、IMSI、ICCID、多路温度、运营商与制式、VoLTE IMS 状态、Serving Cell 射频参数（RSRP/RSRQ/RSSI/SINR/频段/带宽/小区 ID）、飞行模式开关、软重启与双口可切换原始 AT 控制台。
- **完整 PDU 短信收发**：支持中英文（GSM-7 / UCS2）、UDH 超长短信自动拆分发送与多段重组入库（支持乱序与超时兜底）；扫描 `ME` / `SM` 存储区入库后立即 `AT+CMGD` 清理防存满；WebSocket 实时推送新短信无需刷新。
- **通知转发（Phase 2.1）**：内置 **飞书自定义机器人**（交互卡片 + 可选 HMAC-SHA256 签名校验）与 **通用 JSON Webhook**（可选 Bearer / HMAC-SHA256 签名），支持订阅新短信、来电提醒（自动防刷屏去重）、未接来电及模组上下线事件，支持网页端配置与一键测试推送；底层通过 `Notifier` 注册表预留其他机器人扩展。
- **网页端 VoLTE 实时语音（Phase 2.2）**：纯用户态 `libusb` 绑定 Interface 1（自动下发 `AT+QGPSCFG="outport","none"` 与 `AT+QPCMV=1,0`），通过 `/ws/audio/{imei}` 全双工传输 8kHz 16-bit PCM；前端采用原生 Web Audio `AudioWorklet`（自动开启浏览器原生回声消除 AEC）并深度适配手机端拨号盘、通话界面、DTMF 按键、通话记录与全局来电弹窗。
- **单容器轻量化交付**：FastAPI 直接托管前端静态产物，数据使用 SQLite WAL 模式持久化至 `/app/data/cellhub.db`。

---

## 快速部署（群晖 DSM 7.x / Linux Docker）

1. 将项目拷贝至 NAS（如 `/volume1/docker/cellhub`），复制 `.env.example` 为 `.env` 并按需配置 `CELLHUB_PASSWORD`：
   ```bash
   cp .env.example .env
   ```
   > 若希望沿用本地调试的短信记录、SIM 卡别名/手机号、时区和飞书应用绑定配置，可直接把本地 `data/cellhub.db` 与 `data/.secret` 拷贝到 NAS 的 `./data/`（不要拷贝 `data/dev_ssl/`，且务必先停掉本地旧实例，避免两个实例共用同一飞书 `App ID` 争抢长连接事件）。
2. 启动容器（推荐直接拉取 GitHub Actions 编译好的预构建镜像，免去 NAS 本地编译；也可加 `--build` 本地构建）：
   ```bash
   # 直接使用预构建镜像（linux/amd64）
   docker compose pull && docker compose up -d

   # 或者本地从源码构建（如需国内构建加速，可在 .env 中设置 PIP_INDEX_URL 和 NPM_REGISTRY）
   docker compose up -d --build
   ```
   > 注：`docker-compose.yml` 已采用 `volumes: /dev/bus/usb:/dev/bus/usb` + `privileged: true`，确保模组在执行 `AT+CFUN=1,1` 软重启或 USB 热插拔重新枚举后，容器内能实时看到新设备节点并自动自愈重连。
3. （可选）在容器内运行独立探针验证无驱动 USB 双口通信：
   ```bash
   docker exec -it cellhub python /app/scripts/cli_probe.py --watch-urc 15
   ```
4. **配置外部反向代理（HTTPS + WebSocket 转发）**：
   - 浏览器在非 `localhost` 环境下使用网页 VoLTE 电话麦克风强制要求 **HTTPS**，且实时状态/短信/语音依赖 **WebSocket**。
   - 群晖 DSM 7.x 路径：**控制面板 → 登录门户 → 高级 → 反向代理服务器 → 新增**，将目标指向 `http://localhost:18420`，并务必切到 **「自定义标题」→ 新增 → WebSocket**（自动补齐 `Upgrade` 与 `Connection` 头）。
   - 自建 Nginx 建议为 `/ws/` 路径增加 `proxy_read_timeout 3600s;`。
5. 浏览器访问 `http://<NAS_IP>:18420` 或配置好的 HTTPS 反向代理域名（宿主机映射端口可通过 `.env` 中的 `CELLHUB_HOST_PORT` 自定义）。

---

## 本地直接运行（macOS / Linux，无需 Docker）

1. 确保已安装 `libusb`（macOS: `brew install libusb`）与 Python 3.11+、Node.js 20+。
2. 安装后端并构建前端：
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -e "backend[dev]"
   (cd frontend && npm install && npm run build)
   ```
3. 启动服务（无需修改任何代码，默认免密直接访问；需要密码保护时加上 `CELLHUB_PASSWORD=xxx` 即可）：
   ```bash
   CELLHUB_DB_PATH=./data/cellhub.db \
   .venv/bin/uvicorn cellhub.main:app --host 127.0.0.1 --port 8000
   ```
4. 打开浏览器访问 `http://127.0.0.1:8000`。

---

## 环境变量说明

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CELLHUB_PASSWORD` | 空（临时关闭密码登录） | Web 登录密码；留空免密直接进入，填入密码即自动开启登录鉴权 |
| `CELLHUB_SECRET_KEY` | 空（自动生成并持久化到数据目录 `.secret`） | Token HMAC 签名密钥 |
| `CELLHUB_DB_PATH` | `/app/data/cellhub.db` | SQLite 数据库文件路径 |
| `CELLHUB_USB_VID` / `PID` | `0x2C7C` / `0x0125` | 移远 EC20 USB VID / PID |
| `CELLHUB_USB_INTF_AUDIO` / `MAIN` / `AUX` | `1` / `2` / `3` | 语音 / 主 AT / 副 AT 接口号 |
| `CELLHUB_USB_SCAN_INTERVAL` | `3.0` | USB 热插拔扫描周期（秒） |
| `CELLHUB_POLL_INTERVAL` | `20.0` | Interface 3 状态采集周期（秒） |
| `CELLHUB_LOG_LEVEL` | `INFO` | 日志级别 |

## 预留扩展骨架

- **更多通知机器人**：在 `backend/cellhub/notifications/channels.py` 中继承 `Notifier` 并调用 `register_notifier()` 即可快速扩展企业微信、钉钉、Telegram、Bark 等渠道。
- **eSIM / `lpac` 管理**：`backend/cellhub/esim/service.py` 与 `ModemWorker.acquire_aux_pty_bridge()`（暂停 Interface 3 轮询 → 动态临时 PTY 桥接 `LPAC_APDU_AT_DEVICE` → 切卡后 `AT+CFUN=0/1` 刷新 ICCID）。
