# MCP 接口契约（给 Hermes / MCP 连接器）

本项目的 MCP 层是**应用内 HTTP 端点**（不是独立进程），复用现有 MySQL、用户会话、
项目/表授权、API key、乐观锁和审计。实现：

| 文件 | 作用 |
|---|---|
| `backend/modules/mcp.py` | 路由：`POST /api/mcp`（GET/DELETE 返回 405） |
| `backend/mcp_server.py` | JSON-RPC / MCP 协议、工具清单、参数结构校验、错误收敛 |
| `backend/mcp_service.py` | MCP 参数 → 现有接口/引擎函数的适配、表级范围限制 |
| `tests/test_mcp.py` | CRUD、权限拒绝、审计、非法输入、错误脱敏 |

---

## 1. 传输

- **端点**：`POST /api/mcp`
  - 正式入口（带登录网关）：`https://<主机>:8614/api/mcp`
  - 本机调试（`run.py`，需 `KB_ALLOW_NOAUTH=1`）：`http://127.0.0.1:<端口>/api/mcp`
- **协议**：JSON-RPC 2.0，MCP **Streamable HTTP 的无状态子集**。
  - 每个 POST 携带一条消息或一个批量数组；响应统一 `application/json`。
  - 不签发 `Mcp-Session-Id`，没有服务端主动推送的 SSE 流；`GET/DELETE /api/mcp` 返回 405。
  - 通知消息（`notifications/*`）返回 HTTP 202、空响应体。
  - 批量最多 50 条。
- **请求头**：
  ```http
  Content-Type: application/json
  Accept: application/json, text/event-stream
  ```
- **请求体上限**：默认 4 MB（环境变量 `KB_MCP_MAX_BODY_MB`）。

客户端如果只支持 stdio，需要在本地起一个 stdio ↔ HTTP 桥接（本仓库不内置）。

---

## 2. 鉴权

两种方式，**任选其一**；生产环境由 `auth_gate` 统一拦截未登录请求。

### A. 登录会话（用户身份，按项目/表授权）

1. 先登录，拿到 HttpOnly Cookie：
   ```http
   POST /__auth/login
   Content-Type: application/json

   {"username": "...", "password": "..."}
   ```
   响应 `Set-Cookie: kb_gate=...`。
2. 之后每个 MCP 请求带该 Cookie：
   ```http
   Cookie: kb_gate=<登录返回的 Cookie 值>
   ```
   网关也兼容 `Authorization: Bearer <同一个令牌值>`（老客户端用）。

用户身份下：
- `admin`：全部表可读写、可建表/改表/管字段；
- `staff`：只看到被授权项目/表；`viewer` 只读，`editor` 可读写行；
- 字段管理还需要管理员或被下发 `can_fields` 且对该表有编辑权。

### B. 表级 API key（脚本 / Agent 身份）

在表页「写入密钥」生成，或管理员调用 `POST /api/tables/{tid}/apikeys` 生成。
明文只显示一次，库中只存 sha256。

```http
X-KB-Token: kbk_...
```

API key 的能力被严格限制：
- **只能访问密钥所属的那一张表**；
- 可以读表结构、字段、行、视图；
- 可以新建/修改/删除**行**；
- **不能**建表/改表/加列/改列；
- 审计 actor 记为 `api:<owner>`（owner 未填时用备注或 `key#<id>`）。

### 认证失败

HTTP `401`，JSON-RPC 错误码 `-32001`：

```json
{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":"未认证：请提供登录会话（Cookie / Bearer）或 X-KB-Token"}}
```

---

## 3. 握手与调用示例

### 3.1 initialize

```json
{"jsonrpc":"2.0","id":1,"method":"initialize",
 "params":{"protocolVersion":"2025-06-18","capabilities":{},
           "clientInfo":{"name":"hermes","version":"1.0"}}}
```

响应：

```json
{"jsonrpc":"2.0","id":1,"result":{
  "protocolVersion":"2025-06-18",
  "capabilities":{"tools":{"listChanged":false}},
  "serverInfo":{"name":"muma-kb","title":"牧马人线上多维表","version":"1.0.0"},
  "instructions":"牧马人线上多维表（项目 → 分组 → Sheet）……"}}
```

