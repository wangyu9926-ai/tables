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
    """把这张表复制成副本（与主表双向同步）。

    副本表也可以再建副本：新表不会形成「副本套副本」，而是作为同一主表的
    兄弟副本（同步源仍是主表），这样在任意一张副本上点「建立副本」都能建。
    """
    _need_admin()
    clicked = _need(tid)
    info = replica_info(tid)
    master_tid = int(info['master_tid']) if info and info.get('master_tid') else tid
    src = _need(master_tid)
    if kb_sync.is_master(master_tid):
        raise HTTPException(400, '主表是汇总总表，两种同步不能叠加：先解除汇总再建副本')
    project = (req.project or clicked.get('project') or src.get('project') or '').strip()
    if project != (src.get('project') or ''):
        raise HTTPException(400, '只支持在同一项目内建立副本')
    wanted = (req.name or '').strip() or ((clicked.get('name') or '未命名') + ' 副本')
    _check_len(wanted, 160, '副本名')
    # 同一项目内表名必须唯一：重名时自动加「副本」/「副本2」后缀，别让建立失败
    name = wanted
    n = 1
    while q("SELECT id FROM kb_table WHERE project=%s AND name=%s AND deleted=0",
            (project, name), one=True):
        n += 1
        if n > 50:
            raise HTTPException(409, '副本名已被占用，换一个名字')
        suffix = ' 副本' if n == 2 else ' 副本%d' % (n - 1)
        name = wanted[:max(0, 160 - len(suffix))] + suffix
    stale = q("SELECT id FROM kb_table WHERE project=%s AND name=%s AND deleted=1",
              (project, name), one=True)
    if stale:
        ex("DELETE FROM kb_column WHERE table_id=%s", (stale['id'],))
        ex("DELETE FROM kb_row WHERE table_id=%s", (stale['id'],))
        ex("DELETE FROM kb_table WHERE id=%s", (stale['id'],))
    cols = q("SELECT `key`,label,type,options,option_colors,expr,width,sort,required,hidden,dup_warn "
             "FROM kb_column WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (master_tid,))
    if not cols:
        raise HTTPException(400, '主表还没有列，无法建立副本')
    mapping = {c['key']: c['key'] for c in cols if c['type'] in _SYNCABLE}
    if not mapping:
        raise HTTPException(400, '主表没有可同步的字段（公式列/图片列不能复制）')

    mx = q("SELECT COALESCE(MAX(sort),0) m FROM kb_table", one=True)['m']
    group_name = clicked.get('group_name') or ''
    if not group_name:
        group_name = name.split('·', 1)[0].strip() if '·' in name else name
    try:
        new_id = ex("INSERT INTO kb_table(name,note,project,group_name,icon,sort) VALUES(%s,%s,%s,%s,%s,%s)",
                    (name, (clicked.get('note') or '')[:500], project, group_name,
                     clicked.get('icon') or '📄', int(mx) + 1))
    except pymysql.err.IntegrityError:
        raise HTTPException(409, '表「%s」已存在，换个名字' % name)
    for c in cols:
        ex("INSERT INTO kb_column(table_id,`key`,label,type,options,option_colors,expr,width,sort,"
           "required,hidden,dup_warn) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
           (new_id, c['key'], c['label'], c['type'], c['options'], c['option_colors'],
            c['expr'], c['width'], c['sort'], c['required'], c['hidden'], c.get('dup_warn') or 0))

    # 主表的团队视图（shared=1）一并复制给副本：筛选等视图别人也能直接用
    actor0 = (AUTH_USER.get() or {}).get('uid') or 0
    view_copied = 0
    for v in q("SELECT name,config FROM kb_view WHERE table_id=%s AND shared=1", (tid,)):
        try:
            ex("INSERT INTO kb_view(table_id,name,owner_id,owner_name,shared,config) "
               "VALUES(%s,%s,%s,%s,1,%s)",
               (new_id, v['name'], actor0, 'replica', v['config']))
            view_copied += 1
        except Exception as e:
            print(f'[replica] copy view failed: {e!r}', flush=True)

    _tt, _st, clean = _sync_validate(new_id, master_tid, mapping)
    actor = (AUTH_USER.get() or {}).get('username') or ''
    sid = ex("INSERT INTO kb_sync(target_tid,source_tid,name,mapping,enabled,created_by) "
             "VALUES(%s,%s,%s,%s,1,%s)",
             (new_id, master_tid, ('副本·' + name)[:160], jdump(clean), actor))
    _set_replica(new_id, {'master_tid': master_tid, 'sync_id': sid, 'created_by': actor,
                          'at': time.strftime('%Y-%m-%d %H:%M')})
    kb_sync.invalidate_configs()
    job = kb_sync.start_full(sid)

    # 先沿用主表已有的表级授权：谁能看主表，谁就能看副本（用户口径：之前谁能看，之后还能看就行）
    inherited = 0
    for g in q("SELECT user_id, role FROM kb_perm WHERE scope_type='table' AND scope_key IN (%s,%s)",
               (str(master_tid), str(tid))):
        ex("INSERT INTO kb_perm(user_id,scope_type,scope_key,role) VALUES(%s,'table',%s,%s) "
           "ON DUPLICATE KEY UPDATE role=VALUES(role)", (int(g['user_id']), str(new_id), g['role']))
        inherited += 1
    # 再叠加“额外授权给指定的人”（可选）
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
    if granted or inherited:
        clear_perm_cache()
    audit(tid, None, 'replica_create', {'replica_tid': new_id, 'name': name})
    audit(new_id, None, 'replica_create', {'master_tid': master_tid, 'master_name': src.get('name') or ''})
    clear_perm_cache()
    return {'ok': True, 'id': new_id, 'name': name, 'sync_id': sid, 'job': job,
            'granted': granted, 'inherited': inherited, 'views_copied': view_copied}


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


# ---------------- 结构同步（副本就是主表的分支：两边加/改/删列都跟着） ----------------

def _family(tid):
    """(主表 tid, 同一家族里其它表的 tid 列表)"""
    tid = int(tid)
    info = replica_info(tid)
    reps = _all_replicas()
    if info and info.get('master_tid'):
        m = int(info['master_tid'])
        others = [m] + [int(r) for r, d in reps.items()
                        if int(d.get('master_tid') or 0) == m and int(r) != tid]
        return m, sorted({x for x in others if x != tid})
    return tid, sorted({int(r) for r, d in reps.items() if int(d.get('master_tid') or 0) == tid})


def _col_def(tid, key):
    return q("SELECT `key`,label,type,options,option_colors,expr,width,sort,required,hidden,dup_warn "
             "FROM kb_column WHERE table_id=%s AND `key`=%s AND deleted=0", (tid, key), one=True)


def _upsert_col(tid, d):
    row = q("SELECT id FROM kb_column WHERE table_id=%s AND `key`=%s", (tid, d['key']), one=True)
    if row:
        ex("UPDATE kb_column SET deleted=0,label=%s,type=%s,options=%s,option_colors=%s,expr=%s,"
           "width=%s,sort=%s,required=%s,hidden=%s,dup_warn=%s WHERE id=%s",
           (d['label'], d['type'], d['options'], d['option_colors'], d['expr'], d['width'],
            d['sort'], d['required'], d['hidden'], d.get('dup_warn') or 0, row['id']))
        return 'updated'
    ex("INSERT INTO kb_column(table_id,`key`,label,type,options,option_colors,expr,width,sort,"
       "required,hidden,dup_warn) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
       (tid, d['key'], d['label'], d['type'], d['options'], d['option_colors'], d['expr'],
        d['width'], d['sort'], d['required'], d['hidden'], d.get('dup_warn') or 0))
    return 'created'


def _rename_refs(tid, old_label, new_label):
    """列改名后，把镜像表里公式中的 {旧列名} 换成 {新列名}，别让公式失效"""
    if not old_label or old_label == new_label:
        return 0
    n = 0
    for r in q("SELECT id,expr FROM kb_column WHERE table_id=%s AND type='formula' "
               "AND deleted=0 AND expr IS NOT NULL", (tid,)):
        e = r['expr'] or ''
        if ('{' + old_label + '}') in e:
            ex("UPDATE kb_column SET expr=%s WHERE id=%s",
               (e.replace('{' + old_label + '}', '{' + new_label + '}'), r['id']))
            n += 1
    return n


def _sync_mapping(tid):
    """让相关同步规则的 mapping 跟当前列结构对齐（新增可同步列自动加入，删列自动移除）。

    返回「有新列加入映射」的 sync_id：调用方据此触发一次后台全量对账
    （start_full 会复用已在跑/排队的任务，连续加列不会堆任务）。
    """
    info = replica_info(tid)
    if info and info.get('sync_id'):
        rules = [info]
    else:
        rules = [d for d in _all_replicas().values() if int(d.get('master_tid') or 0) == int(tid)]
    backfill = []
    for d in rules:
        rule = q("SELECT id,target_tid,source_tid,mapping FROM kb_sync WHERE id=%s",
                 (d.get('sync_id'),), one=True) if d.get('sync_id') else None
        if not rule:
            continue
        mp = rule['mapping']
        if isinstance(mp, str):
            try:
                mp = json.loads(mp)
            except Exception:
                mp = {}
        if not isinstance(mp, dict):
            mp = {}
        # 列结构直接查库：_table_columns 会优先读 _META 快照，而加列时 mirror_column 在
        # 请求内、缓存失效中间件还没跑，快照里看不到刚插入的列
        tcols = {c['key']: c for c in columns(int(rule['target_tid']), include_hidden=True)}
        scols = {c['key']: c for c in columns(int(rule['source_tid']), include_hidden=True)}
        clean = {tk: sk for tk, sk in mp.items()
                 if tk in tcols and (sk in scols or sk == kb_sync.SRC_TABLE_NAME)}
        for tk, tc in tcols.items():
            if tc['type'] in _SYNCABLE and tc['key'] in scols and tk not in clean:
                clean[tk] = tc['key']
        added = any(tk not in mp for tk in clean)
        if clean != mp:
            ex("UPDATE kb_sync SET mapping=%s WHERE id=%s", (jdump(clean), rule['id']))
            kb_sync.invalidate_configs()
        if added:
            backfill.append(int(rule['id']))
    return backfill


def mirror_column(tid, op, key, old_label=None):
    """列结构变动同步：op=upsert（新增或修改）/ delete。

    副本就是主表的分支：任何一边加列、改列（名称/类型/选项/公式/必填/宽度）、删列，
    其它同家族的表都跟着变；同步规则的 mapping 也一起对齐。
    """
    _master, others = _family(tid)
    if not others:
        return 0
    n = 0
    if op == 'delete':
        for o in others:
            row = q("SELECT id FROM kb_column WHERE table_id=%s AND `key`=%s AND deleted=0",
                    (o, key), one=True)
            if row:
                ex("UPDATE kb_column SET deleted=1 WHERE id=%s", (row['id'],))
                n += 1
    else:
        d = _col_def(tid, key)
        if not d:
            return 0
        for o in others:
            if old_label:
                _rename_refs(o, old_label, d['label'])
            _upsert_col(o, d)
            n += 1
    backfill = []
    try:
        backfill = _sync_mapping(tid) or []
    except Exception as e:
        print(f'[replica] sync mapping failed: {e!r}', flush=True)
    if op != 'delete':
        for sid in backfill:
            try:
                kb_sync.start_full(sid)       # 新列加入映射：后台对账补历史值；已有任务会复用
            except Exception as e:
                print(f'[replica] backfill start failed: {e!r}', flush=True)
    for o in others:
        try:
            invalidate_xt_table(o)
        except Exception:
            pass
    try:
        invalidate_xt_table(tid)
    except Exception:
        pass
    return n


def mirror_column_order(tid):
    """列顺序 / 隐藏状态同步"""
    _master, others = _family(tid)
    if not others:
        return 0
    src = {r['key']: (int(r['sort']), int(r['hidden']))
           for r in q("SELECT `key`,sort,hidden FROM kb_column WHERE table_id=%s AND deleted=0", (tid,))}
    n = 0
    for o in others:
        for r in q("SELECT id,`key` FROM kb_column WHERE table_id=%s AND deleted=0", (o,)):
            if r['key'] in src:
                s, h = src[r['key']]
                ex("UPDATE kb_column SET sort=%s,hidden=%s WHERE id=%s", (s, h, r['id']))
                n += 1
    return n
