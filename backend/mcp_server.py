# -*- coding: utf-8 -*-
"""MCP（Model Context Protocol）HTTP 端点：POST /api/mcp。

形态：**Streamable HTTP 的无状态子集**——单个 POST 收发 JSON-RPC 2.0 消息，
响应统一 `application/json`（不建 SSE 流、不签发 Mcp-Session-Id）。
Hermes / Claude / 其它 MCP 客户端只要支持「Streamable HTTP」或「HTTP JSON-RPC」
即可连接；完整契约见 `docs/MCP-接口契约.md`。

协议层（本文件）只做：JSON-RPC 解析、初始化握手、工具清单、参数结构校验、
认证主体解析、错误收敛（不泄露堆栈 / SQL / 密钥）、写操作 MCP 审计。
业务实现见 `backend/mcp_service.py`（复用现有接口与权限）。
"""
from __future__ import annotations

import json
import os
import sys
import traceback

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from backend import deps
from backend import engine
from backend import mcp_service
from backend.deps import audit
from backend.mcp_service import (McpAuthError, McpToolError, Principal,
                                 error_from_http)

SERVER_NAME = 'muma-kb'
SERVER_TITLE = '牧马人线上多维表'
SERVER_VERSION = '1.0.0'

# 支持的最新协议版本排在最前面；客户端请求的不在列表里时回最新版（MCP 规范允许）
SUPPORTED_PROTOCOL_VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')

_INSTRUCTIONS = (
    '牧马人线上多维表（项目 → 分组 → Sheet）。建议先调用 kb_whoami 确认身份与范围；'
    '行更新必须带当前 ver（乐观锁）；API key 只能读写其所属单表的行。'
    '所有写操作都会记入变动历史。'
)


# ---------------- 工具定义 ----------------

def _obj(props: dict, required=()) -> dict:
    return {'type': 'object', 'properties': props,
            'required': list(required), 'additionalProperties': False}


_TABLE_ID = {'type': 'integer', 'minimum': 1, 'description': '表 ID'}
_ROW_ID = {'type': 'integer', 'minimum': 1, 'description': '行 ID'}
_COLUMN_ID = {'type': 'integer', 'minimum': 1, 'description': '列 ID'}

_READ = {'readOnlyHint': True, 'destructiveHint': False,
         'idempotentHint': True, 'openWorldHint': False}
_WRITE = {'readOnlyHint': False, 'destructiveHint': False,
          'idempotentHint': False, 'openWorldHint': False}
_DESTRUCTIVE = {'readOnlyHint': False, 'destructiveHint': True,
                'idempotentHint': True, 'openWorldHint': False}

