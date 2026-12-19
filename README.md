# XJTU Grade Watcher

面向西安交通大学（XJTU）本科生 ehall 教务系统的出分检测与推送服务，纯 HTTP 静默抓取（可选 Playwright），支持直接对接 **OneBot v11 / NoneBot2（QQ 私聊/群聊）**，并支持查询**本学期与全部学期学分加权平均分及平均绩点（GPA）**。

---

## 快速开始（Docker Compose，推荐）

### 1. 克隆仓库并生成 `.env` 配置

```bash
git clone <your-repo-url> xjtu-grade-watcher
cd xjtu-grade-watcher
```

直接复制下面整段命令到终端运行，**只需把尖括号 `<...>` 替换成你自己的信息**（其余配置均已给出推荐默认值，更多可选项见 `.env.example`）：

```bash
cat > .env << 'EOF'
# === 1. 西交统一身份认证账号（必填）===
XJTU_ACCOUNT_ID=default
XJTU_USERNAME=<你的学号，如 2234000001>
XJTU_PASSWORD=<你的统一身份认证密码>

# === 2. 抓取与监控学期 ===
# http: 纯 HTTP 静默抓取（推荐，极简镜像约 90MB）
# hybrid: 纯 HTTP 轮询 + 无头 Playwright 兜底
FETCHER_MODE=http
EHALL_BASE_URL=https://ehall.xjtu.edu.cn
# current（当前最近有成绩学期）| all（全部学期）| 指定学期如 2026-2027-1
SEMESTER_SCOPE=2026-2027-1

# === 3. 推送与 QQ 接收目标（必填）===
# true = 隐藏具体分数，仅通知哪门课出分/更新
MASK_SCORES=false
NOTIFIERS=onebot
# OneBot v11 HTTP 地址（接宿主机 3000 端口、或接 Docker 内网 NoneBot 桥接如 http://nonebot:8080）
ONEBOT_HTTP_URL=<你的 OneBot HTTP 地址，如 http://127.0.0.1:3000>
ONEBOT_ACCESS_TOKEN=<你的 OneBot Access Token，未开启鉴权可留空>
# private（私聊）或 group（群聊）
ONEBOT_GRADE_TARGET_TYPE=private
ONEBOT_GRADE_TARGET_ID=<接收通知的 QQ 号或群号>
# 如需把故障/恢复告警发到另一个 QQ，可填写下面两项；留空则与上面相同
ONEBOT_ALERT_TARGET_TYPE=
ONEBOT_ALERT_TARGET_ID=

# === 4. 轮询频率与夜间静默（按北京时间 UTC+8）===
TIMEZONE=Asia/Shanghai
# normal（10分钟）| peak（5分钟出分高峰）| vacation（假期暂停/低频）
SCHEDULE_PROFILE=normal
QUIET_HOURS_START=00:00
QUIET_HOURS_END=07:30
QUIET_HOURS_MODE=pause

# === 5. 数据目录 ===
DATA_DIR=/app/data
EOF
chmod 600 .env
```

> **提示（Docker 连接已有 OneBot / NoneBot）**：
> - **方案 A（NapCat / Lagrange 开启了 OneBot HTTP）**：若监听在宿主机 `127.0.0.1:3000`，在 `docker-compose.yml` 中取消注释 `network_mode: host`，然后填 `ONEBOT_HTTP_URL=http://127.0.0.1:3000`；若监听 `0.0.0.0:3000`，可填 `http://host.docker.internal:3000`。
> - **方案 B（NapCat 仅通过反向 WS 连到 NoneBot2，未开 HTTP）**：把仓库里的 `nonebot_plugin/push_api.py` 放进 NoneBot 插件目录，再让本容器加入 NoneBot 所在的 Docker 内网，即可直接填 `ONEBOT_HTTP_URL=http://nonebot:8080` 并复用 NoneBot 的 `ONEBOT_ACCESS_TOKEN`。

> **极简纯 HTTP 镜像提示**：如 `FETCHER_MODE=http`，建议将 `docker-compose.yml` 中的 `target: hybrid` 改为 `target: http`，镜像仅约 90MB 且构建更快。

### 2. 测试 QQ 推送

```bash
docker compose run --rm xjtu-grade-watcher test-notify --kind grade
docker compose run --rm xjtu-grade-watcher test-notify --kind alert
```

### 3. 首次认证（过一次 MFA 并信任设备）与初始化基线

```bash
# 首次在全新 VPS 上登录，如触发手机/邮箱验证码，交互完成一次并自动信任该设备：
docker compose run --rm -it xjtu-grade-watcher login-mfa --method securephone
# （也可使用 --method secureemail 走安全邮箱验证码）

# 验证实拉成绩 & 均分绩点（只读，不改动基线）
docker compose run --rm xjtu-grade-watcher list-grades --semester all
docker compose run --rm xjtu-grade-watcher gpa

# 初始化静默基线（不会把历史成绩刷屏推送）
docker compose run --rm xjtu-grade-watcher init-baseline
```

