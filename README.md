# 牧马人线上多维表

一个可自部署的团队多维表格：**项目 → 分组 → Sheet**，底层 MySQL，前端原生 JavaScript，无构建链。

适合用来做运营看板、达人/订单跟进、财务对账、数据汇总和轻量分析。仓库只包含代码，**不包含业务数据**；数据和数据库快照都不随 Git 分发。

---

## 先看这里

| 我想…… | 看哪一节 |
|---|---|
| 在本机快速跑起来 | [本机启动](#本机启动) |
| 从空库正式部署 | [全新部署](#全新部署空库起步) |
| 放到 Linux / 域名下 | [服务器部署](#服务器部署) |
| 导入 Excel、导出整个项目 | [导入与导出](#导入与导出) |
| 备份、恢复、升级 | [运维](#运维备份恢复升级) |
| 遇到启动/登录/证书问题 | [常见问题](#常见问题) |
| 改后端或前端 | [开发约定](#开发约定) |

---

## 本机启动

### 方式 A：本地调试（无登录，只允许本机）

仅用于开发调试。`run.py` **不会启动登录网关**，默认拒绝运行；必须显式设置 `KB_ALLOW_NOAUTH=1`。

Windows CMD：

```bat
set KB_ALLOW_NOAUTH=1
python run.py 8617
```

PowerShell：

```powershell
$env:KB_ALLOW_NOAUTH = "1"
python run.py 8617
```

打开：

```text
http://127.0.0.1:8617/
```

这个端口只绑 `127.0.0.1`，不要映射到局域网或公网。

### 方式 B：正式使用（HTTPS + 登录）

双击：

```text
启动看板-带登录.bat
```

或命令行：

```bash
python auth_gate/run_gate.py
```

默认打开：

```text
https://127.0.0.1:8614/
```

- 首次启动会在 `auth_gate/certs/` 生成自签证书，浏览器提示不安全时选择「高级 → 继续前往」。
- 局域网访问把 `127.0.0.1` 换成本机局域网 IP。
- 自签证书只适合内网；对外请用域名 + 正式证书，或让 Nginx 终结 HTTPS。

首次运行会询问数据库连接和管理员密码，并自动创建 `kb_*` 表。已经配置好的环境会跳过向导。

---

## 运行要求

- Python **3.11**（代码使用 `str | None` 等语法，3.10 以下无法运行）
- MySQL **5.7+ / 8.0**，字符集 `utf8mb4`
- 可选：Nginx、systemd、Docker（当前仓库不要求 Docker）

安装依赖：

```bash
git clone https://github.com/wangyu9926-ai/tables.git
cd tables
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

---

## 数据库配置

配置优先级：

```text
MUMA_DB_* 环境变量
  > backend/local.secrets.json
  > 内置默认值（仅地址/端口/库名等非密码项）
```

`backend/local.secrets.json` **已在 `.gitignore`，不要提交、不要外发**。示例：

```json
{
  "MUMA_DB_HOST": "127.0.0.1",
  "MUMA_DB_PORT": "3306",
  "MUMA_DB_USER": "kb",
  "MUMA_DB_PASSWORD": "换成你的口令",
  "MUMA_DB_NAME": "kb_tables"
}
```

也可以使用环境变量：

```bash
export MUMA_DB_HOST=127.0.0.1
export MUMA_DB_PORT=3306
export MUMA_DB_USER=kb
export MUMA_DB_PASSWORD='...'
export MUMA_DB_NAME=kb_tables
```

建议给应用单独建一个最小权限账号，不要直接使用 root。应用启动时会自动执行幂等的 `init_schema()`，补齐 `kb_*` 表结构；已有数据不会被清空。

---

## 功能

### 表格

- 项目、分组、Sheet 三层导航
- 字段类型：文本、数字、日期、单选、多选、勾选、公式、图片
- 行内编辑、拖选、复制/粘贴、填充柄、撤销
- 区域选择数字单元格时显示**计数 / 求和 / 平均值**
- 日期粘贴统一归一化：`12月21日`、`2026/12/21`、`2026年12月21日` 等写入统一的 `YYYY-MM-DD`
- 单表 CSV / XLSX 导出
- **整个项目导出为一个多 Sheet XLSX**（每个数据表一个 Sheet）
- 侧栏分组 / Sheet 页签拖拽排序（按账号保存在本机）

### 数据协作

- 实时刷新（SSE + 轮询兜底）
- 变动历史、撤销、批注
- 保存的视图、高级筛选、排序、分页
- 汇总同步（子表 → 总表）
- 副本表双向同步
- 图片上传、图片回收站
- 数据分析（图表 / 看板）

### 导入 / 写入

- 导入 `.xlsx / .xlsm / .xls / .csv`
- 预览、列映射、类型推断、追加 / 覆盖 / 新建表
- 免登录写入接口 `POST /api/in/{表ID}`，使用表级 `X-KB-Token`
- 表页生成写入密钥；明文只在生成时显示一次
- **MCP 端点 `POST /api/mcp`**：给 Hermes / MCP 客户端用的 JSON-RPC 接口，
  覆盖表/视图/字段/行的查询与 CRUD，详见 [`docs/MCP-接口契约.md`](docs/MCP-接口契约.md)

### 权限

- 账号角色：`admin`、`member`
- 项目 / 表授权角色：`editor`（可编辑）、`viewer`（只读）
- 字段管理、用户管理属于额外的能力下发
- 导出、预览、公式试算、关联数据等接口都会按目标表校验权限

---

## 导入与导出

### 导入

表页「导入」支持 Excel / CSV：

1. 选择文件
2. 预览前 8 行、选择表头
3. 选择追加到当前表、覆盖当前表或新建表
4. 设置列类型和映射
5. 开始导入

导入新表时会自动补稳定分组名；独立表也会被视为一个只含自己的分组。

### 导出

- 单表：CSV 或带公式值、冻结表头的 XLSX
- 整个项目：每个数据表一个 Sheet，Sheet 名使用完整表名；Excel 限制 31 个字符，超出会截断并自动去重

CSV/XLSX 都会对以 `= + - @` 开头的文本做公式注入防护。

---

## 数据模型

所有表统一使用 `kb_` 前缀，不碰同一数据库里的其他应用表：

| 表 | 用途 |
|---|---|
| `kb_project` | 项目 |
| `kb_table` | 数据表 / Sheet（`group_name` 表示所属分组） |
| `kb_column` | 字段定义、类型、选项、公式、宽度 |
| `kb_row` | 行数据，内容存 JSON `data` |
| `kb_user` | 登录账号 |
| `kb_perm` | 项目 / 表级授权 |
| `kb_view` | 保存的视图 |
| `kb_comment` | 单元格批注 |
| `kb_audit` | 变动历史 / 审计 |
| `kb_image` | 图片与回收站 |
| `kb_sync` / `kb_sync_link` | 汇总同步规则与行映射 |
| `kb_dashboard` | 分析看板 |
| `kb_apikey` | 表级写入密钥（只存哈希） |
| `kb_setting` | 引擎设置 |

命名约定：分组表通常存为 `分组名·Sheet名`；未分组表会自动补一个稳定的 `group_name`，这样修改 Sheet 名不会连带修改侧栏表名。

---

## 权限与安全

### 登录网关

正式入口是 `auth_gate/run_gate.py`：

- 未登录访问 `/` 只返回登录页
- `/api/*` 默认 401
- 例外：`POST /api/in/{表ID}` 使用表级写入密钥；
  `POST /api/mcp` 带 `X-KB-Token` 时也由接口自己校验表级密钥（无密钥仍需登录）
- 登录 Cookie：`HttpOnly + SameSite=Lax`，HTTPS 下自动 `Secure`
- 密码使用 scrypt；修改密码后旧登录凭证立即失效
- 登录失败有限流；跨站写请求会被拒绝

### 常用安全开关

```text
GATE_HOST=0.0.0.0        # 监听地址；放到 Nginx 后面时可改为 127.0.0.1
GATE_PORT=8614
GATE_SSL=0               # 本机临时 HTTP；正式环境不要开
GATE_HTTPS=1             # 上层代理已经终结 HTTPS
GATE_HSTS=1              # 正式证书才开
GATE_CERT_DIR=...        # 证书目录
GATE_MAX_BODY_MB=25      # 请求体上限
GATE_TZ=Asia/Shanghai
```

### 内容安全

- 主页面脚本全部是同源外部文件，CSP 不放开 `unsafe-inline`
- 页面按钮事件写在 JS 里（`addEventListener` / `onclick = fn`），不要写标签属性 `onclick="..."`，否则会被 CSP 拦截
- 服务端对错误输入返回明确的 4xx，不返回 500，也不留下半写入数据
- API 写入密钥只存哈希，明文只在创建时显示一次

> **不要把 `run.py` 的免登录端口暴露到公网。** 正式使用必须走登录网关。

---

## 服务器部署

以下以 Linux + systemd + Nginx 为例。应用只监听 `127.0.0.1`，对外由 Nginx 提供 HTTPS。

### 1. 安装与配置

```bash
git clone https://github.com/wangyu9926-ai/tables.git /opt/tables
cd /opt/tables
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

首次配置可以交互运行，或使用无人值守：

```bash
GATE_SETUP_STDIN=1 .venv/bin/python auth_gate/run_gate.py < answers.txt
```

`answers.txt` 顺序：数据库地址、端口、用户名、库名、口令、（库不存在时）`y`、再输一次口令、管理员账号、密码、再输一次密码。

也可以直接用 `MUMA_DB_*` 环境变量 + `GATE_ADMIN_PASSWORD`。

### 2. systemd

`/etc/systemd/system/kb.service`：

```ini
[Unit]
Description=牧马人线上多维表
After=network.target

[Service]
WorkingDirectory=/opt/tables
Environment=GATE_HOST=127.0.0.1
Environment=GATE_PORT=8614
Environment=GATE_HTTPS=1
Environment=GATE_HSTS=1
Environment=GATE_TZ=Asia/Shanghai
Environment=GATE_OPEN_BROWSER=0
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/tables/.venv/bin/python auth_gate/run_gate.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now kb
journalctl -u kb -f
```

### 3. Nginx

```nginx
server {
  listen 80;
  server_name kb.example.com;
  return 301 https://$host$request_uri;
}

server {
  listen 443 ssl http2;
  server_name kb.example.com;
  ssl_certificate     /etc/letsencrypt/live/kb.example.com/fullchain.pem;
  ssl_certificate_key /etc/letsencrypt/live/kb.example.com/privkey.pem;

  client_max_body_size 30m;

  location / {
    proxy_pass http://127.0.0.1:8614;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_http_version 1.1;
  }

  # 实时刷新是 SSE 长连接，必须关闭缓冲
  location ~ ^/api/tables/[0-9]+/events$ {
    proxy_pass http://127.0.0.1:8614;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_http_version 1.1;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 1h;
    add_header X-Accel-Buffering no;
  }
}
```

```bash
nginx -t && systemctl reload nginx
```

Nginx 必须传 `Host` 和 `X-Forwarded-For`，否则登录来源校验和限流会按代理 IP 判断。

### 4. 内网 Windows

直接双击 `启动看板-带登录.bat`。要限定只本机访问，先设置：

```bat
set GATE_HOST=127.0.0.1
```

再启动。内网同事访问时使用 `https://本机局域网IP:8614`；IP 变了要删掉 `auth_gate/certs/` 重启，重新生成证书。

---

## 运维：备份、恢复、升级

### 备份

```bash
python tools/backup_db.py
python tools/backup_db.py --keep 14
python tools/backup_db.py --out D:/backups
```

默认使用 `mysqldump --single-transaction` 导出到 `backups/`，保留最近 7 份，并检查文件末尾是否有 `Dump completed`。建议放到另一块盘或对象存储，并设置每日定时任务。

检查一份备份：

```bash
python tools/backup_db.py --check backups/xxx.sql.gz
```

### 本地只读副本（8614 数据 → SQLite）

`tools/sync_local_copy.py` 从 8614 使用的 MySQL 源库**只读**拉取业务数据，写入本地
SQLite，适合本机查询、验收和灾备演练。默认复制项目/表/字段/行/视图/设置/汇总规则/
看板/批注，不复制账号、权限、密钥、审计和图片二进制。

```bash
# 手动一次；默认写 backups/kb-local-copy.sqlite3
python tools/sync_local_copy.py

# 指定副本位置；只同步部分表
python tools/sync_local_copy.py --dest D:/backups/kb-local.sqlite3 \
  --tables kb_project,kb_table,kb_column,kb_row

# 只统计源表行数，不写本地
python tools/sync_local_copy.py --dry-run

# 常驻：每 300 秒拉一次
python tools/sync_local_copy.py --interval 300
```

重复执行按主键 + 行内容 sha256 幂等：没变化跳过，变化更新，新行插入。
`--prune` 会删除源库已不存在的本地行，默认关闭。源库连接失败退出码 2；
单表失败只回滚该表并继续其它表，最终退出码 1。

### 恢复

先停服务，并再备份当前库：

```bash
mysql -h 主机 -P 端口 -u 账号 -p -e "CREATE DATABASE 库名 CHARACTER SET utf8mb4"
gunzip -c backups/xxx.sql.gz | mysql -h 主机 -P 端口 -u 账号 -p --default-character-set=utf8mb4 库名
```

启动后抽查项目、表、行数、变动历史、汇总规则和图片。

### 升级

```bash
git pull
pip install -r requirements.txt
# 重启服务：
systemctl restart kb
# Windows：重新双击 启动看板-带登录.bat
```

表结构在启动时自动补齐，已有数据不动。升级前先备份。

### 清理软删数据

```bash
python tools/purge_deleted.py
```

默认只统计，不加 `--yes` 不会删除。确认真删前先跑一次备份。

---

## 开发约定

### 目录

```text
backend/
  app.py             FastAPI 装配层
  deps.py            共享函数、缓存、权限工具
  engine.py          表结构、公式、CRUD、CSP
  db.py              MySQL 连接池与配置
  modules/           按功能拆分的 APIRouter
frontend/
  index.html         页面骨架 + 样式
  js/*.js            按功能拆分的前端脚本（无构建）
auth_gate/
  gate.py            登录 / 权限 / 安全网关
  run_gate.py        带登录的启动入口
tools/               备份、导入、清理、回归辅助脚本
prelaunch_test.py    上线前回归脚本
```

### 加后端功能

1. 新建 `backend/modules/xxx.py`，文件内定义 `router = APIRouter()`，开头 `from backend.deps import *`。
2. 在 `backend/app.py` 里按原注册顺序 `app.include_router(xxx.router)`。
3. 路由顺序很重要：例如 `/rows/bulk` 必须排在 `/rows/{rid}` 前。
4. 跨模块可变状态放 dict/对象，不要依赖 `from deps import *` 复制出来的裸标量。

### 加前端功能

1. 放进对应的 `frontend/js/*.js`；函数是全局的，可直接跨文件调用。
2. 新领域新增文件，在 `frontend/index.html` 底部按依赖顺序加载。
3. 不要往 `index.html` 写内联脚本；CSP 只允许同源脚本和带哈希的内联块。
4. 只改前端通常不需要重启后端；改 Python 必须重启。

---

## 测试

### 上线前回归

需要先启动服务，并确保脚本在已配置数据库连接的项目目录里运行。

```bash
# 本机临时实例（推荐）
KB_TEST_BASE=http://127.0.0.1:8617 python prelaunch_test.py

# 生产体检：会写入 __pretest__ 临时数据，退出时清理；确认后才用
KB_TEST_ALLOW_PROD=1 python prelaunch_test.py

# 清理上次中断留下的临时数据
python prelaunch_test.py --cleanup
```

回归覆盖登录/入口、数据 CRUD、乐观锁、筛选、导出、导入、图片、变动历史、权限、写入密钥、汇总同步、SSE、CSP 和畸形输入等。

### MCP 单元测试（不需要数据库）

```bash
pip install -r requirements-dev.txt
python -m pytest tests/test_mcp.py -q
```

覆盖 MCP 协议握手、表/字段/行/视图 CRUD、API key 与用户权限拒绝、写操作审计、
非法参数和内部错误脱敏。

### 前端探针

仓库内的 Node 探针（如 `tools/ui_smoke_8614.py`、各测试探针）需要本机有 Node 或对应浏览器环境；没有时会跳过或提示。

---

## 常见问题

| 现象 | 处理 |
|---|---|
| `python run.py` 直接退出 | 这是保护：免登录入口必须显式 `KB_ALLOW_NOAUTH=1`，且只能本机用 |
| 双击 `启动看板-带登录.bat` 窗口一闪 | 在项目目录手动运行 `python auth_gate/run_gate.py` 看具体错误；`.bat` 需保持 GBK/CRLF |
| `ModuleNotFoundError` | `pip install -r requirements.txt` |
| 登录后马上回登录页 | HTTPS 模式必须用 `https://` 访问；`http://` 会被拒绝 |
| 浏览器提示证书不安全 | 自签证书正常现象；内网点「继续前往」；对外使用正式证书 |
| 换了 IP 后证书报错 | 删除 `auth_gate/certs/` 重启，重新生成证书并信任 |
| 数据库连不上 | 检查 `MUMA_DB_*` / `backend/local.secrets.json`；云数据库需加出口 IP 白名单 |
| `Access denied` | 数据库账号没有目标库权限；建议单独建最小权限账号 |
| 导入/导出报 503 | `pandas` / `openpyxl` 未安装，重跑 `pip install -r requirements.txt` 并重启 |
| 改了前端没变化 | 普通刷新；页面资源按文件 mtime 自动换 `?v=`。改 Python 必须重启 |
| 端口被占用 | 找占用进程结束，或设置 `GATE_PORT` / 换 `run.py` 端口 |
| 登录失败次数过多 | 等限流窗口结束；管理员可检查账号状态和审计 |

---

## 已知边界

- 当前主要面向**单实例**部署：元信息/行缓存是进程内的，多实例同时写同一库可能出现缓存不一致。
- 数据库仅支持 MySQL 5.7+/8.0，暂不支持 PostgreSQL / SQLite。
- 公式不支持跨行窗口函数和跨项目引用；复杂分析请走分析页或外部 SQL。
- 隐藏列不是权限；真正的数据权限按项目/表授权控制。
- 自签证书只适合内网；对外请使用域名 + 正式证书，或在代理层终结 TLS。
- Excel Sheet 名最大 31 个字符；超出会截断，重名会自动加后缀。
- 软删数据会持续占用空间；定期备份后运行 `tools/purge_deleted.py` 清理。

---

## 相关文档

- MCP 接口契约（Hermes 连接器）：`docs/MCP-接口契约.md`
- 使用指南与技术栈：`docs/使用指南与技术栈.html`
- 登录 403 排查：`docs/修复-登录被拒403.html`
- 变更记录：`CHANGELOG.md`
- 上线前回归：`prelaunch_test.py`

## License

见 `LICENSE`。
