# -*- coding: utf-8 -*-
"""导出：CSV / xlsx（单表 / 整个项目多 Sheet）"""
import re
from backend.deps import *          # noqa: F401,F403
from fastapi import APIRouter       # noqa: F401

router = APIRouter()


def _sheet_title(name: str, used: set[str]) -> str:
    # 用完整表名（含「分组 · Sheet」），不要只取 · 后面的部分；否则
    # “达人数据看板-抖音 · 汇总”“达人建联表-抖音 · 汇总”会重名成“汇总”。
    title = (name or 'Sheet1').strip() or 'Sheet1'
    title = re.sub(r'[\[\]:*?/\\]', '_', title)
    title = title[:31] or 'Sheet1'
    base, n = title, 2
    while title.lower() in used:
        suffix = '_' + str(n)
        title = (base[:31 - len(suffix)] + suffix)
        n += 1
    used.add(title.lower())
    return title

@router.get("/api/tables/{tid}/export")
def export_table(tid: int, fmt: str = ''):
    """导出：默认 CSV；fmt=xlsx 导出 Excel（表头加粗冻结、按列宽设定、公式导出算好的值）。"""
    t = _need(tid)
    need_table(tid, t.get('project') or '')
    cols = columns(tid)
    project = t.get('project') or ''
    if fmt == 'xlsx':
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, Alignment, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            raise HTTPException(503, '服务器缺少 openpyxl，Excel 导出不可用（pip install -r requirements.txt）')
        wb = Workbook()
        ws = wb.active
        # 单表导出也用完整表名，避免「组·Sheet」被截成只有 Sheet 后
        # 与同组其他 Sheet 混淆。
        ws.title = _sheet_title(str(t.get('name') or ''), set())
        head_font = Font(bold=True)
        head_fill = PatternFill('solid', fgColor='F2F4F7')
        for j, c in enumerate(cols, 1):
            cell = ws.cell(row=1, column=j, value=c['label'])
            cell.font = head_font
            cell.fill = head_fill
            cell.alignment = Alignment(vertical='center')
            w = int(c.get('width') or 0)
            ws.column_dimensions[get_column_letter(j)].width = max(8, min(40, round(w / 7) if w else 14))
        ws.freeze_panes = 'A2'
        rw = 1
        for r in q("SELECT data FROM kb_row WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (tid,)):
            rw += 1
            d = compute_formulas(jload(r['data']), cols, project)
            for j, c in enumerate(cols, 1):
                v = d.get(c['key'])
                if isinstance(v, list):
                    v = ','.join(str(x) for x in v)
                elif isinstance(v, bool):
                    v = '是' if v else (None if c['type'] == 'checkbox' else v)
                elif c['type'] == 'number' and v is not None:
                    try:
                        v = float(v) if '.' in str(v) else int(v)
                    except Exception:
                        pass
                elif v is not None and not isinstance(v, (int, float, str)):
                    v = str(v)
                cell = ws.cell(row=rw, column=j, value=v)
                if isinstance(v, str) and v[:1] in _CSV_DANGER:
                    # 不让 Excel 把 =/+/-/@ 开头的内容当成公式执行；CSV 导出已做同样处理，两条路径口径要一致
                    cell.data_type = 's'
        out = io.BytesIO()
        wb.save(out)
        fname = quote(f"{t['name']}.xlsx")
        return StreamingResponse(iter([out.getvalue()]),
                                 media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                 headers={'Content-Disposition': f"attachment; filename*=UTF-8''{fname}"})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c['label'] for c in cols])
    for r in q("SELECT data FROM kb_row WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (tid,)):
        d = compute_formulas(jload(r['data']), cols, project)
        w.writerow([_csv_cell(d.get(c['key'])) for c in cols])
    fname = quote(f"{t['name']}.csv")
    return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv; charset=utf-8',
                             headers={'Content-Disposition': f"attachment; filename*=UTF-8''{fname}"})


@router.get("/api/projects/{project:path}/export")
def export_project(project: str, fmt: str = 'xlsx'):
    """导出整个项目：每个数据表一个 Sheet，表头/列宽/公式值口径与单表导出一致。"""
    need_project(project)
    tables = q(
        "SELECT id,name FROM kb_table WHERE project=%s AND deleted=0 ORDER BY sort,id",
        (project,),
    )
    if not tables:
        raise HTTPException(404, '项目里还没有数据表')
    if fmt != 'xlsx':
        raise HTTPException(400, '项目导出只支持 xlsx（多个 Sheet）')
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        raise HTTPException(503, '服务器缺少 openpyxl，Excel 导出不可用（pip install -r requirements.txt）')
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    head_font = Font(bold=True)
    head_fill = PatternFill('solid', fgColor='F2F4F7')
    for t in tables:
        tid = int(t['id'])
        cols = columns(tid)
        ws = wb.create_sheet(_sheet_title(str(t.get('name') or ''), used))
        for j, c in enumerate(cols, 1):
            cell = ws.cell(row=1, column=j, value=c['label'])
            cell.font = head_font
            cell.fill = head_fill
            cell.alignment = Alignment(vertical='center')
            w = int(c.get('width') or 0)
            ws.column_dimensions[get_column_letter(j)].width = max(8, min(40, round(w / 7) if w else 14))
        ws.freeze_panes = 'A2'
        rw = 1
        for r in q("SELECT data FROM kb_row WHERE table_id=%s AND deleted=0 ORDER BY sort,id", (tid,)):
            rw += 1
            d = compute_formulas(jload(r['data']), cols, project)
            for j, c in enumerate(cols, 1):
                v = d.get(c['key'])
                if isinstance(v, list):
                    v = ','.join(str(x) for x in v)
                elif isinstance(v, bool):
                    v = '是' if v else (None if c['type'] == 'checkbox' else v)
                elif c['type'] == 'number' and v is not None:
                    try:
                        v = float(v) if '.' in str(v) else int(v)
                    except Exception:
                        pass
                elif v is not None and not isinstance(v, (int, float, str)):
                    v = str(v)
                cell = ws.cell(row=rw, column=j, value=v)
                if isinstance(v, str) and v[:1] in _CSV_DANGER:
                    cell.data_type = 's'
    out = io.BytesIO()
    wb.save(out)
    fname = quote(f"{project}.xlsx")
    return StreamingResponse(
        iter([out.getvalue()]),
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f"attachment; filename*=UTF-8''{fname}"},
    )