支持 `2025-06-18`、`2025-03-26`、`2024-11-05`；请求其它版本时返回最新版。

### 3.2 initialized 通知

```json
{"jsonrpc":"2.0","method":"notifications/initialized"}
```

HTTP 202，无响应体。

### 3.3 tools/list

```json
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
```

### 3.4 tools/call

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call",
 "params":{"name":"kb_rows_list","arguments":{"table_id":1,"page":1,"size":20}}}
```

成功响应（`structuredContent` 是机器可读结果，`content[0].text` 是同一份 JSON 文本）：

```json
{"jsonrpc":"2.0","id":3,"result":{
  "content":[{"type":"text","text":"{\"rows\":[...],\"total\":1,\"facets\":{}}"}],
  "structuredContent":{"rows":[...],"total":1,"facets":{}},
  "isError":false}}
```

工具业务错误也返回 HTTP 200，但 `result.isError=true`：

```json
{"jsonrpc":"2.0","id":3,"result":{
  "content":[{"type":"text","text":"没有该表的访问权限"}],
  "structuredContent":{"error":{"code":"FORBIDDEN","message":"没有该表的访问权限"}},
  "isError":true}}
```

### 3.5 ping

```json
{"jsonrpc":"2.0","id":4,"method":"ping"}
```

响应 `result: {}`。

---

## 4. 工具清单

| 工具 | 读/写 | 作用 | API key 可用 |
|---|---|---|---|
| `kb_whoami` | 读 | 当前认证身份、角色、范围 | 是 |
| `kb_projects_list` | 读 | 可见项目 | 是 |
| `kb_tables_list` | 读 | 可见表（可按 `project` 过滤） | 是（仅所属表） |
| `kb_table_get` | 读 | 表信息 + 字段列表 | 是（仅所属表） |
| `kb_table_create` | 写 | 新建表（可带列定义） | 否 |
| `kb_table_update` | 写 | 改表名/备注/项目/分组/图标 | 否 |
| `kb_columns_list` | 读 | 字段列表 | 是 |
| `kb_column_get` | 读 | 单个字段（按 id 或 key） | 是 |
| `kb_column_add` | 写 | 新增字段 | 否 |
| `kb_column_update` | 写 | 修改字段 | 否 |
| `kb_rows_list` | 读 | 分页/关键词/排序/筛选查询 | 是 |
| `kb_row_get` | 读 | 读取单行（公式已计算） | 是 |
| `kb_row_create` | 写 | 新建行 | 是 |
| `kb_row_update` | 写 | 修改行（必须带 `ver`） | 是 |
| `kb_row_delete` | 写 | 软删除行 | 是 |
| `kb_views_list` | 读 | 保存视图列表 | 是 |
| `kb_view_get` | 读 | 单个视图配置 | 是 |

### 4.1 参数与返回

#### `kb_whoami`
- 参数：`{}`
- 返回：`{authenticated, auth_kind, username, role, uid, can_fields, table_scope, key_id, key_prefix, key_owner, permissions}`

#### `kb_projects_list`
- 参数：`{}`
- 返回：`{projects:[{name,icon,sort}], total}`

#### `kb_tables_list`
- 参数：`{project?: string}`
- 返回：`{tables:[{id,name,note,project,group_name,icon,count,my_role}], total}`

#### `kb_table_get`
- 参数：`{table_id: int, include_hidden?: bool}`
- 返回：`{table:{…}, columns:[…], my_role}`

#### `kb_table_create`
- 参数：`{name, project?, group_name?, note?, icon?, columns?: [{key?,label,type?,options?,expr?,required?,width?,hidden?}]}`
- 返回：`{ok, id, name}`

#### `kb_table_update`
- 参数：`{table_id, name?, project?, group_name?, note?, icon?}`（只改传入字段）
- 返回：`{ok, id, name}`

#### `kb_columns_list`
- 参数：`{table_id, include_hidden?: bool}`
- 返回：`{columns:[…], total}`

#### `kb_column_get`
- 参数：`{table_id, column_id? | key?}`（至少一个）
- 返回：`{column:{…}}`

#### `kb_column_add`
- 参数：`{table_id, label, key?, type?("text|number|date|select|multiselect|checkbox|image|formula"), options?, option_colors?, expr?, width?, sort?, required?, hidden?, dup_warn?}`
- 返回：`{ok, id, key}`

#### `kb_column_update`
- 参数：`{table_id, column_id, label?, type?, options?, option_colors?, expr?, width?, sort?, required?, hidden?, dup_warn?}`
- 返回：`{ok, id, changed}`

#### `kb_rows_list`
- 参数：
  ```json
  {"table_id": 1, "page": 1, "size": 50, "q": "", "sort": "字段key",
   "dir": "asc|desc", "filters": {"字段key": "值"}}
  ```
  - `size`：1–1000，默认 50（**不支持 0=全部**，防止一次拉爆内存）；
  - `filters` 与 `GET /api/tables/{id}/rows` 的 `filters` 同结构：
    简单 `{列key: 值/值数组}`，或高级 `{logic:"and|or", conds:[{key,op,value,value2,logic,join}]}`。
- 返回：`{rows, total, facets}`
- 行结构：`{id, ver, data:{字段key→值}, created_at, updated_at}`（公式列已计算，隐藏列不返回）

#### `kb_row_get`
- 参数：`{table_id, row_id}`
- 返回：`{row}`

#### `kb_row_create`
- 参数：`{table_id, data:{字段key→值}, before_id?, after_id?, auto_order?}`
- 返回：`{ok, id, ver, pos, synced_back, sync_error}`
- 必填列规则与界面一致：新建空行放行；写空值到必填列由底层校验。
- **data 的键必须是字段 key**，不是显示名。

#### `kb_row_update`
- 参数：`{table_id, row_id, data:{字段key→新值}, ver}`
- `ver` 必填：用 `kb_row_get` / `kb_rows_list` 返回的当前 `ver`。
- 返回：`{ok, ver, row, synced_back, sync_error}`
- 版本不一致返回 `CONFLICT`（HTTP 仍是 200，`isError=true`）。

#### `kb_row_delete`
- 参数：`{table_id, row_id}`
- 返回：`{ok, id}`（软删，可在变动历史追踪）

#### `kb_views_list`
- 参数：`{table_id}`
- 返回：`{views:[{id,name,owner,mine,shared,config,updated_at}], can_share}`

#### `kb_view_get`
- 参数：`{table_id, view_id}`
- 返回：`{view:{…}}`

---

## 5. 错误模型

### 5.1 传输 / 协议错误（JSON-RPC `error`）

| HTTP | code | 含义 |
|---|---|---|
| 400 | `-32700` | JSON 解析失败 |
| 400 / 413 | `-32600` | 无效请求 / 空批量 / 批量超限 / 请求体过大 |
| 200 | `-32601` | 不支持的方法 |
| 200 | `-32602` | params / arguments 结构不对、未知工具 |
| 401 | `-32001` | 未认证 / API key 无效或作废 |
| 500 | `-32603` | 服务端内部错误（详情只进服务端日志） |

### 5.2 工具错误（`result.isError=true`）

`structuredContent.error = {code, message}`，`message` 可直接展示给用户。

| code | 含义 |
|---|---|
| `INVALID_ARGUMENT` | 参数类型/范围/枚举/业务校验不通过 |
| `UNAUTHORIZED` | 认证或游客限制 |
| `FORBIDDEN` | 无表/项目权限；API key 越权；只读用户写 |
| `NOT_FOUND` | 表/行/列/视图不存在 |
| `CONFLICT` | 行版本冲突（乐观锁） |
| `PAYLOAD_TOO_LARGE` | 超过大小限制 |
| `RATE_LIMITED` | 被限流 |
| `INTERNAL` | 服务端内部错误（不返回堆栈、SQL、密钥） |

---

## 6. 审计

所有写操作都写 `kb_audit`：

1. **业务审计**（与界面操作同名）：`create_row` / `update_row` / `delete_row` /
   `create_table` / `update_table` / `create_column` / `update_column` 等；
2. **MCP 网关审计**：`mcp_row_create` / `mcp_row_update` / `mcp_row_delete` /
   `mcp_table_create` / `mcp_table_update` / `mcp_column_add` / `mcp_column_update`。

`actor` 为登录账号名；API key 调用为 `api:<owner>`；本机调试为 `local-mcp`。
审计不记录完整行值，只记录工具名、表/行/列 id 和涉及字段名。

查看：`GET /api/tables/{tid}/audit?limit=100`（需要该表读权限）。

---

## 7. 安全与限制

- 权限在**每次工具调用**时校验：API key 表级范围、登录用户 `kb_perm`、只读/编辑角色；
  结构变更仅管理员/字段能力用户。
- MCP 端点不返回堆栈、SQL、数据库配置、密钥；内部异常只写服务端 stderr。
- API key 只存 hash；`kb_whoami` 只返回前缀，不返回明文。
- 请求体默认上限 4 MB；`size` ≤ 1000；批量 ≤ 50；`filters` 序列化 ≤ 20 KB。
- 没有实现：SSE 流、resources/prompts、sampling、会话续期、工具变更推送。
- MCP 是应用内端点，**单实例**部署下缓存失效是进程内的；多实例部署需自行评估。

---

## 8. Hermes 连接器配置示例

Hermes 的 `config.yaml`（`mcp_servers` 条目）推荐直接用表级 API key：

```yaml
mcp_servers:
  muma-kb:
    enabled: true
    url: https://kb.example.com/api/mcp
    headers:
      X-KB-Token: ${KB_MUMA_TOKEN}   # Hermes 支持 ${VAR} 展开，不要把明文写进仓库
