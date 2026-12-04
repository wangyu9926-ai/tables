# -*- coding: utf-8 -*-
"""跨主表/副本的重复值检查（列 dup_warn 的保存后提示）。"""
from backend.deps import *          # noqa: F401,F403
from fastapi import APIRouter       # noqa: F401
from pydantic import BaseModel
import json

router = APIRouter()


class DedupeReq(BaseModel):
    keys: list[str] = []             # 用哪些列判断重复；空 = 所有非公式列（整行完全相同）
    filters: dict | None = None      # 只处理当前筛选命中的行（可选）


def _norm_dup(v):
    if v is None:
        return ''
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if isinstance(v, bool):
        return 'true' if v else 'false'
    return str(v).strip()


def _same_row_ids(rid):
    """返回同一条逻辑行的所有镜像 id（主表行 + 各副本行）。

    主表和副本里的同一行 id 不同，但 kb_sync_link 把它们连在一起。
    查重时必须把这些镜像一起排除，否则在副本里填一个全新的值，
    主表那一份会被当成“另一个人也填了同样的值”，刚填就爆红。
    """
    ids = {int(rid)}
    for _ in range(4):                    # 主表最多连到若干兄弟副本，闭包几轮就稳定
        ph = ','.join(['%s'] * len(ids))
        links = q("SELECT source_rid,target_rid FROM kb_sync_link "
                  "WHERE source_rid IN (" + ph + ") OR target_rid IN (" + ph + ")",
                  tuple(ids) + tuple(ids))
        grown = set(ids)
        for link in links:
            grown.add(int(link['source_rid']))
            grown.add(int(link['target_rid']))
        if grown == ids:
            break
        ids = grown
    return ids


def _dedupe_plan(tid, req):
    """按指定列（默认全部非公式列）找出完全相同的重复行。

    同组里保留 sort/id 最小的一条（最早的位置），其余返回待删 id。
    filters 非空时只处理当前筛选命中的行，不碰视图外的数据。
    """
    table = q("SELECT id,name,project FROM kb_table WHERE id=%s AND deleted=0", (tid,), one=True)
    if not table:
        raise HTTPException(404, '表不存在')
    cols = q("SELECT `key`,label,type FROM kb_column WHERE table_id=%s AND deleted=0", (tid,))
    bykey = {c['key']: c for c in cols}
    keys = [k for k in (req.keys or []) if isinstance(k, str) and k in bykey]
    if not keys:
        keys = [c['key'] for c in cols if c['type'] != 'formula']
    if not keys:
        raise HTTPException(400, '这张表没有可用于判重的列')

    rows = q("SELECT id,sort,data FROM kb_row WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (tid,))
    flt = req.filters if isinstance(req.filters, dict) and req.filters else None
    kb = None
    if flt:
        from backend import sync as kb_sync
        kb = kb_sync
    groups = {}
    for row in rows:
        data = row.get('data')
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                continue
        if not isinstance(data, dict):
            continue
        if flt and not kb._filter_matches(data, flt):
            continue
        sig = tuple(_norm_dup(data.get(k)) for k in keys)
        groups.setdefault(sig, []).append({
            'id': int(row['id']), 'sort': int(row.get('sort') or 0), 'data': data,
        })

    delete, sample = [], []
    for sig, items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x['sort'], x['id']))
        keep = items[0]
        delete.extend(x['id'] for x in items[1:])
        if len(sample) < 20:
            sample.append({
                'keep': keep['id'],
                'ids': [x['id'] for x in items[1:]],
                'values': {k: keep['data'].get(k) for k in keys},
            })
    return table, keys, groups, delete, sample


@router.post('/api/tables/{tid}/dedupe/preview')
def dedupe_preview(tid: int, req: DedupeReq):
    table = q("SELECT id,name,project FROM kb_table WHERE id=%s AND deleted=0", (tid,), one=True)
    if not table:
        raise HTTPException(404, '表不存在')
    need_table(tid, table.get('project') or '')
    _, keys, groups, delete, sample = _dedupe_plan(tid, req)
    dup_groups = sum(1 for items in groups.values() if len(items) > 1)
    return {'ok': True, 'keys': keys, 'groups': dup_groups,
            'duplicates': len(delete), 'delete_ids': delete[:500], 'sample': sample}


