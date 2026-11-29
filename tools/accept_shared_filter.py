# -*- coding: utf-8 -*-
"""表级共享筛选：只读验收 / 会话稳定性 / 权限 XFAIL。

默认打本机 https://127.0.0.1:8614（自签证书自动忽略校验），地址可用 KB_TEST_BASE 改。
和 prelaunch_test.py 同一口径：默认地址就是线上业务库，**不显式放行就拒绝运行**。

  python tools/accept_shared_filter.py                          # 只读检查（默认）
  python tools/accept_shared_filter.py --sessions 15            # 只读 + 15 个独立会话稳定性
  python tools/accept_shared_filter.py --perm                   # 追加权限 XFAIL + 多条件高级筛选回归（写 __pretest__ 临时数据，退出前清理）
  python tools/accept_shared_filter.py --cleanup                # 只清上次残留，不跑检查

--check（默认）不写任何数据：
  1) /api/meta 每张表的 shared_filter 字段存在；非空时结构合法（filters/sort/dir/kw/by/at）
  2) 非空的表按共享条件 GET 行：total == 返回行数（size=0）、<= 无筛选总数、重复两次一致
  3) 15 个独立会话各 GET 一次 /api/meta，同一张表的 shared_filter 必须完全一致

--perm 的权限用例是 opt-in：现在 viewer POST/DELETE shared-filter 仍是 200（views.py 还没加
write=True，协作台 #109 已登记），记 XFAIL；修好后自动变 PASS。它只碰 __pretest__ 前缀的
临时数据，退出前物理清理。**不要对生产库跑 --perm。**

管理员身份：与 prelaunch_test.py 一样从 kb_user 取一个启用中的 admin，再用 auth_gate/secret.key
本地签一个等价 token（不 import auth_gate.gate：导入会执行 init_schema，产生写操作）。
"""
import argparse
import atexit
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import warnings
from pathlib import Path

import requests

warnings.filterwarnings('ignore', message='Unverified HTTPS request')

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TAG = '__pretest__'
PROD_BASE = 'https://127.0.0.1:8614'
COOKIE = 'kb_gate'
SF_KEYS = ('filters', 'sort', 'dir', 'kw', 'by', 'at')

PASS = 0
FAIL = 0
XFAIL = 0
FAILS = []


def check(name, ok, detail=''):
    global PASS, FAIL
    if ok:
        PASS += 1
        print('PASS  ' + name)
    else:
        FAIL += 1
        FAILS.append('%s: %s' % (name, detail))
        print('FAIL  %s  %s' % (name, detail))


def xfail(name, detail):
    global XFAIL
    XFAIL += 1
    print('XFAIL %s  %s' % (name, detail))


def _secret() -> bytes:
    p = Path(os.environ.get('GATE_SECRET_PATH') or (ROOT / 'auth_gate' / 'secret.key'))
    try:
        s = p.read_bytes().strip()
    except OSError:
        raise SystemExit('找不到签名密钥 %s；若服务用 GATE_SECRET_PATH/GATE_DATA_DIR 启动，请同样导出。' % p)
    if len(s) < 32:
        raise SystemExit('签名密钥 %s 太短（<32 字节），不是有效的 gate 密钥。' % p)
    return s


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def issue_token(uid: int, username: str, role: str, tv: int = 0) -> str:
    """与 auth_gate.gate.issue_token 同一格式（HMAC-SHA256，12h）。"""
    now = int(time.time())
    payload = json.dumps({'uid': int(uid), 'sub': username, 'role': role, 'tv': int(tv or 0),
                          'iat': now, 'exp': now + 12 * 3600},
                         ensure_ascii=False, separators=(',', ':')).encode()
    sig = hmac.new(_secret(), payload, hashlib.sha256).digest()
    return _b64e(payload) + '.' + _b64e(sig)


class Api:
    def __init__(self, token=None):
        self.s = requests.Session()
        self.s.verify = False
        if token:
            self.s.cookies.set(COOKIE, token)
            self.s.headers['Authorization'] = 'Bearer ' + token

    def req(self, method, path, **kw):
        return self.s.request(method, BASE + path, timeout=30, **kw)

    def get(self, path, **kw):
        return self.req('GET', path, **kw)

    def post(self, path, body=None, **kw):
        return self.req('POST', path, json=body, **kw)

    def delete(self, path, **kw):
        return self.req('DELETE', path, **kw)


def j(r):
    try:
        return r.json()
    except Exception:
        return {'_raw': r.text[:200]}


# ---------------- 数据库直连（只用于读 admin / 清理临时数据） ----------------

def db():
    try:
        from backend.engine import q, ex
        return q, ex
    except Exception as e:
        raise SystemExit('连不上数据库配置（%s）；请在配好 backend/local.secrets.json 的部署目录里跑。' % e)