```

- Hermes 看到 `url` 会先走 Streamable HTTP；本端点没有 `Mcp-Session-Id`，客户端不会发 GET SSE / DELETE，
  与 SDK 的无状态用法兼容。
- Hermes 默认会带 `MCP-Protocol-Version: 2025-11-25` 请求头；服务端忽略该头，并在 `initialize` 中
  协商为 `2025-06-18`（Hermes SDK 的握手版本集合包含它）。

通用 MCP 客户端（支持 Streamable HTTP）的 JSON 配置：

```json
{
  "name": "muma-kb",
  "type": "streamable-http",
  "url": "https://kb.example.com/api/mcp",
  "headers": {
    "X-KB-Token": "kbk_xxxxxxxxxxxxxxxx"
  }
}
```

使用登录会话时，先 `POST /__auth/login` 拿 Cookie，再把 Cookie 放进连接器请求头：

```json
{
  "url": "https://kb.example.com/api/mcp",
  "headers": {
    "Cookie": "kb_gate=<登录 Cookie 值>"
  }
}
```

### 8.1 本机 / 内网 Hermes 连接器（管理员显式放行）

Hermes 连接器默认只允许公网 `http(s)`。连接本机 8614（自签 HTTPS）时，管理员必须
在创建连接器时显式打开内网开关，并选择 TLS 策略；普通连接器仍保持默认拒绝。

```json
{
  "base_url": "https://127.0.0.1:8614/api/mcp",
  "auth_header_name": "X-KB-Token",
  "auth_scheme": "",
  "allow_private": true,
  "tls_verify": true,
  "tls_ca_cert": "D:\\2611项目\\多维表格\\auth_gate\\certs\\server.crt"
}
```

- 密钥用表级 API key，由 Hermes 以 Fernet 密文保存，接口只返回“已配置”。
- `allow_private: true` 只放行 loopback / RFC1918；`169.254.169.254`、
  `metadata.google.internal`、`0.0.0.0` 等仍然拒绝。
- `tls_verify: false` 也可以连接自签证书，但必须同时 `allow_private: true`；
  更推荐用 `tls_ca_cert` 固定证书，不关闭校验。

本机验证（不需要数据库以外的外部服务；需要应用已启动）：

```bash
curl -s http://127.0.0.1:8617/api/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}'
```

（本机 `run.py` 必须显式设置 `KB_ALLOW_NOAUTH=1`；正式环境请走 HTTPS 网关。）