_TOOLS = [
    {
        'name': 'kb_whoami',
        'title': '当前身份',
        'description': '返回本次 MCP 调用的认证方式、账号/密钥归属和权限范围。连接后建议先调用。',
        'inputSchema': _obj({}),
        'annotations': _READ,
        'handler': 'whoami', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_projects_list',
        'title': '项目列表',
        'description': '列出当前身份可见的项目。',
        'inputSchema': _obj({}),
        'annotations': _READ,
        'handler': 'projects_list', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_tables_list',
        'title': '表列表',
        'description': '列出当前身份可见的表（可按项目过滤）。API key 只返回其所属表。',
        'inputSchema': _obj({
            'project': {'type': 'string', 'maxLength': 160, 'description': '项目名（可选）'},
        }),
        'annotations': _READ,
        'handler': 'tables_list', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_table_get',
        'title': '表详情',
        'description': '读取一张表的元信息与字段列表。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'include_hidden': {'type': 'boolean', 'default': False,
                               'description': '是否包含隐藏列（默认 false）'},
        }, ('table_id',)),
        'annotations': _READ,
        'handler': 'table_get', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_table_create',
        'title': '新建表',
        'description': '新建一张表，可同时给出列定义。需要管理员；API key 不可用。',
        'inputSchema': _obj({
            'name': {'type': 'string', 'maxLength': 160, 'minLength': 1},
            'project': {'type': 'string', 'maxLength': 160},
            'group_name': {'type': 'string', 'maxLength': 80},
            'note': {'type': 'string', 'maxLength': 500},
            'icon': {'type': 'string', 'maxLength': 16},
            'columns': {'type': 'array', 'maxItems': 300, 'items': {'type': 'object'}},
        }, ('name',)),
        'annotations': _WRITE,
        'handler': 'table_create', 'write': True, 'key_allowed': False,
    },
    {
        'name': 'kb_table_update',
        'title': '修改表',
        'description': '修改表名/备注/项目/分组/图标。只改传入的字段。需要管理员；API key 不可用。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'name': {'type': 'string', 'maxLength': 160, 'minLength': 1},
            'project': {'type': 'string', 'maxLength': 160},
            'group_name': {'type': 'string', 'maxLength': 80},
            'note': {'type': 'string', 'maxLength': 500},
            'icon': {'type': 'string', 'maxLength': 16},
        }, ('table_id',)),
        'annotations': _WRITE,
        'handler': 'table_update', 'write': True, 'key_allowed': False,
    },
    {
        'name': 'kb_columns_list',
        'title': '字段列表',
        'description': '列出字段定义（key/label/type/options/公式等）。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'include_hidden': {'type': 'boolean', 'default': False},
        }, ('table_id',)),
        'annotations': _READ,
        'handler': 'columns_list', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_column_get',
        'title': '字段详情',
        'description': '按 column_id 或字段 key 读取单个字段。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'column_id': _COLUMN_ID,
            'key': {'type': 'string', 'maxLength': 120},
        }, ('table_id',)),
        'annotations': _READ,
        'handler': 'column_get', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_column_add',
        'title': '新增字段',
        'description': '给表加一列。需要管理员或字段管理能力；API key 不可用。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'label': {'type': 'string', 'maxLength': 200, 'minLength': 1},
            'key': {'type': 'string', 'maxLength': 120},
            'type': {'type': 'string', 'enum': list(deps.COL_TYPES), 'default': 'text'},
            'options': {'type': 'array'},
            'option_colors': {'type': 'object'},
            'expr': {'type': 'string', 'maxLength': 20000},
            'width': {'type': 'integer', 'minimum': 0, 'maximum': 32767},
            'sort': {'type': 'integer', 'minimum': 0, 'maximum': 2147483647},
            'required': {'type': 'boolean'},
            'hidden': {'type': 'boolean'},
            'dup_warn': {'type': 'boolean'},
        }, ('table_id', 'label')),
        'annotations': _WRITE,
        'handler': 'column_add', 'write': True, 'key_allowed': False,
    },
    {
        'name': 'kb_column_update',
        'title': '修改字段',
        'description': '修改列名/类型/选项/公式/宽度等。只改传入的字段。需要字段管理权限；API key 不可用。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'column_id': _COLUMN_ID,
            'label': {'type': 'string', 'maxLength': 200, 'minLength': 1},
            'type': {'type': 'string', 'enum': list(deps.COL_TYPES)},
            'options': {'type': 'array'},
            'option_colors': {'type': 'object'},
            'expr': {'type': 'string', 'maxLength': 20000},
            'width': {'type': 'integer', 'minimum': 0, 'maximum': 32767},
            'sort': {'type': 'integer', 'minimum': 0, 'maximum': 2147483647},
            'required': {'type': 'boolean'},
            'hidden': {'type': 'boolean'},
            'dup_warn': {'type': 'boolean'},
        }, ('table_id', 'column_id')),
        'annotations': _WRITE,
        'handler': 'column_update', 'write': True, 'key_allowed': False,
    },
    {
        'name': 'kb_rows_list',
        'title': '行列表 / 查询',
        'description': '分页读取行，支持关键词、排序和与界面同口径的筛选条件。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'page': {'type': 'integer', 'minimum': 1, 'default': 1},
            'size': {'type': 'integer', 'minimum': 1, 'maximum': 1000, 'default': 50},
            'q': {'type': 'string', 'maxLength': 200, 'description': '全文关键词'},
            'sort': {'type': 'string', 'maxLength': 120, 'description': '排序字段 key'},
            'dir': {'type': 'string', 'enum': ['asc', 'desc'], 'default': 'asc'},
            'filters': {'type': 'object',
                        'description': '筛选条件，与 GET /api/tables/{id}/rows 的 filters 同结构'},
        }, ('table_id',)),
        'annotations': _READ,
        'handler': 'rows_list', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_row_get',
        'title': '读取单行',
        'description': '按行 ID 读取一行（公式列已计算）。',
        'inputSchema': _obj({'table_id': _TABLE_ID, 'row_id': _ROW_ID},
                            ('table_id', 'row_id')),
        'annotations': _READ,
        'handler': 'row_get', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_row_create',
        'title': '新建行',
        'description': '新建一行。data 的键必须是字段 key（字段显示名不作为写入键）。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'data': {'type': 'object', 'description': '字段 key → 值'},
            'before_id': {'type': 'integer', 'minimum': 1},
            'after_id': {'type': 'integer', 'minimum': 1},
            'auto_order': {'type': 'boolean', 'default': False},
        }, ('table_id', 'data')),
        'annotations': _WRITE,
        'handler': 'row_create', 'write': True, 'key_allowed': True,
    },
    {
        'name': 'kb_row_update',
        'title': '修改行',
        'description': '按行 ID 修改字段。必须带当前 ver（乐观锁），冲突会返回 CONFLICT。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'row_id': _ROW_ID,
            'data': {'type': 'object', 'description': '要修改的字段 key → 新值'},
            'ver': {'type': 'integer', 'minimum': 0, 'description': '当前行版本号'},
        }, ('table_id', 'row_id', 'data', 'ver')),
        'annotations': _WRITE,
        'handler': 'row_update', 'write': True, 'key_allowed': True,
    },
    {
        'name': 'kb_row_delete',
        'title': '删除行',
        'description': '软删除一行（进入变动历史，可追踪）。',
        'inputSchema': _obj({'table_id': _TABLE_ID, 'row_id': _ROW_ID},
                            ('table_id', 'row_id')),
        'annotations': _DESTRUCTIVE,
        'handler': 'row_delete', 'write': True, 'key_allowed': True,
    },
    {
        'name': 'kb_views_list',
        'title': '视图列表',
        'description': '列出当前身份可见的保存视图（自己的 + 团队共享的）。',
        'inputSchema': _obj({'table_id': _TABLE_ID}, ('table_id',)),
        'annotations': _READ,
        'handler': 'views_list', 'write': False, 'key_allowed': True,
    },
    {
        'name': 'kb_view_get',
        'title': '视图详情',
        'description': '按 view_id 读取一个保存视图的配置。',
        'inputSchema': _obj({
            'table_id': _TABLE_ID,
            'view_id': {'type': 'integer', 'minimum': 1},
        }, ('table_id', 'view_id')),
        'annotations': _READ,
        'handler': 'view_get', 'write': False, 'key_allowed': True,
    },
]

