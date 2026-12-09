# -*- coding: utf-8 -*-
"""MCP 层回归测试（不需要数据库）。

覆盖：
- JSON-RPC / MCP 握手、工具清单、通知、批量、非法消息；
- 工具 CRUD 闭环（用内存 FakeService 验证协议与分发）；
- 认证解析（会话 / 表级 API key / 本机调试）；
- 权限拒绝（API key 跨表、只读用户写、字段/表结构仅用户可用）；
- 写操作审计（MCP 审计 + engine 的 actor 上下文）；
- 非法输入 / 内部错误脱敏（不泄露堆栈、SQL、密钥）。

真实业务函数（backend/modules/*）的 SQL 行为由既有 prelaunch_test.py 回归覆盖；
这里只验证新增的 MCP 适配层，不连数据库。
"""
import asyncio
import json
import queue

import pytest
from fastapi import HTTPException
from fastapi.responses import Response
from starlette.requests import Request

from backend import engine
from backend import mcp_server as srv
from backend import mcp_service as svc_mod
from backend.mcp_service import (KbService, McpAuthError, McpToolError,
                                 Principal)


# ---------------- 测试替身 ----------------

class FakeStore:
    def __init__(self):
        self.tables = {
            1: {'id': 1, 'name': '表A', 'note': '', 'project': '项目P',
                'group_name': '组A', 'icon': '📄', 'count': 1},
        }
        self.columns = {
            1: [{'id': 11, 'key': 'name', 'label': '名称', 'type': 'text',
                 'options': None, 'option_colors': None, 'expr': None,
                 'width': 0, 'sort': 0, 'required': False, 'hidden': False,
                 'dup_warn': False}],
        }
        self.rows = {
            1: [{'id': 101, 'ver': 1, 'data': {'name': 'a'},
                 'created_at': '2026-01-01 00:00:00', 'updated_at': '2026-01-01 00:00:00'}],
        }
        self.views = {
            1: [{'id': 201, 'name': '默认视图', 'owner': 'alice', 'mine': True,
                 'shared': False, 'config': {}, 'updated_at': '2026-01-01 00:00'}],
        }
        self._seq = {'table': 10, 'column': 20, 'row': 1000, 'view': 300}

    def next_id(self, kind):
        self._seq[kind] += 1
        return self._seq[kind]