@router.post('/api/tables/{tid}/dedupe')
def dedupe_apply(tid: int, req: DedupeReq):
    table = q("SELECT id,name,project FROM kb_table WHERE id=%s AND deleted=0", (tid,), one=True)
    if not table:
        raise HTTPException(404, '表不存在')
    need_table(tid, table.get('project') or '', write=True)
    _, keys, groups, delete, _ = _dedupe_plan(tid, req)
    from backend.modules import rows as rows_api
    deleted, errors = [], []
    for rid in delete:
        try:
            rows_api.delete_row(tid, rid)
            deleted.append(rid)
        except HTTPException as e:
            errors.append({'id': rid, 'detail': str(e.detail)[:300]})
        except Exception as e:
            errors.append({'id': rid, 'detail': str(e)[:300]})
    audit(tid, None, 'dedupe', {'keys': keys, 'deleted': len(deleted), 'errors': len(errors)})
    return {'ok': True, 'keys': keys, 'deleted': deleted, 'errors': errors}


@router.get('/api/tables/{tid}/duplicates')
def check_duplicate(tid: int, key: str, value: str = '', rid: int | None = None):
    """返回同一「主表 + 兄弟副本」家族里同列同值的其他行数量。

    不返回行内容，只返回数量和涉及的表，避免把别的副本的敏感数据带到前端；
    当前正在编辑的行用 rid 排除。"""
    table = q("SELECT id,name,project FROM kb_table WHERE id=%s AND deleted=0", (tid,), one=True)
    if not table:
        raise HTTPException(404, '表不存在')
    need_table(tid, table.get('project') or '')
    col = q("SELECT `key`,label,type FROM kb_column WHERE table_id=%s AND `key`=%s AND deleted=0",
            (tid, key), one=True)
    if not col:
        raise HTTPException(404, '列不存在')
    parsed_value = value
    if isinstance(value, str) and value[:1] in '[{':
        try:
            parsed_value = json.loads(value)
        except Exception:
            parsed_value = value
    target = _norm_dup(parsed_value)
    if not target:
        return {'count': 0, 'tables': []}

    # 同一主表家族：主表 + 所有兄弟副本（副本的副本也归到同一主表）。
    from backend.modules import replicas as _replicas
    try:
        master, others = _replicas._family(tid)
    except Exception:
        master, others = tid, []
    tids = []
    for candidate in [int(master), tid] + [int(x) for x in others]:
        if candidate not in tids:
            tids.append(candidate)
    allowed = []
    for candidate in tids:
        if candidate == tid:
            allowed.append(candidate)
            continue
        meta = q("SELECT id,name,project FROM kb_table WHERE id=%s AND deleted=0", (candidate,), one=True)
        if not meta:
            continue
        try:
            need_table(candidate, meta.get('project') or '')
        except HTTPException:
            continue          # 没权限看的副本不参与提示，避免越权探测
        allowed.append(candidate)
    if not allowed:
        return {'count': 0, 'tables': []}

    placeholders = ','.join(['%s'] * len(allowed))
    rows = q("SELECT id,table_id,data FROM kb_row WHERE table_id IN (" + placeholders + ") AND deleted=0",
             tuple(allowed))
    same_ids = _same_row_ids(rid) if rid is not None else set()
    count = 0
    hit_tables = set()
    for row in rows:
        if int(row['id']) in same_ids:
            continue
        data = row.get('data')
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                continue
        if not isinstance(data, dict):
            continue
        if _norm_dup(data.get(key)) == target:
            count += 1
            hit_tables.add(int(row['table_id']))
    names = {
        int(r['id']): r['name']
        for r in q("SELECT id,name FROM kb_table WHERE id IN (" + ','.join(['%s'] * len(hit_tables)) + ")",
                   tuple(hit_tables))
    } if hit_tables else {}
    return {'count': count, 'tables': [{'id': t, 'name': names.get(t, '')} for t in sorted(hit_tables)]}