TOOL_BY_NAME = {t['name']: t for t in _TOOLS}


# ---------------- JSON-RPC 基础 ----------------

def _error(mid, code: int, message: str) -> dict:
    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': code, 'message': message}}


def _jsonable(value):
    """保证 structuredContent 一定是合法 JSON；日期等未知类型转字符串。"""
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False, default=str))


def _ok(mid, result) -> dict:
    data = _jsonable(result if result is not None else {})
    return {
        'jsonrpc': '2.0', 'id': mid,
        'result': {
            'content': [{'type': 'text',
                         'text': json.dumps(data, ensure_ascii=False)}],
            'structuredContent': data,
            'isError': False,
        },
    }


def _tool_error(mid, err: McpToolError) -> dict:
    payload = {'error': {'code': err.code, 'message': err.message}}
    return {
        'jsonrpc': '2.0', 'id': mid,
        'result': {
            'content': [{'type': 'text', 'text': err.message}],
            'structuredContent': payload,
            'isError': True,
        },
    }


# ---------------- 参数结构校验（inputSchema 的轻量实现） ----------------

_TYPE_CHECKS = {
    'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
    'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    'string': lambda v: isinstance(v, str),
    'boolean': lambda v: isinstance(v, bool),
    'object': lambda v: isinstance(v, dict),
    'array': lambda v: isinstance(v, list),
}


def _invalid(name: str, message: str):
    raise McpToolError('INVALID_ARGUMENT', '%s：%s' % (name, message))


