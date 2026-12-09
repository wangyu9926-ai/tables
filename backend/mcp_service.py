# -*- coding: utf-8 -*-
"""MCP 工具的服务层：把 MCP 参数适配到项目内已有的接口 / 引擎函数。

设计原则：
- **不复制业务逻辑**：行的新建/修改/删除、表/字段变更全部调用
  `backend/modules/*.py` 里的处理函数，权限（need_table / _need_admin / _need_fields）、
  乐观锁、必填校验、汇总同步、缓存失效、领域审计都复用现有实现。
- **只做适配**：MCP 参数校验、API key 的表级范围限制、结构化错误。
- **不直连 SQL 写数据**：除读取表清单/密钥外，写操作一律走现有函数。

鉴权主体由 `backend/mcp_server.py` 解析后传入：
- `user`：登录会话（auth_gate 的 Cookie / Bearer），按 kb_perm 项目/表授权；
- `api_key`：表级写入密钥（X-KB-Token），只能访问密钥所属的那一张表，只能读写行；
- `local`：仅 KB_ALLOW_NOAUTH=1 的本机调试模式，等同管理员。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from backend import deps
from backend.modules import columns as kb_columns
from backend.modules import rows as kb_rows
from backend.modules import tables as kb_tables
from backend.modules import views as kb_views


# ---------------- 结构化错误 ----------------

class McpToolError(Exception):
    """工具执行错误：会以 tools/call 的 isError 结果返回，不泄露堆栈。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class McpAuthError(Exception):
    """认证失败：HTTP 401 + JSON-RPC error。"""


_HTTP_CODES = {
    400: 'INVALID_ARGUMENT',
    401: 'UNAUTHORIZED',
    403: 'FORBIDDEN',
    404: 'NOT_FOUND',
    409: 'CONFLICT',
    413: 'PAYLOAD_TOO_LARGE',
    422: 'INVALID_ARGUMENT',
    429: 'RATE_LIMITED',
}


def error_from_http(exc: HTTPException) -> McpToolError:
    """把现有接口抛出的 HTTPException 转成稳定的 MCP 错误码。

    detail 都是项目里写好的用户可读提示（不含 SQL / 堆栈 / 密钥），可以直接透出。
    """
    detail = exc.detail if isinstance(exc.detail, str) else ''
    code = _HTTP_CODES.get(int(exc.status_code or 500), 'TOOL_ERROR')
    return McpToolError(code, detail or '请求被拒绝')


# ---------------- 认证主体 ----------------

@dataclass(frozen=True)
class Principal:
    kind: str                       # user | api_key | local
    username: str = ''
    role: str = ''                  # admin | staff | api_key | admin(local)
    uid: int = 0
    can_fields: bool = False
    key_id: int = 0
    key_prefix: str = ''
    key_table_id: int = 0
    key_owner: str = ''
    key_note: str = ''
    user_ctx: dict | None = None    # auth_gate 注入的登录用户上下文（用户主体）

    @property
    def is_key(self) -> bool:
        return self.kind == 'api_key'

    @property
    def actor(self) -> str:
        """审计里的调用方名称（kb_audit.actor 上限 64 字）。"""
        if self.is_key:
            name = self.key_owner or self.key_note or ('key#%s' % self.key_id)
            return ('api:' + name)[:64]
        if self.kind == 'local':
            return 'local-mcp'
        return (self.username or 'mcp')[:64]

    def describe(self) -> dict:
        return {
            'authenticated': True,
            'auth_kind': self.kind,
            'username': self.username,
            'role': self.role,
            'uid': self.uid,
            'can_fields': bool(self.can_fields),
            'table_scope': int(self.key_table_id) if self.is_key else None,
            'key_id': self.key_id if self.is_key else None,
            'key_prefix': self.key_prefix if self.is_key else '',
            'key_owner': self.key_owner if self.is_key else '',
        }


def lookup_api_key(token: str):
    """按明文密钥查 kb_apikey（只存 sha256）；不存在 / 已作废返回 None。

    与 deps._key_auth 同一套口径，只是这里还不知道表 id，所以先按 hash 查。
    """
    token = (token or '').strip()
    if not token:
        return None
    row = deps.q(
        "SELECT id,table_id,key_prefix,note,owner,revoked FROM kb_apikey "
        "WHERE key_hash=%s", (deps._key_hash(token),), one=True)
    if not row or int(row.get('revoked') or 0):
        return None
    return row


