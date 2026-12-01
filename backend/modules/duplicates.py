# -*- coding: utf-8 -*-
"""跨主表/副本的重复值检查（列 dup_warn 的保存后提示）。"""
from backend.deps import *          # noqa: F401,F403
from fastapi import APIRouter       # noqa: F401
import json

router = APIRouter()


def _norm_dup(v):
    if v is None:
        return ''
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if isinstance(v, bool):
        return 'true' if v else 'false'
    return str(v).strip()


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
    count = 0
    hit_tables = set()
    for row in rows:
        if rid is not None and int(row['id']) == int(rid):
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