def validate_arguments(spec: dict, args: dict):
    """按工具的 inputSchema 校验顶层参数（类型/必填/范围/枚举/未知字段）。

    深层业务语义（字段类型是否存在、列 id 是否属于该表等）由服务层继续校验。
    """
    if not isinstance(args, dict):
        _invalid('arguments', '必须是对象')
    schema = spec['inputSchema']
    props = schema.get('properties') or {}
    for key in args:
        if key not in props:
            _invalid(key, '未知参数')
    for key in schema.get('required') or ():
        if key not in args or args[key] is None:
            _invalid(key, '必填')
    for key, value in args.items():
        if value is None:
            _invalid(key, '不能为 null（不需要时请省略）')
        ps = props.get(key) or {}
        typ = ps.get('type')
        check = _TYPE_CHECKS.get(typ)
        if check and not check(value):
            _invalid(key, '类型必须是 %s' % typ)
        if typ == 'integer':
            if 'minimum' in ps and value < ps['minimum']:
                _invalid(key, '不能小于 %s' % ps['minimum'])
            if 'maximum' in ps and value > ps['maximum']:
                _invalid(key, '不能大于 %s' % ps['maximum'])
        elif typ == 'string':
            if 'maxLength' in ps and len(value) > ps['maxLength']:
                _invalid(key, '不能超过 %s 个字' % ps['maxLength'])
            if 'minLength' in ps and len(value) < ps['minLength']:
                _invalid(key, '不能少于 %s 个字' % ps['minLength'])
            if ps.get('enum') is not None and value not in ps['enum']:
                _invalid(key, '取值不在允许范围内')
        elif typ == 'array':
            if 'maxItems' in ps and len(value) > ps['maxItems']:
                _invalid(key, '最多 %s 项' % ps['maxItems'])
            item_type = (ps.get('items') or {}).get('type')
            item_check = _TYPE_CHECKS.get(item_type)
            if item_check:
                for i, item in enumerate(value):
                    if not item_check(item):
                        _invalid(key, '第 %s 项类型必须是 %s' % (i + 1, item_type))


# ---------------- 认证主体 ----------------

def _allow_noauth() -> bool:
    return os.environ.get('KB_ALLOW_NOAUTH') == '1'


def resolve_principal(x_kb_token: str, auth_user: dict | None,
                      allow_noauth: bool, key_lookup=None) -> Principal:
    """认证优先级：X-KB-Token > 登录会话 > 本机调试开关。

    生产环境由 auth_gate 先把未登录请求挡掉；这里再校验一次，避免有人绕过网关
    直连应用端口时 MCP 变成“裸奔”接口。
    """
    token = (x_kb_token or '').strip()
    if token:
        row = (key_lookup or mcp_service.lookup_api_key)(token)
        if not row:
            raise McpAuthError('API key 无效或已作废')
        owner = str(row.get('owner') or '')
        note = str(row.get('note') or '')
        return Principal(
            kind='api_key', username=('api:' + (owner or note or ('key#%s' % row['id'])))[:64],
            role='api_key', key_id=int(row['id']), key_prefix=str(row.get('key_prefix') or ''),
            key_table_id=int(row['table_id']), key_owner=owner, key_note=note)
    if auth_user:
        role = auth_user.get('role')
        if role not in ('admin', 'staff'):
            raise McpAuthError('当前账号无权使用 MCP（需要 admin 或 staff）')
        return Principal(
            kind='user', username=str(auth_user.get('username') or ''),
            role=role, uid=int(auth_user.get('uid') or 0),
            can_fields=bool(auth_user.get('can_fields')),
            user_ctx={'uid': int(auth_user.get('uid') or 0),
                      'username': str(auth_user.get('username') or ''),
                      'name': str(auth_user.get('name') or auth_user.get('username') or ''),
                      'role': role,
                      'can_fields': bool(auth_user.get('can_fields')),
                      'can_users': bool(auth_user.get('can_users'))})
    if allow_noauth:
        return Principal(kind='local', username='local', role='admin', can_fields=True)
    raise McpAuthError('未认证：请提供登录会话（Cookie / Bearer）或 X-KB-Token')


# ---------------- 工具调用 ----------------

def _run_with_context(principal: Principal, fn, args: dict):
    """在正确的权限 / 审计上下文里执行工具。

    - user：使用 auth_gate 注入的登录用户（没有时按 staff 最小权限处理，绝不回退成管理员）；
    - api_key / local：合成管理员上下文只用于通过底层 need_table 的“已登录”判断，
      真正的范围限制在 KbService 里按 key.table_id 执行；
    - AUDIT_ACTOR：底层 create_row/update_row 等未显式传 actor 的审计会记到这个名称。
    """
    tokens = []
    if principal.kind == 'user':
        ctx = principal.user_ctx or {
            'uid': principal.uid, 'username': principal.username,
            'name': principal.username, 'role': principal.role,
            'can_fields': principal.can_fields, 'can_users': False}
        tokens.append((deps.AUTH_USER, deps.AUTH_USER.set(ctx)))
    else:
        tokens.append((deps.AUTH_USER, deps.AUTH_USER.set({
            'uid': 0, 'user_id': 0, 'username': principal.actor,
            'name': principal.actor, 'role': 'admin',
            'can_fields': True, 'can_users': False})))
    tokens.append((engine.AUDIT_ACTOR, engine.AUDIT_ACTOR.set(principal.actor)))
    try:
        return fn(args)
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)