# ---------------- 只读检查 ----------------

def is_meta_table(tables, tid):
    return next((t for t in tables if int(t['id']) == int(tid)), None)


def sf_issue(sf):
    """非空 shared_filter 的结构检查；合法返回 None，否则返回原因。"""
    if not isinstance(sf, dict):
        return '不是对象（%r）' % (sf,)
    missing = [k for k in SF_KEYS if k not in sf]
    if missing:
        return '缺字段：' + ','.join(missing)
    if not isinstance(sf.get('filters'), dict):
        return 'filters 不是对象'
    for k in ('sort', 'kw', 'by', 'at'):
        if not isinstance(sf.get(k), str):
            return '%s 不是字符串' % k
    try:
        if int(sf.get('dir')) not in (1, -1):
            return 'dir 不是 1/-1：%r' % (sf.get('dir'),)
    except Exception:
        return 'dir 不是整数：%r' % (sf.get('dir'),)
    return None


def read_meta(api):
    r = api.get('/api/meta')
    if r.status_code != 200:
        raise SystemExit('/api/meta -> %s %s' % (r.status_code, r.text[:200]))
    d = j(r)
    return d.get('tables') or [], {
        int(t['id']): json.dumps(t.get('shared_filter'), sort_keys=True, ensure_ascii=False)
        for t in (d.get('tables') or [])}


def probe_rows(tid, sf):
    """按共享条件取行，断言 total 与返回行数/全量/重复查询一致。"""
    base_r = admin.get('/api/tables/%d/rows' % tid, params={'page': 1, 'size': 0})
    if base_r.status_code != 200:
        check('表 %d 行接口可用' % tid, False, '%s %s' % (base_r.status_code, base_r.text[:120]))
        return
    base_total = int(j(base_r).get('total') or 0)

    params = {'page': 1, 'size': 0}
    if sf['filters']:
        params['filters'] = json.dumps(sf['filters'], ensure_ascii=True)
    if sf['kw']:
        params['q'] = sf['kw']
    if sf['sort']:
        params['sort'] = sf['sort']
        params['dir'] = 'desc' if int(sf['dir']) < 0 else 'asc'

    r1 = admin.get('/api/tables/%d/rows' % tid, params=params)
    r2 = admin.get('/api/tables/%d/rows' % tid, params=params)
    ok = r1.status_code == 200 and r2.status_code == 200
    check('表 %d 共享筛选行接口可用' % tid, ok,
          '%s/%s %s' % (r1.status_code, r2.status_code, r1.text[:120]))
    if not ok:
        return
    d1, d2 = j(r1), j(r2)
    t1, t2 = int(d1.get('total') or 0), int(d2.get('total') or 0)
    n1 = len(d1.get('rows') or [])
    check('表 %d total 与返回行数一致' % tid, t1 == n1, 'total=%d rows=%d' % (t1, n1))
    check('表 %d 重复查询结果一致' % tid, t1 == t2, '%d vs %d' % (t1, t2))
    check('表 %d 筛选不超过全量' % tid, t1 <= base_total, '%d > %d' % (t1, base_total))
    if not sf['filters'] and not sf['kw']:
        check('表 %d 空条件等于全量' % tid, t1 == base_total, '%d vs %d' % (t1, base_total))


def check_readonly(sessions):
    global admin
    tables, snap0 = read_meta(admin)
    print('表数：%d' % len(tables))
    for t in tables:
        tid = int(t['id'])
        has = 'shared_filter' in t
        check('表 %d shared_filter 字段存在' % tid, has)
        if not has:
            continue
        sf = t.get('shared_filter')
        if sf is None:
            continue
        issue = sf_issue(sf)
        check('表 %d shared_filter 结构合法' % tid, issue is None, issue or '')
        if not issue and (sf['filters'] or sf['kw'] or sf['sort']):
            probe_rows(tid, sf)

    # 会话稳定性：每次新签一个 token（iat 不同 → 独立会话），各取一次 /api/meta
    if sessions > 0:
        print('\n稳定性：%d 个独立会话' % sessions)
        for i in range(sessions):
            if i:
                time.sleep(1.05)
            tok = issue_token(ADM_UID, ADM_USER, 'admin', ADM_TV)
            try:
                _, snap = read_meta(Api(tok))
            except SystemExit as e:
                check('会话 %d GET /api/meta' % (i + 1), False, str(e))
                continue
            diffs = [tid for tid, v in snap0.items() if snap.get(tid) != v]
            extra = [tid for tid in snap if tid not in snap0]
            check('会话 %d shared_filter 快照一致' % (i + 1), not diffs and not extra,
                  '变化表：%s 新增：%s' % (diffs[:5], extra[:5]))


# ---------------- 权限 XFAIL（opt-in，会写临时数据） ----------------