# ---------------- 参数校验工具 ----------------

def _err(name: str, message: str):
    raise McpToolError('INVALID_ARGUMENT', '%s：%s' % (name, message))


def _as_int(args: dict, name: str, required: bool = False, default=None,
            minimum=None, maximum=None):
    if name not in args or args[name] is None:
        if required:
            _err(name, '必填')
        return default
    v = args[name]
    if isinstance(v, bool) or not isinstance(v, int):
        _err(name, '必须是整数')
    if minimum is not None and v < minimum:
        _err(name, '不能小于 %s' % minimum)
    if maximum is not None and v > maximum:
        _err(name, '不能大于 %s' % maximum)
    return v


def _as_str(args: dict, name: str, required: bool = False, default=None,
            max_len: int | None = None, strip: bool = True, allow_empty: bool = True):
    if name not in args or args[name] is None:
        if required:
            _err(name, '必填')
        return default
    v = args[name]
    if not isinstance(v, str):
        _err(name, '必须是文本')
    if strip:
        v = v.strip()
    if max_len is not None and len(v) > max_len:
        _err(name, '不能超过 %s 个字' % max_len)
    if not allow_empty and not v:
        _err(name, '不能为空')
    return v


def _as_bool(args: dict, name: str, default=None):
    if name not in args or args[name] is None:
        return default
    v = args[name]
    if not isinstance(v, bool):
        _err(name, '必须是布尔值')
    return v


def _as_dict(args: dict, name: str, required: bool = False):
    if name not in args or args[name] is None:
        if required:
            _err(name, '必填')
        return None
    v = args[name]
    if not isinstance(v, dict):
        _err(name, '必须是对象')
    return v


def _as_list(args: dict, name: str):
    if name not in args or args[name] is None:
        return None
    v = args[name]
    if not isinstance(v, list):
        _err(name, '必须是数组')
    return v


def _table_id(args: dict) -> int:
    return _as_int(args, 'table_id', required=True, minimum=1)


def _row_id(args: dict) -> int:
    return _as_int(args, 'row_id', required=True, minimum=1)


def _decode_response(resp) -> dict:
    """现有接口有些返回 Response（_json_response），有些直接返回 dict。"""
    if isinstance(resp, dict):
        return resp
    body = getattr(resp, 'body', resp)
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode('utf-8')
    if isinstance(body, str):
        try:
            data = json.loads(body)
        except ValueError:
            raise McpToolError('INTERNAL', '服务返回了无法解析的内容') from None
        if isinstance(data, dict):
            return data
    raise McpToolError('INTERNAL', '服务返回了意外的内容')


# ---------------- 服务实现 ----------------