def _audit_write(principal: Principal, spec: dict, args: dict, result):
    """MCP 层的写操作审计（底层业务函数自己也会记领域审计）。

    失败不影响工具结果：审计入队是尽力而为（引擎内部也不会抛异常）。
    """
    try:
        tid = args.get('table_id')
        rid = args.get('row_id')
        if isinstance(result, dict):
            if tid is None and spec['handler'] == 'table_create':
                tid = result.get('id')
            if rid is None and spec['handler'] == 'row_create':
                rid = result.get('id')
        if tid is None:
            return
        detail = {'tool': spec['name']}
        for key in ('table_id', 'row_id', 'column_id', 'name', 'label', 'key', 'ver'):
            if key in args:
                detail[key] = args[key]
        if isinstance(args.get('data'), dict):
            # 只记改了哪些字段，不把整行值再抄一份进审计
            detail['fields'] = sorted(args['data'])[:50]
        if isinstance(result, dict):
            if result.get('id') is not None and 'row_id' not in detail:
                detail['result_id'] = result.get('id')
            if result.get('ver') is not None:
                detail['ver'] = result.get('ver')
        audit(int(tid), int(rid) if rid is not None else None,
              'mcp_' + spec['handler'], detail, actor=principal.actor)
    except Exception as exc:                       # 审计不能反过来弄失败请求
        print(f'[mcp] audit write failed: {exc!r}', file=sys.stderr, flush=True)


def _call_tool(name: str, args: dict, principal: Principal, service=None):
    spec = TOOL_BY_NAME[name]
    validate_arguments(spec, args)
    if principal.is_key and not spec['key_allowed']:
        raise McpToolError('FORBIDDEN', '当前凭证只能读写单表行数据，不能修改表/字段结构')
    svc = service if service is not None else mcp_service.KbService(principal)
    result = _run_with_context(principal, getattr(svc, spec['handler']), args)
    if spec.get('write'):
        _audit_write(principal, spec, args, result)
    return result


def payload_has_write(payload) -> bool:
    """端点据此决定是否让应用层做缓存失效：纯读的 POST 不应清空全库缓存。"""
    items = payload if isinstance(payload, list) else [payload]
    for msg in items:
        if not isinstance(msg, dict) or msg.get('method') != 'tools/call':
            continue
        params = msg.get('params')
        if isinstance(params, dict):
            spec = TOOL_BY_NAME.get(params.get('name'))
            if spec and spec.get('write'):
                return True
    return False


# ---------------- 消息分发 ----------------

def _initialize_result(params: dict) -> dict:
    requested = params.get('protocolVersion') if isinstance(params, dict) else None
    version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
    return {
        'protocolVersion': version,
        'capabilities': {'tools': {'listChanged': False}},
        'serverInfo': {'name': SERVER_NAME, 'title': SERVER_TITLE,
                       'version': SERVER_VERSION},
        'instructions': _INSTRUCTIONS,
    }


def handle_message(message, principal: Principal, service=None):
    """处理一条 JSON-RPC 消息；通知返回 None。"""
    if not isinstance(message, dict):
        return _error(None, -32600, '无效的 JSON-RPC 消息')
    if message.get('jsonrpc') != '2.0':
        return _error(message.get('id'), -32600, 'jsonrpc 必须是 "2.0"')
    method = message.get('method')
    if not isinstance(method, str) or not method:
        return _error(message.get('id'), -32600, '缺少 method')
    mid = message.get('id')
    has_id = 'id' in message

    if method.startswith('notifications/'):
        return None                       # initialized / cancelled 等：不需要回复
    if not has_id:
        return None                       # 其它通知也不回复（JSON-RPC 2.0）

    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': mid, 'result': _initialize_result(message.get('params'))}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'logging/setLevel':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid,
                'result': {'tools': [{k: t[k] for k in
                                      ('name', 'title', 'description', 'inputSchema', 'annotations')}
                                     for t in _TOOLS]}}
    if method == 'tools/call':
        params = message.get('params')
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _error(mid, -32602, 'params 必须是对象')
        name = params.get('name')
        if not isinstance(name, str) or name not in TOOL_BY_NAME:
            return _error(mid, -32602, '未知工具：%s' % name if isinstance(name, str) else '缺少工具名')
        args = params.get('arguments')
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _error(mid, -32602, 'arguments 必须是对象')
        try:
            result = _call_tool(name, args, principal, service=service)
        except McpToolError as exc:
            return _tool_error(mid, exc)
        except HTTPException as exc:
            return _tool_error(mid, error_from_http(exc))
        except ValueError as exc:
            # norm_val / Pydantic 的 ValueError 是用户可读提示
            msg = str(exc) if str(exc) else '参数值不合法'
            return _tool_error(mid, McpToolError('INVALID_ARGUMENT', msg[:300]))
        except TypeError as exc:
            # TypeError 通常是代码 bug，不能当“用户输入错误”糊弄过去
            _log_internal('tools/call %s TypeError' % name, exc)
            return _tool_error(mid, McpToolError('INTERNAL', '内部错误，已记录日志'))
        except Exception as exc:          # noqa: BLE001 —— 绝不能把堆栈透给调用方
            _log_internal('tools/call %s' % name, exc)
            return _tool_error(mid, McpToolError('INTERNAL', '内部错误，已记录日志'))
        return _ok(mid, result)
    return _error(mid, -32601, '不支持的方法：%s' % method)