### 4. 后台常驻启动

```bash
docker compose up -d --build
docker compose logs -f
```

---

## 本地 / 虚拟环境运行

```bash
python3 -m venv .venv
source .venv/bin/activate

# 纯 HTTP 模式安装
pip install -e .

# 或启用双引擎（HTTP + Playwright）
pip install -e ".[playwright]"
playwright install chromium

# 常用命令
xjtu-grade-watcher login-mfa --method securephone
xjtu-grade-watcher list-grades --semester all
xjtu-grade-watcher gpa
xjtu-grade-watcher test-notify
xjtu-grade-watcher check-once --dry-run
xjtu-grade-watcher init-baseline
xjtu-grade-watcher status
xjtu-grade-watcher run
```

如需要应急绕过认证，也可在本地浏览器登录 ehall 后复制请求头里的 `Cookie` 导入：

```bash
xjtu-grade-watcher import-cookies --cookie "MOD_AUTH_CAS=...; JSESSIONID=..."
```

---

## 挂载附带的 NoneBot2 插件（可选）

如果你希望在现有 NoneBot2 机器人里通过 QQ 指令交互查询，仓库自带两个独立插件：

- `nonebot_plugin/push_api.py`：在 NoneBot2 现有 FastAPI 服务上提供带 `ONEBOT_ACCESS_TOKEN` 鉴权的 `/send_private_msg` 与 `/send_group_msg` 推送桥接。
- `nonebot_plugin/nonebot_plugin_xjtu_grade/`：提供 QQ 内交互指令（仅限 `SUPERUSERS` 或白名单用户触发）：
  - **`/查成绩`**（`/grades`）：查看当前监控学期已收录成绩明细
  - **`/查绩点`**（`/绩点`、`/均分`、`/gpa`）：实时计算**本学期平均分/平均绩点**、**截止目前所有学期总平均分/总平均绩点**及各学期明细
  - **`/监控状态`**（`/grade-status`）：查看运行健康状态、已收录门数与最近同步时间
  - **`/成绩刷新`**（`/grade-check`）：立刻拉取一次最新成绩并汇报变更

### 接入步骤

1. 在 NoneBot2 容器/环境中安装本核心库（`pip install /path/to/xjtu-grade-watcher`）或将本仓库 `src` 目录挂载进 `PYTHONPATH`。
2. 将 `nonebot_plugin/nonebot_plugin_xjtu_grade`（以及按需 `nonebot_plugin/push_api.py`）放入你的 NoneBot `plugins/` 目录。
3. 在 NoneBot 的 `.env`（或容器环境变量）中指向共享的 `.env` 与数据目录：

```dotenv
XJTU_GRADE_ENV_FILE=/path/to/xjtu-grade-watcher/.env
XJTU_GRADE_ALLOWED_USERS=["<你的QQ号>"]
```

---

## 常用配置说明

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FETCHER_MODE` | `hybrid` | `hybrid`（HTTP 轮询 + 无头 Playwright 兜底）/ `http` / `playwright` |
| `SEMESTER_SCOPE` | `current` | `current`（当前学期）/ `all`（全部历史）/ 指定学期逗号列表如 `2026-2027-1` |
| `SCHEDULE_PROFILE` | `normal` | `normal`（10 分钟）/ `peak`（5 分钟出分高峰）/ `vacation`（假期暂停或低频） |
| `TIMEZONE` | `Asia/Shanghai` | 调度、日志、夜间静默与心跳的基准时区 |
| `QUIET_HOURS_START` / `END` | `00:00` / `07:30` | 夜间静默窗口，`QUIET_HOURS_MODE` 支持 `pause` 或 `slow` |
| `MASK_SCORES` | `false` | 设为 `true` 后隐藏具体分数与绩点，仅提醒课程出分/变更 |
| `FAILURE_ALERT_THRESHOLD` | `3` | 连续失败达到阈值后发送告警并进入退避 |
| `ONEBOT_GRADE_TARGET_TYPE` | `private` | 出分推送目标类型：`private` 或 `group` |
| `ONEBOT_ALERT_TARGET_TYPE` | *(同上)* | 可选单独配置故障/恢复/心跳告警的目标类型与 ID |
| `HEARTBEAT_TIME` | *(留空关闭)* | 如 `09:00`，每天 UTC+8 定时发一条运行健康心跳 |

---

## 运行单元测试

```bash
pip install -e ".[dev]"
pytest -v
# 或直接使用 Python 标准库运行
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 免责声明

本项目仅供个人学习与自动化查询本人成绩使用，请合理设置轮询间隔（默认 10 分钟并附带随机抖动），勿对学校教务系统造成高频请求压力。切勿将包含个人学号、密码、Cookie 或 Token 的 `.env` 与 `data/` 目录提交到公开仓库。