class FakeService:
    """只实现工具方法的内存版本；权限范围与真实 KbService 的口径一致。"""

    def __init__(self, principal, store):
        self.p = principal
        self.store = store

    def _scope(self, tid):
        if self.p.is_key and int(tid) != int(self.p.key_table_id):
            raise McpToolError('FORBIDDEN', '当前 API key 只允许访问表 %s' % self.p.key_table_id)

    def _structural(self):
        if self.p.is_key:
            raise McpToolError('FORBIDDEN', 'API key 不能修改表/字段结构')

    def whoami(self, args):
        return self.p.describe()

    def projects_list(self, args):
        return {'projects': [{'name': '项目P', 'icon': '📁', 'sort': 0}], 'total': 1}

    def tables_list(self, args):
        ids = [self.p.key_table_id] if self.p.is_key else list(self.store.tables)
        rows = []
        for tid in ids:
            t = dict(self.store.tables[tid])
            t['my_role'] = 'row_editor' if self.p.is_key else 'editor'
            rows.append(t)
        return {'tables': rows, 'total': len(rows)}

    def table_get(self, args):
        tid = args['table_id']
        self._scope(tid)
        return {'table': self.store.tables[tid], 'columns': self.store.columns.get(tid, []),
                'my_role': 'row_editor' if self.p.is_key else 'editor'}

    def table_create(self, args):
        self._structural()
        tid = self.store.next_id('table')
        self.store.tables[tid] = {'id': tid, 'name': args['name'], 'note': args.get('note', ''),
                                  'project': args.get('project', ''), 'group_name': '',
                                  'icon': args.get('icon', '📄'), 'count': 0}
        self.store.columns[tid] = []
        return {'ok': True, 'id': tid, 'name': args['name']}

    def table_update(self, args):
        self._structural()
        tid = args['table_id']
        self.store.tables[tid].update({k: args[k] for k in ('name', 'note', 'project',
                                                           'group_name', 'icon') if k in args})
        return {'ok': True, 'id': tid}

    def columns_list(self, args):
        self._scope(args['table_id'])
        cols = self.store.columns.get(args['table_id'], [])
        return {'columns': cols, 'total': len(cols)}

    def column_get(self, args):
        self._scope(args['table_id'])
        for c in self.store.columns.get(args['table_id'], []):
            if c['id'] == args.get('column_id') or c['key'] == args.get('key'):
                return {'column': c}
        raise McpToolError('NOT_FOUND', '列不存在')

    def column_add(self, args):
        self._structural()
        tid = args['table_id']
        cid = self.store.next_id('column')
        col = {'id': cid, 'key': args.get('key') or args['label'], 'label': args['label'],
               'type': args.get('type', 'text'), 'options': args.get('options'),
               'option_colors': None, 'expr': args.get('expr'), 'width': 0,
               'sort': len(self.store.columns.get(tid, [])), 'required': False,
               'hidden': False, 'dup_warn': False}
        self.store.columns.setdefault(tid, []).append(col)
        return {'ok': True, 'id': cid, 'key': col['key']}

    def column_update(self, args):
        self._structural()
        tid = args['table_id']
        for c in self.store.columns[tid]:
            if c['id'] == args['column_id']:
                c.update({k: args[k] for k in ('label', 'type', 'options', 'expr') if k in args})
                return {'ok': True}
        raise McpToolError('NOT_FOUND', '列不存在')

    def rows_list(self, args):
        self._scope(args['table_id'])
        rows = self.store.rows.get(args['table_id'], [])
        page = args.get('page', 1)
        size = args.get('size', 50)
        start = (page - 1) * size
        return {'rows': rows[start:start + size], 'total': len(rows), 'facets': {}}

    def row_get(self, args):
        self._scope(args['table_id'])
        for r in self.store.rows.get(args['table_id'], []):
            if r['id'] == args['row_id']:
                return {'row': r}
        raise McpToolError('NOT_FOUND', '行不存在')

    def row_create(self, args):
        self._scope(args['table_id'])
        rid = self.store.next_id('row')
        row = {'id': rid, 'ver': 1, 'data': dict(args['data'])}
        self.store.rows.setdefault(args['table_id'], []).append(row)
        return {'ok': True, 'id': rid, 'ver': 1, 'pos': len(self.store.rows[args['table_id']])}

    def row_update(self, args):
        self._scope(args['table_id'])
        for r in self.store.rows.get(args['table_id'], []):
            if r['id'] == args['row_id']:
                if int(args['ver']) != int(r['ver']):
                    raise McpToolError('CONFLICT', '这行已被别人改过，请刷新后重试')
                r['data'].update(args['data'])
                r['ver'] += 1
                return {'ok': True, 'ver': r['ver'], 'row': r['data']}
        raise McpToolError('NOT_FOUND', '行不存在')

    def row_delete(self, args):
        self._scope(args['table_id'])
        rows = self.store.rows.get(args['table_id'], [])
        for i, r in enumerate(rows):
            if r['id'] == args['row_id']:
                rows.pop(i)
                return {'ok': True, 'id': args['row_id']}
        raise McpToolError('NOT_FOUND', '行不存在')

    def views_list(self, args):
        self._scope(args['table_id'])
        return {'views': self.store.views.get(args['table_id'], []), 'can_share': True}

    def view_get(self, args):
        self._scope(args['table_id'])
        for v in self.store.views.get(args['table_id'], []):
            if v['id'] == args['view_id']:
                return {'view': v}
        raise McpToolError('NOT_FOUND', '视图不存在')


# ---------------- 辅助 ----------------

def user_principal(role='admin', can_fields=True, username='alice', uid=1):
    return Principal(kind='user', username=username, role=role, uid=uid,
                     can_fields=can_fields,
                     user_ctx={'uid': uid, 'username': username, 'name': username,
                               'role': role, 'can_fields': can_fields, 'can_users': False})


def key_principal(table_id=1, owner='bot'):
    return Principal(kind='api_key', username='api:' + owner, role='api_key',
                     key_id=7, key_prefix='kbk_abc', key_table_id=table_id,
                     key_owner=owner)


def local_principal():
    return Principal(kind='local', username='local', role='admin', can_fields=True)


def rpc(method, params=None, mid=1):
    msg = {'jsonrpc': '2.0', 'id': mid, 'method': method}
    if params is not None:
        msg['params'] = params
    return msg


def call_tool(name, arguments, principal=None, service=None):
    return srv.handle_message(
        rpc('tools/call', {'name': name, 'arguments': arguments}),
        principal or user_principal(), service=service)


def payload(resp):
    assert 'result' in resp, resp
    return resp['result']['structuredContent']