PRJ = TAG + '共享筛选'
TBL = TAG + '共享筛选·表'
USER = TAG + 'viewer'
_CREATED = False


def cleanup():
    """物理清掉 __pretest__ 前缀的临时数据；接口连不上也照常直连库清理。"""
    try:
        d = j(admin.get('/api/meta'))
        for t in d.get('tables') or []:
            if str(t.get('name', '')).startswith(TAG):
                admin.delete('/api/tables/%s' % t['id'])
        for p in d.get('projects') or []:
            if str(p.get('name', '')).startswith(TAG):
                admin.delete('/api/projects/' + requests.utils.quote(p['name']))
        for u in (j(admin.get('/__auth/users')).get('users') or []):
            if str(u.get('username', '')).startswith(TAG):
                admin.delete('/__auth/users/%s' % u['id'])
    except Exception:
        pass
    try:
        q, ex = db()
        tids = [int(r['id']) for r in q('SELECT id FROM kb_table WHERE name LIKE %s', (TAG + '%',))]
        if tids:
            ph = ','.join(['%s'] * len(tids))
            args = tuple(tids)
            for sql in (
                'DELETE FROM kb_row WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_column WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_view WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_comment WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_apikey WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_image WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_audit WHERE table_id IN (%s)' % ph,
                'DELETE FROM kb_relation WHERE from_tid IN (%s) OR to_tid IN (%s)' % (ph, ph),
            ):
                ex(sql, args + args if sql.count('%s') == 2 * len(tids) else args)
            keys = []
            for tid in tids:
                keys += ['tblfilter:%d' % tid, 'view_default:%d' % tid, 'replica:%d' % tid]
            ex('DELETE FROM kb_setting WHERE k IN (%s)' % ','.join(['%s'] * len(keys)), tuple(keys))
            ex('DELETE FROM kb_table WHERE id IN (%s)' % ph, args)
        ex('DELETE FROM kb_perm WHERE scope_key LIKE %s', (TAG + '%',))
        ex('DELETE FROM kb_perm WHERE user_id IN (SELECT id FROM kb_user WHERE username LIKE %s)',
           (TAG + '%',))
        ex('DELETE FROM kb_user WHERE username LIKE %s', (TAG + '%',))
        ex('DELETE FROM kb_project WHERE name LIKE %s', (TAG + '%',))
        ex('DELETE FROM kb_audit WHERE INSTR(CAST(detail AS CHAR), %s) > 0', (TAG,))
    except BaseException as e:
        print('   直连库清理未完成：%s' % e)


def _need(ok, what, r):
    check(what, ok, '' if ok else '%s %s' % (r.status_code, r.text[:160]))
    if not ok:
        raise SystemExit(2)


def check_perm():
    global _CREATED
    cleanup()  # 先清残留，避免 409
    print('\n权限用例（临时数据，退出前清理）')
    r = admin.post('/api/projects', {'name': PRJ})
    _need(r.status_code == 200 and j(r).get('ok'), '建临时项目', r)
    _CREATED = True
    r = admin.post('/api/tables', {'name': TBL, 'project': PRJ, 'group_name': PRJ})
    _need(r.status_code == 200 and j(r).get('id'), '建临时表', r)
    tid = int(j(r)['id'])
    r = admin.post('/__auth/users', {'username': USER, 'password': 'test123456', 'role': 'staff'})
    _need(r.status_code == 200, '建临时 viewer 账号', r)
    users = j(admin.get('/__auth/users')).get('users') or []
    uid = next((int(u['id']) for u in users if u.get('username') == USER), None)
    _need(uid is not None, '取临时账号 id', r)
    r = admin.post('/__auth/grants', {'uid': uid, 'scope_type': 'project',
                                      'scope_key': PRJ, 'role': 'viewer'})
    _need(r.status_code == 200, '给临时账号授 viewer', r)

    viewer = Api(issue_token(uid, USER, 'staff'))
    r = viewer.post('/api/tables/%d/shared-filter' % tid, {'filters': {'名称': ['x']}})
    if r.status_code == 403:
        check('viewer POST shared-filter 被拒', True)
    elif r.status_code == 200:
        xfail('viewer POST shared-filter 被拒', '现状 200：只读账号能改所有人的筛选（views.py 缺 write=True）')
    else:
        check('viewer POST shared-filter 被拒', False, '意外状态 %s' % r.status_code)

    r = viewer.delete('/api/tables/%d/shared-filter' % tid)
    if r.status_code == 403:
        check('viewer DELETE shared-filter 被拒', True)
    elif r.status_code == 200:
        xfail('viewer DELETE shared-filter 被拒', '现状 200：只读账号能清所有人的筛选（views.py 缺 write=True）')
    else:
        check('viewer DELETE shared-filter 被拒', False, '意外状态 %s' % r.status_code)

    # P1-1 回归：NaN/Infinity 必须在写端被拒；否则落库后 /api/meta 序列化会 500。
    r = admin.post('/api/tables/%d/shared-filter' % tid, {'filters': {'a': float('nan')}})
    if r.status_code == 400:
        check('NaN/Infinity 写端被拒', True)
    elif r.status_code in (200, 500):
        xfail('NaN/Infinity 写端被拒',
              '现状 %d：NaN 已落库，可能打挂 /api/meta（已尝试清理）' % r.status_code)
        admin.delete('/api/tables/%d/shared-filter' % tid)
    else:
        check('NaN/Infinity 写端被拒', False, '意外状态 %s' % r.status_code)

    # P1-2 回归：多条件高级筛选（payload 超过 kb_setting.v 的 255 字符）。
    # 期望：要么写读一致；要么写端明确回 400（“条件太多/内容过长”），不能静默截断成非法 JSON。
    long_val = 'x' * 60
    adv = {'logic': 'and', 'conds': [
        {'key': 'col%d' % i, 'op': 'eq', 'value': long_val} for i in range(4)]}
    payload = {'filters': adv, 'sort': '', 'dir': 1, 'kw': ''}
    nchar = len(json.dumps(payload, ensure_ascii=False))
    print('   高级筛选 payload 长度：%d 字符（v 上限 255）' % nchar)
    r = admin.post('/api/tables/%d/shared-filter' % tid, payload)
    if r.status_code == 200:
        sf = next((t.get('shared_filter') for t in j(admin.get('/api/meta')).get('tables', [])
                   if int(t['id']) == tid), None)
        check('3+ 条高级筛选不静默丢失', bool(sf) and sf.get('filters') == adv,
              '读回=%s' % (json.dumps(sf, ensure_ascii=False)[:120] if sf else None))
        admin.delete('/api/tables/%d/shared-filter' % tid)
    elif r.status_code == 400 and any(k in r.text for k in ('太多', '过长', '超长', '超出')):
        check('3+ 条高级筛选不静默丢失', True,
              '400 明确拒绝（未落库、未截断）：%s' % r.text[:80])
    else:
        check('3+ 条高级筛选不静默丢失', False, '意外状态 %s %s' % (r.status_code, r.text[:120]))


