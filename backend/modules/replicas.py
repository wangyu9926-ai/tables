# -*- coding: utf-8 -*-
"""建立副本：把一张表复制成「跟主表双向同步」的副本。

实现思路（不加任何表结构，全部复用现有机制）：
  · 副本本身是一张普通表，列结构从主表复制一份；
  · 同步关系直接用「汇总同步」(kb_sync)：主表 = source_tid，副本 = target_tid，
    于是主表增删改 → 副本跟随（sync.py 的增量事件），副本改镜像行 → 回写主表（reverse_update）；
  · 副本的身份记在 kb_setting：k='replica:<副本tid>'，v=JSON{master_tid,sync_id,created_by,at}。

v1 边界：
  · 只支持同项目内建副本；不能对副本再建副本；不能对“汇总总表”建副本；
  · 只同步值，不同步结构（主表后来增删列，副本不跟随）；
  · 副本里新增的行是副本本地行，不回写主表。
"""
from backend.deps import *          # noqa: F401,F403
from fastapi import APIRouter       # noqa: F401

router = APIRouter()

_KEY = 'replica:'
# 能参与同步的列类型（公式列由副本本地自己算、图片列不能复制，均不进映射）
_SYNCABLE = ('text', 'number', 'date', 'select', 'multiselect', 'checkbox')


class ReplicaReq(BaseModel):
    name: str | None = None
    project: str | None = None
    grant_users: list | None = None      # 建完直接授权给这些人（uid 列表）
    grant_role: str | None = 'editor'    # editor / viewer


def _key(tid):
    return _KEY + str(int(tid))


def replica_info(tid):
    """副本身份（不是副本返回 None）。"""
    try:
        r = q("SELECT v FROM kb_setting WHERE k=%s", (_key(tid),), one=True)
    except Exception:
        return None
    if not r or not r.get('v'):
        return None
    try:
        d = json.loads(r['v'])
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def _all_replicas():
    """{副本tid: info}"""
    out = {}
    try:
        rows = q("SELECT k,v FROM kb_setting WHERE k LIKE 'replica:%%'")
    except Exception:
        return out
    for r in rows:
        try:
            tid = int(str(r['k']).split(':', 1)[1])
            d = json.loads(r['v'])
        except Exception:
            continue
        if isinstance(d, dict):
            out[tid] = d
    return out


def _set_replica(tid, info):
    ex("INSERT INTO kb_setting(k,v) VALUES(%s,%s) ON DUPLICATE KEY UPDATE v=VALUES(v)",
       (_key(tid), jdump(info)))


def _drop_replica(tid):
    ex("DELETE FROM kb_setting WHERE k=%s", (_key(tid),))


def cleanup_tables(tids):
    """删表时清副本关系（和 kb_sync.cleanup_tables 并列调用）。"""
    ids = {int(t) for t in (tids or [])}
    if not ids:
        return 0
    for tid in ids:
        if replica_info(tid):
            _drop_replica(tid)                       # 自己是被删的副本
    n = 0
    for rep_tid, info in _all_replicas().items():
        if int(info.get('master_tid') or 0) in ids:   # 主表被删：断开副本，副本降级成普通表
            _drop_replica(rep_tid)
            n += 1
            try:
                audit(rep_tid, None, 'replica_cleanup', {'master_tid': info.get('master_tid')})
            except Exception:
                pass
    return n