def handle_payload(payload, principal: Principal, service=None):
    """处理单条或批量 JSON-RPC；全是通知时返回 None（HTTP 202）。"""
    if isinstance(payload, list):
        if not payload:
            return _error(None, -32600, '空批量请求')
        if len(payload) > 50:
            return _error(None, -32600, '批量请求最多 50 条')
        out = []
        for message in payload:
            resp = handle_message(message, principal, service=service)
            if resp is not None:
                out.append(resp)
        return out or None
    return handle_message(payload, principal, service=service)


def _log_internal(where: str, exc: Exception):
    print(f'[mcp] {where} 内部错误：{exc!r}', file=sys.stderr, flush=True)
    traceback.print_exc()


# ---------------- HTTP 入口 ----------------

def _error_response(mid, code: int, message: str, status: int, headers=None):
    return JSONResponse(_error(mid, code, message), status_code=status,
                        headers=headers or {'Cache-Control': 'no-store'})


async def mcp_http(request) -> Response:
    """POST /api/mcp：Streamable HTTP（无状态、JSON 响应）。"""
    try:
        limit = max(1, int(os.environ.get('KB_MCP_MAX_BODY_MB', '4'))) * 1024 * 1024
    except ValueError:
        limit = 4 * 1024 * 1024
    # 分块读，超过上限立即停：不能先把超大请求整个读进内存再判断
    chunks, total = [], 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                return _error_response(None, -32600,
                                       '请求体不能超过 %s MB' % (limit // 1048576), 413)
            chunks.append(chunk)
    except Exception as exc:              # 客户端中断 / 传输层错误
        _log_internal('read_body', exc)
        return _error_response(None, -32700, '读取请求体失败', 400)
    raw = b''.join(chunks)
    def _reject_constant(value):
        # Python 的 json 默认接受 NaN / Infinity，但它们不是合法 JSON，也不能进结构化结果
        raise ValueError('invalid JSON constant: %s' % value)

    try:
        payload = json.loads(raw.decode('utf-8') if raw else '',
                             parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _error_response(None, -32700, 'JSON 解析失败', 400)

    try:
        principal = resolve_principal(
            request.headers.get('x-kb-token') or '',
            deps.AUTH_USER.get(), _allow_noauth())
    except McpAuthError as exc:
        return _error_response(None, -32001, str(exc), 401,
                               {'Cache-Control': 'no-store',
                                'WWW-Authenticate': 'Bearer'})
    except Exception as exc:              # 密钥查询失败等：不把内部信息返回给调用方
        _log_internal('resolve_principal', exc)
        return _error_response(None, -32603, '内部错误，已记录日志', 500)

    # 纯读调用不触发全库缓存失效（应用层中间件根据这个标记跳过）
    if not payload_has_write(payload):
        request.state.kb_mcp_readonly = True

    try:
        result = await run_in_threadpool(handle_payload, payload, principal)
    except Exception as exc:              # noqa: BLE001
        _log_internal('handle_payload', exc)
        return _error_response(None, -32603, '内部错误，已记录日志', 500)
    if result is None:
        return Response(status_code=202, headers={'Cache-Control': 'no-store'})
    return JSONResponse(result, headers={'Cache-Control': 'no-store'})