# ---------------- 入口 ----------------

def parse_args():
    ap = argparse.ArgumentParser(description='表级共享筛选验收（只读优先）')
    ap.add_argument('--base', default=os.environ.get('KB_TEST_BASE', PROD_BASE))
    ap.add_argument('--sessions', type=int, default=15, help='稳定性检查的独立会话数（0=跳过）')
    ap.add_argument('--perm', action='store_true', help='追加权限 XFAIL；会建 __pretest__ 临时数据')
    ap.add_argument('--cleanup', action='store_true', help='只清理上次残留，不跑检查')
    return ap.parse_args()


def main():
    global BASE, admin, ADM_UID, ADM_USER, ADM_TV
    args = parse_args()
    BASE = args.base.rstrip('/')
    if not args.cleanup and BASE == PROD_BASE and os.environ.get('KB_TEST_ALLOW_PROD') != '1':
        print('拒绝运行：默认地址 %s 是线上业务库。' % PROD_BASE)
        print('  · 确需对生产做只读体检：KB_TEST_ALLOW_PROD=1 python tools/accept_shared_filter.py')
        print('  · 日常验证请指向临时实例：KB_TEST_BASE=https://127.0.0.1:8617 python tools/accept_shared_filter.py')
        return 2

    q, _ = db()
    adm = q("SELECT id,username,token_ver FROM kb_user WHERE role='admin' AND status=1 "
            "ORDER BY id LIMIT 1", one=True)
    if not adm:
        print('没有启用中的 admin 账号，无法验收。')
        return 2
    ADM_UID = int(adm['id'])
    ADM_USER = adm['username']
    ADM_TV = int(adm.get('token_ver') or 0)
    admin = Api(issue_token(ADM_UID, ADM_USER, 'admin', ADM_TV))

    try:
        from backend.db import config as _dbcfg
        c = _dbcfg()
        print('目标：%s    数据库：%s:%s/%s' % (BASE, c['host'], c['port'], c['database']))
    except Exception:
        print('目标：%s' % BASE)

    if args.perm:
        atexit.register(cleanup)

    if args.cleanup:
        cleanup()
        print('清理完成。')
        return 0

    r = admin.get('/api/meta')
    if r.status_code == 401:
        print('admin token 被拒（401）：服务用的密钥可能不是 GATE_SECRET_PATH 指向的这份。')
        return 2
    check_readonly(args.sessions)
    if args.perm:
        check_perm()

    print('\nPASS %d  FAIL %d  XFAIL %d' % (PASS, FAIL, XFAIL))
    if FAILS:
        print('失败项：')
        for f in FAILS:
            print('  - ' + f)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