@router.post("/api/tables/{tid}/replica")
def create_replica(tid: int, req: ReplicaReq):
    """把这张表复制成副本（与主表双向同步）。"""
    _need_admin()
    src = _need(tid)
    if replica_info(tid):
        raise HTTPException(400, '这张表本身是副本，请在主表上建立副本')
    if kb_sync.is_master(tid):
        raise HTTPException(400, '这张表是汇总总表，两种同步不能叠加：先解除汇总再建副本')
    project = (req.project or src.get('project') or '').strip()
    if project != (src.get('project') or ''):
        raise HTTPException(400, '只支持在同一项目内建立副本')
    name = (req.name or '').strip() or ((src.get('name') or '未命名') + ' 副本')
    _check_len(name, 160, '副本名')
    if q("SELECT id FROM kb_table WHERE name=%s AND deleted=0", (name,), one=True):
        raise HTTPException(409, '表「%s」已存在，换个名字' % name)
    cols = q("SELECT `key`,label,type,options,option_colors,expr,width,sort,required,hidden "
             "FROM kb_column WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (tid,))
    if not cols:
        raise HTTPException(400, '主表还没有列，无法建立副本')
    mapping = {c['key']: c['key'] for c in cols if c['type'] in _SYNCABLE}
    if not mapping:
        raise HTTPException(400, '主表没有可同步的字段（公式列/图片列不能复制）')

    mx = q("SELECT COALESCE(MAX(sort),0) m FROM kb_table", one=True)['m']
    new_id = ex("INSERT INTO kb_table(name,note,project,group_name,icon,sort) VALUES(%s,%s,%s,%s,%s,%s)",
                (name, (src.get('note') or '')[:500], project, src.get('group_name') or '',
                 src.get('icon') or '📄', int(mx) + 1))
    for c in cols:
        ex("INSERT INTO kb_column(table_id,`key`,label,type,options,option_colors,expr,width,sort,"
           "required,hidden) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
           (new_id, c['key'], c['label'], c['type'], c['options'], c['option_colors'],
            c['expr'], c['width'], c['sort'], c['required'], c['hidden']))

    _tt, _st, clean = _sync_validate(new_id, tid, mapping)
    actor = (AUTH_USER.get() or {}).get('username') or ''
    sid = ex("INSERT INTO kb_sync(target_tid,source_tid,name,mapping,enabled,created_by) "
             "VALUES(%s,%s,%s,%s,1,%s)",
             (new_id, tid, ('副本·' + name)[:160], jdump(clean), actor))
    _set_replica(new_id, {'master_tid': tid, 'sync_id': sid, 'created_by': actor,
                          'at': time.strftime('%Y-%m-%d %H:%M')})
    kb_sync.invalidate_configs()
    job = kb_sync.start_full(sid)

    # 建副本时直接授权给指定的人（“一张表开多个副本、各给不同的人用”就是这个用）
    granted = 0
    role = 'viewer' if str(req.grant_role or '').lower() == 'viewer' else 'editor'
    for raw in (req.grant_users or [])[:50]:
        try:
            uid = int(raw)
        except Exception:
            continue
        u = q("SELECT id FROM kb_user WHERE id=%s AND status=1", (uid,), one=True)
        if not u:
            continue
        ex("INSERT INTO kb_perm(user_id,scope_type,scope_key,role) VALUES(%s,'table',%s,%s) "
           "ON DUPLICATE KEY UPDATE role=VALUES(role)", (uid, str(new_id), role))
        granted += 1
    if granted:
        clear_perm_cache()
    audit(tid, None, 'replica_create', {'replica_tid': new_id, 'name': name})
    audit(new_id, None, 'replica_create', {'master_tid': tid, 'master_name': src.get('name') or ''})
    clear_perm_cache()
    return {'ok': True, 'id': new_id, 'sync_id': sid, 'job': job, 'granted': granted}


@router.get("/api/tables/{tid}/replica")
def get_replica(tid: int):
    """副本状态：自己是副本时给主表信息；是主表时列出它的副本。"""
    t = _need(tid)
    need_table(tid, t.get('project') or '')
    info = replica_info(tid)
    if info:
        mid = int(info.get('master_tid') or 0)
        m = q("SELECT id,name FROM kb_table WHERE id=%s", (mid,), one=True) if mid else None
        sid = info.get('sync_id')
        rule = q("SELECT enabled,last_sync_at,last_error FROM kb_sync WHERE id=%s", (sid,), one=True) if sid else None
        return {'is_replica': True, 'master_tid': mid, 'master_name': (m or {}).get('name') or '',
                'sync_id': sid,
                'enabled': bool(rule and rule['enabled']),
                'last_sync_at': _ts(rule['last_sync_at']) if rule else '',
                'last_error': ((rule or {}).get('last_error') or ''),
                'source_count': q("SELECT COUNT(*) n FROM kb_row WHERE table_id=%s AND deleted=0",
                                  (mid,), one=True)['n'] if mid else 0,
                'copied_count': q("SELECT COUNT(*) n FROM kb_sync_link WHERE sync_id=%s",
                                  (sid,), one=True)['n'] if sid else 0}
    reps = []
    for rep_tid, d in _all_replicas().items():
        if int(d.get('master_tid') or 0) != int(tid):
            continue
        nm = q("SELECT name FROM kb_table WHERE id=%s AND deleted=0", (rep_tid,), one=True)
        if not nm:
            continue
        reps.append({'tid': rep_tid, 'name': nm['name'],
                     'copied_count': q("SELECT COUNT(*) n FROM kb_sync_link WHERE sync_id=%s",
                                       (d.get('sync_id'),), one=True)['n'] if d.get('sync_id') else 0})
    return {'is_replica': False, 'replicas': reps}


@router.delete("/api/tables/{tid}/replica")
def release_replica(tid: int):
    """解除副本：断开同步，两边数据都保留。"""
    _need_admin()
    t = _need(tid)
    info = replica_info(tid)
    if not info:
        raise HTTPException(400, '这张表不是副本（请在副本上解除）')
    sid = info.get('sync_id')
    if sid:
        kb_sync.delete_config(int(sid), purge=False)     # purge=False：只断规则，不删副本已复制的行
    _drop_replica(tid)
    audit(tid, None, 'replica_release', {'master_tid': info.get('master_tid'), 'sync_id': sid})
    return {'ok': True, 'released': True, 'name': t.get('name') or ''}