def is_error(resp):
    return bool(resp.get('result', {}).get('isError'))


def error_code(resp):
    return payload(resp)['error']['code']


@pytest.fixture(autouse=True)
def _no_real_audit_worker(monkeypatch):
    """单元测试不连库：默认吞掉 MCP 审计，避免启动真实审计后台线程。"""
    monkeypatch.setattr(srv, 'audit', lambda *a, **k: None)


@pytest.fixture
def store():
    return FakeStore()


@pytest.fixture
def fake(store):
    return FakeService(user_principal(), store)


# ---------------- MCP / JSON-RPC 协议 ----------------

def test_initialize_and_tools_list(fake):
    resp = srv.handle_message(
        rpc('initialize', {'protocolVersion': '2025-06-18',
                           'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}),
        user_principal(), service=fake)
    result = resp['result']
    assert result['protocolVersion'] == '2025-06-18'
    assert result['serverInfo']['name'] == 'muma-kb'
    assert result['capabilities']['tools']['listChanged'] is False
    assert 'kb_whoami' in result['instructions']

    resp = srv.handle_message(rpc('tools/list'), user_principal(), service=fake)
    tools = resp['result']['tools']
    names = {t['name'] for t in tools}
    expected = {'kb_tables_list', 'kb_table_get', 'kb_table_create', 'kb_table_update',
                'kb_columns_list', 'kb_column_get', 'kb_column_add', 'kb_column_update',
                'kb_rows_list', 'kb_row_get', 'kb_row_create', 'kb_row_update',
                'kb_row_delete', 'kb_views_list', 'kb_view_get', 'kb_whoami',
                'kb_projects_list'}
    assert expected <= names
    assert len(names) == len(tools)                      # 工具名不重复
    for tool in tools:
        assert tool['inputSchema']['type'] == 'object'
        assert tool['annotations']['readOnlyHint'] in (True, False)


def test_unsupported_protocol_version_falls_back_to_latest(fake):
    resp = srv.handle_message(rpc('initialize', {'protocolVersion': '1999-01-01'}),
                              user_principal(), service=fake)
    assert resp['result']['protocolVersion'] == srv.SUPPORTED_PROTOCOL_VERSIONS[0]


def test_ping_and_notifications(fake):
    assert srv.handle_message(rpc('ping'), user_principal(), service=fake)['result'] == {}
    assert srv.handle_message({'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                              user_principal(), service=fake) is None
    assert srv.handle_message({'jsonrpc': '2.0', 'method': 'notifications/whatever'},
                              user_principal(), service=fake) is None


def test_batch_and_invalid_protocol_messages(fake):
    payloads = [rpc('ping', mid=1), rpc('tools/list', mid=2)]
    out = srv.handle_payload(payloads, user_principal(), service=fake)
    assert isinstance(out, list) and len(out) == 2
    assert srv.handle_payload([{'jsonrpc': '2.0', 'method': 'notifications/initialized'}],
                              user_principal(), service=fake) is None
    assert srv.handle_payload([], user_principal(), service=fake)['error']['code'] == -32600
    assert srv.handle_message({'id': 1, 'method': 'ping'}, user_principal(),
                              service=fake)['error']['code'] == -32600
    assert srv.handle_message({'jsonrpc': '2.0', 'id': 1}, user_principal(),
                              service=fake)['error']['code'] == -32600
    assert srv.handle_message(rpc('no/such'), user_principal(),
                              service=fake)['error']['code'] == -32601
    unknown = srv.handle_message(
        rpc('tools/call', {'name': 'kb_nope', 'arguments': {}}),
        user_principal(), service=fake)
    assert unknown['error']['code'] == -32602


# ---------------- CRUD 闭环 ----------------

def test_crud_roundtrip(fake):
    # 表 / 字段
    assert payload(call_tool('kb_tables_list', {}, service=fake))['total'] == 1
    detail = payload(call_tool('kb_table_get', {'table_id': 1}, service=fake))
    assert detail['table']['name'] == '表A'
    assert detail['columns'][0]['key'] == 'name'

    created_col = payload(call_tool('kb_column_add', {
        'table_id': 1, 'label': '备注', 'type': 'text'}, service=fake))
    assert created_col['ok'] and created_col['key'] == '备注'
    assert payload(call_tool('kb_columns_list', {'table_id': 1},
                             service=fake))['total'] == 2
    got_col = payload(call_tool('kb_column_get', {
        'table_id': 1, 'column_id': created_col['id']}, service=fake))
    assert got_col['column']['label'] == '备注'
    assert payload(call_tool('kb_column_update', {
        'table_id': 1, 'column_id': created_col['id'], 'label': '备注2'},
        service=fake))['ok']

    # 行
    rows = payload(call_tool('kb_rows_list', {'table_id': 1}, service=fake))
    assert rows['total'] == 1
    created = payload(call_tool('kb_row_create', {
        'table_id': 1, 'data': {'name': 'b'}}, service=fake))
    assert created['ok'] and created['ver'] == 1
    got = payload(call_tool('kb_row_get', {
        'table_id': 1, 'row_id': created['id']}, service=fake))
    assert got['row']['data']['name'] == 'b'
    updated = payload(call_tool('kb_row_update', {
        'table_id': 1, 'row_id': created['id'], 'data': {'name': 'c'},
        'ver': created['ver']}, service=fake))
    assert updated['ver'] == 2
    stale = call_tool('kb_row_update', {
        'table_id': 1, 'row_id': created['id'], 'data': {'name': 'd'},
        'ver': 1}, service=fake)
    assert is_error(stale) and error_code(stale) == 'CONFLICT'
    assert payload(call_tool('kb_row_delete', {
        'table_id': 1, 'row_id': created['id']}, service=fake))['ok']
    assert error_code(call_tool('kb_row_get', {
        'table_id': 1, 'row_id': created['id']}, service=fake)) == 'NOT_FOUND'

    # 视图
    views = payload(call_tool('kb_views_list', {'table_id': 1}, service=fake))
    assert views['views'][0]['name'] == '默认视图'
    assert payload(call_tool('kb_view_get', {
        'table_id': 1, 'view_id': 201}, service=fake))['view']['id'] == 201

    # 表结构（用户身份）
    new_table = payload(call_tool('kb_table_create', {
        'name': '新表', 'project': '项目P'}, service=fake))
    assert new_table['ok']
    assert payload(call_tool('kb_table_update', {
        'table_id': new_table['id'], 'name': '新表2'}, service=fake))['ok']
    names = {t['name'] for t in payload(call_tool('kb_tables_list', {}, service=fake))['tables']}
    assert '新表2' in names


# ---------------- 认证解析 ----------------

def test_resolve_principal_modes():
    with pytest.raises(McpAuthError):
        srv.resolve_principal('', None, allow_noauth=False)
    assert srv.resolve_principal('', None, allow_noauth=True).kind == 'local'

    row = {'id': 7, 'table_id': 3, 'key_prefix': 'kbk_abc', 'note': '机器人',
           'owner': 'bot', 'revoked': 0}
    p = srv.resolve_principal('kbk_secret', None, False, key_lookup=lambda t: row)
    assert p.kind == 'api_key' and p.key_table_id == 3 and p.actor == 'api:bot'
    with pytest.raises(McpAuthError):
        srv.resolve_principal('bad', None, False, key_lookup=lambda t: None)

    staff = {'uid': 2, 'username': 'bob', 'name': 'Bob', 'role': 'staff',
             'can_fields': False, 'can_users': False}
    p = srv.resolve_principal('', staff, False)
    assert p.kind == 'user' and p.username == 'bob'
    with pytest.raises(McpAuthError):
        srv.resolve_principal('', {'uid': 3, 'username': 'guest', 'role': 'guest'}, False)


# ---------------- 权限拒绝 ----------------

def test_api_key_cannot_cross_table_or_change_structure(fake_key=None):
    p = key_principal(table_id=1)
    fake = FakeService(p, FakeStore())

    cross = call_tool('kb_table_get', {'table_id': 2}, principal=p, service=fake)
    assert is_error(cross) and error_code(cross) == 'FORBIDDEN'
    cross_rows = call_tool('kb_rows_list', {'table_id': 2}, principal=p, service=fake)
    assert is_error(cross_rows) and error_code(cross_rows) == 'FORBIDDEN'

    for tool, args in (
            ('kb_table_create', {'name': 'x'}),
            ('kb_table_update', {'table_id': 1, 'name': 'x'}),
            ('kb_column_add', {'table_id': 1, 'label': 'x'}),
            ('kb_column_update', {'table_id': 1, 'column_id': 1, 'label': 'x'})):
        resp = call_tool(tool, args, principal=p, service=fake)
        assert is_error(resp) and error_code(resp) == 'FORBIDDEN', (tool, resp)

    # 本表行写入允许
    ok = call_tool('kb_row_create', {'table_id': 1, 'data': {'name': 'ok'}},
                   principal=p, service=fake)
    assert not is_error(ok) and payload(ok)['ok']


def test_real_service_key_scope_rejects_other_table_without_db():
    svc = KbService(key_principal(table_id=5))
    with pytest.raises(McpToolError) as exc:
        svc.rows_list({'table_id': 6})
    assert exc.value.code == 'FORBIDDEN'
    with pytest.raises(McpToolError) as exc:
        svc.row_create({'table_id': 6, 'data': {}})
    assert exc.value.code == 'FORBIDDEN'
    for fn, args in ((svc.table_create, {'name': 'x'}),
                     (svc.column_add, {'table_id': 5, 'label': 'x'}),
                     (svc.column_update, {'table_id': 5, 'column_id': 1, 'label': 'x'})):
        with pytest.raises(McpToolError) as exc:
            fn(args)
        assert exc.value.code == 'FORBIDDEN'


def test_real_service_delegates_to_existing_permission_checks(monkeypatch):
    """只读用户写：服务层必须调用 deps.need_table(write=True) 并转成 FORBIDDEN。"""
    calls = []

    def fake_need_table(tid, project=None, write=False):
        calls.append((tid, project, write))
        if write:
            raise HTTPException(403, '只读授权，不能修改数据')

    monkeypatch.setattr(svc_mod.deps, '_need', lambda tid: {'id': tid, 'project': 'P'})
    monkeypatch.setattr(svc_mod.deps, 'need_table', fake_need_table)

    svc = KbService(user_principal(role='staff', can_fields=False, username='viewer', uid=9))
    with pytest.raises(McpToolError) as exc:
        svc.row_create({'table_id': 1, 'data': {'x': 1}})
    assert exc.value.code == 'FORBIDDEN'
    assert calls and calls[-1][2] is True

    # 读：need_table(write=False) 放行后走现有 list_rows
    def fake_list_rows(tid, page=1, size=50, q='', sort='', dir='asc', filters=''):
        return Response(json.dumps({'rows': [], 'total': 0, 'facets': {}}),
                        media_type='application/json')

    monkeypatch.setattr(svc_mod.kb_rows, 'list_rows', fake_list_rows)
    out = svc.rows_list({'table_id': 1})
    assert out == {'rows': [], 'total': 0, 'facets': {}}
    assert calls[-1][2] is False


# ---------------- 真实服务层 -> 现有接口的接线（不连库） ----------------

def test_real_service_row_and_view_wiring(monkeypatch):
    """确认 KbService 把 MCP 参数正确装进现有接口的请求模型。"""
    monkeypatch.setattr(svc_mod.deps, '_need', lambda tid: {'id': tid, 'project': 'P'})
    monkeypatch.setattr(svc_mod.deps, 'need_table', lambda *a, **k: None)
    captured = {}

    def fake_create(tid, req):
        captured['create'] = (tid, req)
        return {'ok': True, 'id': 55, 'ver': 1, 'pos': 1}

    def fake_update(tid, rid, req):
        captured['update'] = (tid, rid, req)
        return {'ok': True, 'ver': 3, 'row': {'name': 'y'}}

    def fake_delete(tid, rid):
        captured['delete'] = (tid, rid)
        return {'ok': True}

    def fake_by_ids(tid, ids=''):
        captured['by_ids'] = (tid, ids)
        return Response(json.dumps({'rows': [{'id': int(ids), 'data': {}}]}),
                        media_type='application/json')

    def fake_views(tid):
        captured['views'] = tid
        return {'views': [{'id': 9, 'name': 'V'}], 'can_share': False}

    monkeypatch.setattr(svc_mod.kb_rows, 'create_row', fake_create)
    monkeypatch.setattr(svc_mod.kb_rows, 'update_row', fake_update)
    monkeypatch.setattr(svc_mod.kb_rows, 'delete_row', fake_delete)
    monkeypatch.setattr(svc_mod.kb_rows, 'rows_by_ids', fake_by_ids)
    monkeypatch.setattr(svc_mod.kb_views, 'list_views', fake_views)

    svc = KbService(user_principal())
    assert svc.row_create({'table_id': 1, 'data': {'name': 'x'},
                           'auto_order': True})['id'] == 55
    assert captured['create'][0] == 1
    assert captured['create'][1].data == {'name': 'x'}
    assert captured['create'][1].auto_order is True

    assert svc.row_update({'table_id': 1, 'row_id': 55, 'data': {'name': 'y'},
                           'ver': 2})['ver'] == 3
    assert captured['update'][1] == 55 and captured['update'][2].ver == 2

    assert svc.row_get({'table_id': 1, 'row_id': 55})['row']['id'] == 55
    assert captured['by_ids'] == (1, '55')

    assert svc.row_delete({'table_id': 1, 'row_id': 55})['ok']
    assert captured['delete'] == (1, 55)

    assert svc.views_list({'table_id': 1})['views'][0]['id'] == 9
    assert svc.view_get({'table_id': 1, 'view_id': 9})['view']['name'] == 'V'


def test_real_service_table_and_column_wiring(monkeypatch):
    table = {'id': 1, 'name': '旧名', 'note': '旧备注', 'project': 'P',
             'group_name': 'G', 'icon': '📄', 'count': 1}
    monkeypatch.setattr(svc_mod.deps, '_need', lambda tid: dict(table))
    monkeypatch.setattr(svc_mod.deps, 'need_table', lambda *a, **k: None)
    monkeypatch.setattr(svc_mod.deps, '_table_columns',
                        lambda tid, include_hidden=False: [{'key': 'name', 'hidden': False}])
    monkeypatch.setattr(svc_mod.deps, 'columns',
                        lambda tid, include_hidden=False: [{'id': 11, 'key': 'name',
                                                           'label': '名称'}])
    captured = {}

    def fake_table_create(req):
        captured['table_create'] = req
        return {'ok': True, 'id': 8, 'name': req.name}

    def fake_table_update(tid, req):
        captured['table_update'] = (tid, req)
        return {'ok': True}

    def fake_col_add(tid, req):
        captured['col_add'] = (tid, req)
        return {'ok': True, 'id': 12, 'key': 'k'}

    def fake_col_upd(tid, cid, req):
        captured['col_upd'] = (tid, cid, req)
        return {'ok': True}

    monkeypatch.setattr(svc_mod.kb_tables, 'create_table', fake_table_create)
    monkeypatch.setattr(svc_mod.kb_tables, 'update_table', fake_table_update)
    monkeypatch.setattr(svc_mod.kb_columns, 'add_column', fake_col_add)
    monkeypatch.setattr(svc_mod.kb_columns, 'update_column', fake_col_upd)

    svc = KbService(user_principal())
    detail = svc.table_get({'table_id': 1})
    assert detail['table']['name'] == '旧名' and detail['columns'][0]['key'] == 'name'

    assert svc.table_create({'name': '新表', 'project': 'P',
                             'columns': [{'label': '名称'}]})['id'] == 8
    assert captured['table_create'].name == '新表'

    # 只传 name：其余字段应保留旧值，不能被 TableReq 的默认空串洗掉
    assert svc.table_update({'table_id': 1, 'name': '新名'})['ok']
    req = captured['table_update'][1]
    assert req.name == '新名' and req.note == '旧备注'
    assert req.project == 'P' and req.group_name == 'G' and req.icon == '📄'

    assert svc.column_add({'table_id': 1, 'label': '备注',
                           'type': 'number'})['id'] == 12
    assert captured['col_add'][1].label == '备注'
    assert captured['col_add'][1].type == 'number'

    assert svc.column_update({'table_id': 1, 'column_id': 12,
                              'label': '备注2', 'width': 120})['changed'] is True
    patch = captured['col_upd'][2]
    assert patch.label == '备注2' and patch.width == 120


# ---------------- 审计 ----------------

def test_write_tools_emit_mcp_audit(monkeypatch):
    captured = []
    monkeypatch.setattr(srv, 'audit',
                        lambda tid, rid, action, detail=None, actor='':
                        captured.append((tid, rid, action, detail, actor)))
    store = FakeStore()
    p = user_principal()
    fake = FakeService(p, store)

    created = call_tool('kb_row_create', {'table_id': 1, 'data': {'name': 'x'}},
                        principal=p, service=fake)
    assert not is_error(created)
    assert captured[-1][0] == 1
    assert captured[-1][2] == 'mcp_row_create'
    assert captured[-1][4] == 'alice'
    assert captured[-1][3]['fields'] == ['name']

    call_tool('kb_rows_list', {'table_id': 1}, principal=p, service=fake)
    assert len(captured) == 1                      # 读操作不写审计

    call_tool('kb_row_update',
              {'table_id': 1, 'row_id': 101, 'data': {'name': 'z'}, 'ver': 1},
              principal=p, service=fake)
    assert captured[-1][2] == 'mcp_row_update' and captured[-1][1] == 101

    call_tool('kb_row_delete', {'table_id': 1, 'row_id': 101},
              principal=p, service=fake)
    assert captured[-1][2] == 'mcp_row_delete' and captured[-1][1] == 101

    call_tool('kb_column_update',
              {'table_id': 1, 'column_id': 11, 'label': '名称2'},
              principal=p, service=fake)
    assert captured[-1][2] == 'mcp_column_update'
    assert captured[-1][3]['column_id'] == 11

    key = key_principal(owner='robot')
    fake_key = FakeService(key, FakeStore())
    call_tool('kb_row_create', {'table_id': 1, 'data': {'name': 'y'}},
              principal=key, service=fake_key)
    assert captured[-1][4] == 'api:robot'

    # 建表没有 table_id，审计应记到返回的新表 id 上
    new_table = call_tool('kb_table_create', {'name': 'T2'}, principal=p, service=fake)
    assert captured[-1][0] == payload(new_table)['id']
    assert captured[-1][2] == 'mcp_table_create'

    # 失败不写 MCP 审计
    before = len(captured)
    failed = call_tool('kb_row_update',
                       {'table_id': 1, 'row_id': 999, 'data': {}, 'ver': 1},
                       principal=p, service=fake)
    assert is_error(failed)
    assert len(captured) == before


def test_engine_audit_uses_request_actor(monkeypatch):
    monkeypatch.setattr(engine, '_AUDIT_STARTED', True)   # 不启动后台线程
    while True:
        try:
            engine._AUDIT_Q.get_nowait()
        except queue.Empty:
            break
    token = engine.AUDIT_ACTOR.set('api:bot')
    try:
        engine.audit(1, 2, 'unit_test', {'x': 1})
    finally:
        engine.AUDIT_ACTOR.reset(token)
    tid, rid, action, actor, detail = engine._AUDIT_Q.get_nowait()
    assert (tid, rid, action, actor) == (1, 2, 'unit_test', 'api:bot')
    assert json.loads(detail) == {'x': 1}
    engine._AUDIT_Q.task_done()


# ---------------- 非法输入 / 错误脱敏 ----------------

def test_invalid_arguments_are_structured(fake):
    cases = [
        ('kb_table_get', {}),
        ('kb_table_get', {'table_id': '1'}),
        ('kb_table_get', {'table_id': True}),
        ('kb_table_get', {'table_id': 1, 'unknown_arg': 1}),
        ('kb_rows_list', {'table_id': 1, 'size': 0}),
        ('kb_rows_list', {'table_id': 1, 'size': 1001}),
        ('kb_rows_list', {'table_id': 1, 'page': '1'}),
        ('kb_rows_list', {'table_id': 1, 'filters': 'not-object'}),
        ('kb_rows_list', {'table_id': 1, 'dir': 'sideways'}),
        ('kb_row_create', {'table_id': 1, 'data': []}),
        ('kb_row_update', {'table_id': 1, 'row_id': 1, 'data': {}}),
        ('kb_column_add', {'table_id': 1, 'label': 'x', 'type': 'not-a-type'}),
        ('kb_table_create', {'name': ''}),
        ('kb_table_get', {'table_id': None}),
    ]
    for tool, args in cases:
        resp = call_tool(tool, args, service=fake)
        assert is_error(resp), (tool, args, resp)
        assert error_code(resp) == 'INVALID_ARGUMENT', (tool, args, resp)

    bad_args = srv.handle_message(
        rpc('tools/call', {'name': 'kb_tables_list', 'arguments': []}),
        user_principal(), service=fake)
    assert bad_args['error']['code'] == -32602


def test_internal_errors_do_not_leak_details(fake, capsys):
    def boom(args):
        raise RuntimeError('password=super-secret stack at /srv/app.py line 1')

    fake.rows_list = boom
    resp = call_tool('kb_rows_list', {'table_id': 1}, service=fake)
    assert is_error(resp)
    text = json.dumps(payload(resp), ensure_ascii=False) + resp['result']['content'][0]['text']
    assert 'super-secret' not in text
    assert error_code(resp) == 'INTERNAL'
    assert '内部错误' in text
    # 堆栈只进服务端日志
    err = capsys.readouterr().err
    assert 'RuntimeError' in err


def test_http_exception_and_value_error_mapping(fake):
    fake.rows_list = lambda args: (_ for _ in ()).throw(HTTPException(409, '行已被改过'))
    resp = call_tool('kb_rows_list', {'table_id': 1}, service=fake)
    assert error_code(resp) == 'CONFLICT'
    assert payload(resp)['error']['message'] == '行已被改过'

    fake.rows_list = lambda args: (_ for _ in ()).throw(ValueError('列「名称」必填'))
    resp = call_tool('kb_rows_list', {'table_id': 1}, service=fake)
    assert error_code(resp) == 'INVALID_ARGUMENT'
    assert '必填' in payload(resp)['error']['message']


# ---------------- HTTP 端点（无数据库） ----------------

def make_request(body: bytes, headers=None):
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {'type': 'http', 'http_version': '1.1', 'method': 'POST',
             'scheme': 'http', 'path': '/api/mcp', 'raw_path': b'/api/mcp',
             'query_string': b'', 'headers': raw_headers,
             'client': ('127.0.0.1', 12345), 'server': ('test', 80)}
    sent = {'done': False}

    async def receive():
        if sent['done']:
            return {'type': 'http.disconnect'}
        sent['done'] = True
        return {'type': 'http.request', 'body': body, 'more_body': False}

    return Request(scope, receive)


def _endpoint(body, headers=None, monkeypatch=None, allow_noauth=False, key_lookup=None):
    if monkeypatch is not None:
        monkeypatch.setenv('KB_ALLOW_NOAUTH', '1' if allow_noauth else '0')
        if key_lookup is not None:
            monkeypatch.setattr(svc_mod, 'lookup_api_key', key_lookup)
    req = make_request(body, headers)
    resp = asyncio.run(srv.mcp_http(req))
    return req, resp


def test_router_registration_and_http_methods(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.modules import mcp as mcp_route

    app = FastAPI()
    app.include_router(mcp_route.router)
    client = TestClient(app)

    monkeypatch.setenv('KB_ALLOW_NOAUTH', '1')
    resp = client.post('/api/mcp', json=rpc('initialize',
                                            {'protocolVersion': '2025-06-18'}))
    assert resp.status_code == 200
    assert resp.json()['result']['serverInfo']['name'] == 'muma-kb'
    assert client.get('/api/mcp').status_code == 405
    assert client.delete('/api/mcp').status_code == 405

    monkeypatch.setenv('KB_ALLOW_NOAUTH', '0')
    assert client.post('/api/mcp', json=rpc('ping')).status_code == 401


def test_http_endpoint_requires_auth(monkeypatch):
    body = json.dumps(rpc('initialize', {'protocolVersion': '2025-06-18'})).encode()
    req, resp = _endpoint(body, monkeypatch=monkeypatch, allow_noauth=False)
    assert resp.status_code == 401
    assert json.loads(resp.body)['error']['code'] == -32001


def test_http_endpoint_local_debug_initialize(monkeypatch):
    body = json.dumps(rpc('initialize', {'protocolVersion': '2025-06-18'})).encode()
    req, resp = _endpoint(body, monkeypatch=monkeypatch, allow_noauth=True)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    assert data['result']['serverInfo']['name'] == 'muma-kb'
    assert getattr(req.state, 'kb_mcp_readonly', False) is True


def test_http_endpoint_api_key_and_parse_errors(monkeypatch):
    row = {'id': 7, 'table_id': 1, 'key_prefix': 'kbk_abc',
           'note': 'bot', 'owner': 'bot', 'revoked': 0}
    body = json.dumps(rpc('initialize', {'protocolVersion': '2025-06-18'})).encode()
    req, resp = _endpoint(body, {'x-kb-token': 'kbk_secret'},
                          monkeypatch=monkeypatch, allow_noauth=False,
                          key_lookup=lambda t: row)
    assert resp.status_code == 200

    req, resp = _endpoint(b'{not json', monkeypatch=monkeypatch, allow_noauth=True)
    assert resp.status_code == 400
    assert json.loads(resp.body)['error']['code'] == -32700

    # NaN / Infinity 不是合法 JSON，直接拒绝（不能进结构化结果）
    req, resp = _endpoint(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":NaN}}',
                          monkeypatch=monkeypatch, allow_noauth=True)
    assert resp.status_code == 400
    assert json.loads(resp.body)['error']['code'] == -32700

    req, resp = _endpoint(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}).encode(),
                          monkeypatch=monkeypatch, allow_noauth=True)
    assert resp.status_code == 202
    assert resp.body == b''