class KbService:
    """真实项目后端的 MCP 适配器。每个公开方法对应一个 MCP 工具。"""

    def __init__(self, principal: Principal):
        self.p = principal

    # ---- 权限 ----

    def _get_table(self, tid: int) -> dict:
        try:
            return deps._need(int(tid))
        except HTTPException as exc:
            raise error_from_http(exc) from None

    def _my_role(self, tid: int, table: dict) -> str:
        if self.p.is_key:
            return 'row_editor'
        return deps.table_role(tid, table.get('project') or '') or 'none'

    def _authorize_table(self, tid: int, write: bool = False) -> dict:
        """读/写一张表前的统一校验。

        - API key：只允许密钥所属的那张表；密钥本身代表行级写权限；
        - 登录用户：沿用 need_table（项目/表授权、viewer 只读）；
        - 本机调试：AUTH_USER 为合成管理员 / None，按管理员处理。
        """
        if self.p.is_key:
            if int(tid) != int(self.p.key_table_id):
                raise McpToolError(
                    'FORBIDDEN', '当前 API key 只允许访问表 %s' % self.p.key_table_id)
            return self._get_table(tid)
        table = self._get_table(tid)
        try:
            deps.need_table(int(tid), table.get('project') or '', write=write)
        except HTTPException as exc:
            raise error_from_http(exc) from None
        return table

    def _require_structural(self, action: str):
        """表/字段结构管理：API key 一律禁止（密钥只用于行数据写入）。"""
        if self.p.is_key:
            raise McpToolError(
                'FORBIDDEN', 'API key 只能读写单表行数据，不能%s' % action)

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except HTTPException as exc:
            raise error_from_http(exc) from None

    def _table_summary(self, t: dict, role: str, count: int | None = None) -> dict:
        return {
            'id': int(t['id']),
            'name': t.get('name') or '',
            'note': t.get('note') or '',
            'project': t.get('project') or '',
            'group_name': t.get('group_name') or '',
            'icon': t.get('icon') or '',
            'count': int(count if count is not None else (t.get('count') or 0)),
            'my_role': role,
        }

    # ---- 身份 / 项目 ----

    def whoami(self, args: dict) -> dict:
        d = self.p.describe()
        admin = (self.p.kind == 'local') or (self.p.role == 'admin')
        d['permissions'] = {
            'tables_read': True,
            'rows_write': self.p.is_key or admin or self.p.role == 'staff',
            'fields_write': False if self.p.is_key else bool(admin or self.p.can_fields),
            'tables_admin': bool(admin) and not self.p.is_key,
        }
        return d

    def projects_list(self, args: dict) -> dict:
        meta = deps._build_meta()
        if self.p.is_key:
            t = self._get_table(self.p.key_table_id)
            name = t.get('project') or ''
            prjs = [p for p in meta.get('projects') or [] if (p.get('name') or '') == name]
            if not prjs and name:
                prjs = [{'name': name, 'icon': '📁', 'sort': 999}]
        else:
            visible_tables = deps._apply_visibility(meta.get('tables') or [])
            prjs = deps._visible_projects(meta.get('projects') or [], visible_tables)
        out = [{'name': p.get('name') or '', 'icon': p.get('icon') or '',
                'sort': p.get('sort') or 0} for p in prjs]
        return {'projects': out, 'total': len(out)}

    # ---- 表 ----

    def tables_list(self, args: dict) -> dict:
        project = _as_str(args, 'project', max_len=160)
        if self.p.is_key:
            t = self._get_table(self.p.key_table_id)
            cnt = deps.q("SELECT COUNT(*) AS n FROM kb_row WHERE table_id=%s AND deleted=0",
                         (int(t['id']),), one=True)['n']
            return {'tables': [self._table_summary(t, 'row_editor', cnt)], 'total': 1}
        meta = deps._build_meta()
        tables = deps._apply_visibility(meta.get('tables') or [])
        if project:
            tables = [t for t in tables if (t.get('project') or '') == project]
        out = [self._table_summary(t, t.get('my_role') or 'viewer') for t in tables]
        return {'tables': out, 'total': len(out)}

    def table_get(self, args: dict) -> dict:
        tid = _table_id(args)
        include_hidden = bool(_as_bool(args, 'include_hidden', False))
        t = self._authorize_table(tid, write=False)
        cols = deps._table_columns(tid, include_hidden=include_hidden)
        count = t.get('count')
        if count is None:
            count = deps.q("SELECT COUNT(*) AS n FROM kb_row WHERE table_id=%s AND deleted=0",
                           (tid,), one=True)['n']
        return {'table': self._table_summary(t, self._my_role(tid, t), count),
                'columns': cols, 'my_role': self._my_role(tid, t)}

    def table_create(self, args: dict) -> dict:
        self._require_structural('建表')
        name = _as_str(args, 'name', required=True, max_len=160, allow_empty=False)
        note = _as_str(args, 'note', default='', max_len=500, strip=False)
        project = _as_str(args, 'project', default='', max_len=160)
        group_name = _as_str(args, 'group_name', default='', max_len=80)
        icon = _as_str(args, 'icon', default='📄', max_len=16)
        columns = _as_list(args, 'columns')
        if columns is not None:
            if len(columns) > 300:
                _err('columns', '最多 300 列')
            for c in columns:
                if not isinstance(c, dict):
                    _err('columns', '每一项都必须是对象')
        req = kb_tables.TableReq(name=name, note=note, project=project,
                                 group_name=group_name, icon=icon, columns=columns)
        return self._call(kb_tables.create_table, req)

    def table_update(self, args: dict) -> dict:
        self._require_structural('修改表')
        tid = _table_id(args)
        t = self._get_table(tid)
        name = _as_str(args, 'name', max_len=160, allow_empty=False)
        if 'name' in args and not name:
            _err('name', '不能为空')
        note = _as_str(args, 'note', default=None, max_len=500, strip=False)
        project = _as_str(args, 'project', max_len=160)
        group_name = _as_str(args, 'group_name', max_len=80)
        icon = _as_str(args, 'icon', max_len=16)
        req = kb_tables.TableReq(
            name=name if name is not None else (t.get('name') or ''),
            note=note if note is not None else (t.get('note') or ''),
            project=project if project is not None else (t.get('project') or ''),
            group_name=group_name if group_name is not None else (t.get('group_name') or ''),
            icon=icon if icon is not None else (t.get('icon') or '📄'))
        self._call(kb_tables.update_table, tid, req)
        return {'ok': True, 'id': tid,
                'name': name if name is not None else (t.get('name') or '')}

    # ---- 字段 ----

    def columns_list(self, args: dict) -> dict:
        tid = _table_id(args)
        include_hidden = bool(_as_bool(args, 'include_hidden', False))
        self._authorize_table(tid, write=False)
        cols = deps.columns(tid, include_hidden=include_hidden)
        return {'columns': cols, 'total': len(cols)}

    def column_get(self, args: dict) -> dict:
        tid = _table_id(args)
        cid = _as_int(args, 'column_id', minimum=1)
        key = _as_str(args, 'key', max_len=120, allow_empty=False)
        if cid is None and not key:
            _err('column_id', 'column_id 和 key 至少给一个')
        self._authorize_table(tid, write=False)
        cols = deps.columns(tid, include_hidden=True)
        found = None
        for c in cols:
            if cid is not None and int(c['id']) == int(cid):
                found = c
                break
            if key and c.get('key') == key:
                found = c
                break
        if not found:
            raise McpToolError('NOT_FOUND', '列不存在')
        return {'column': found}

    def column_add(self, args: dict) -> dict:
        self._require_structural('修改字段')
        tid = _table_id(args)
        self._get_table(tid)
        label = _as_str(args, 'label', required=True, max_len=200, allow_empty=False)
        typ = _as_str(args, 'type', default='text', max_len=20) or 'text'
        if typ not in deps.COL_TYPES:
            _err('type', '未知列类型 %s' % typ)
        key = _as_str(args, 'key', max_len=120)
        options = _as_list(args, 'options')
        option_colors = _as_dict(args, 'option_colors')
        expr = _as_str(args, 'expr', max_len=20000, strip=False)
        if typ == 'formula' and not expr:
            _err('expr', '公式列必须提供 expr')
        width = _as_int(args, 'width', minimum=0, maximum=32767)
        sort = _as_int(args, 'sort', minimum=0, maximum=2147483647)
        required = _as_bool(args, 'required')
        hidden = _as_bool(args, 'hidden')
        dup_warn = _as_bool(args, 'dup_warn')
        req = kb_columns.ColumnReq(
            label=label, key=key, type=typ, options=options,
            option_colors=option_colors, expr=expr, width=width, sort=sort,
            required=required, hidden=hidden, dup_warn=dup_warn)
        return self._call(kb_columns.add_column, tid, req)

    def column_update(self, args: dict) -> dict:
        self._require_structural('修改字段')
        tid = _table_id(args)
        cid = _as_int(args, 'column_id', required=True, minimum=1)
        self._get_table(tid)
        patch: dict[str, Any] = {}
        if 'label' in args:
            patch['label'] = _as_str(args, 'label', required=True, max_len=200,
                                     allow_empty=False)
        if 'type' in args:
            typ = _as_str(args, 'type', required=True, max_len=20)
            if typ not in deps.COL_TYPES:
                _err('type', '未知列类型 %s' % typ)
            patch['type'] = typ
        if 'options' in args:
            patch['options'] = _as_list(args, 'options')
        if 'option_colors' in args:
            patch['option_colors'] = _as_dict(args, 'option_colors')
        if 'expr' in args:
            patch['expr'] = _as_str(args, 'expr', max_len=20000, strip=False)
        if 'width' in args:
            patch['width'] = _as_int(args, 'width', minimum=0, maximum=32767)
        if 'sort' in args:
            patch['sort'] = _as_int(args, 'sort', minimum=0, maximum=2147483647)
        for flag in ('required', 'hidden', 'dup_warn'):
            if flag in args:
                patch[flag] = _as_bool(args, flag)
        if not patch:
            return {'ok': True, 'id': cid, 'changed': False}
        req = kb_columns.ColumnPatch(**patch)
        self._call(kb_columns.update_column, tid, cid, req)
        return {'ok': True, 'id': cid, 'changed': True}

    # ---- 行 ----

    def rows_list(self, args: dict) -> dict:
        tid = _table_id(args)
        page = _as_int(args, 'page', default=1, minimum=1)
        size = _as_int(args, 'size', default=50, minimum=1, maximum=1000)
        kw = _as_str(args, 'q', default='', max_len=200) or ''
        sort = _as_str(args, 'sort', default='', max_len=120) or ''
        direction = _as_str(args, 'dir', default='asc', max_len=4) or 'asc'
        if direction not in ('asc', 'desc'):
            _err('dir', '只能是 asc 或 desc')
        filters = args.get('filters')
        if filters is not None and not isinstance(filters, dict):
            _err('filters', '必须是对象')
        filters_json = ''
        if filters:
            try:
                filters_json = json.dumps(filters, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                _err('filters', '包含无法序列化的值')
            if len(filters_json) > 20000:
                _err('filters', '条件过大')
        self._authorize_table(tid, write=False)
        resp = self._call(kb_rows.list_rows, tid, page=page, size=size, q=kw,
                          sort=sort, dir=direction, filters=filters_json)
        data = _decode_response(resp)
        return {'rows': data.get('rows') or [], 'total': int(data.get('total') or 0),
                'facets': data.get('facets') or {}}

    def row_get(self, args: dict) -> dict:
        tid = _table_id(args)
        rid = _row_id(args)
        self._authorize_table(tid, write=False)
        data = _decode_response(self._call(kb_rows.rows_by_ids, tid, ids=str(rid)))
        rows = data.get('rows') or []
        if not rows:
            raise McpToolError('NOT_FOUND', '行不存在')
        return {'row': rows[0]}

    def row_create(self, args: dict) -> dict:
        tid = _table_id(args)
        data = _as_dict(args, 'data', required=True)
        if len(data) > 500:
            _err('data', '一次最多写 500 个字段')
        before = _as_int(args, 'before_id', minimum=1)
        after = _as_int(args, 'after_id', minimum=1)
        if before and after:
            _err('before_id', 'before_id 和 after_id 只能给一个')
        auto_order = bool(_as_bool(args, 'auto_order', False))
        self._authorize_table(tid, write=True)
        req = kb_rows.RowReq(data=data, before_id=before, after_id=after,
                             auto_order=auto_order)
        return self._call(kb_rows.create_row, tid, req)

    def row_update(self, args: dict) -> dict:
        tid = _table_id(args)
        rid = _row_id(args)
        data = _as_dict(args, 'data', required=True)
        if len(data) > 500:
            _err('data', '一次最多写 500 个字段')
        ver = _as_int(args, 'ver', required=True, minimum=0)
        self._authorize_table(tid, write=True)
        req = kb_rows.RowReq(data=data, ver=ver)
        return self._call(kb_rows.update_row, tid, rid, req)

    def row_delete(self, args: dict) -> dict:
        tid = _table_id(args)
        rid = _row_id(args)
        self._authorize_table(tid, write=True)
        self._call(kb_rows.delete_row, tid, rid)
        return {'ok': True, 'id': rid}

    # ---- 视图 ----

    def views_list(self, args: dict) -> dict:
        tid = _table_id(args)
        self._authorize_table(tid, write=False)
        data = self._call(kb_views.list_views, tid)
        if self.p.is_key:
            data['can_share'] = False       # API key 不提供保存/共享视图的能力
        return data

    def view_get(self, args: dict) -> dict:
        tid = _table_id(args)
        vid = _as_int(args, 'view_id', required=True, minimum=1)
        self._authorize_table(tid, write=False)
        data = self._call(kb_views.list_views, tid)
        for v in data.get('views') or []:
            if int(v.get('id') or 0) == int(vid):
                return {'view': v}
        raise McpToolError('NOT_FOUND', '视图不存在')
