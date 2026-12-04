/* rows-live.js — index.html 内联脚本拆出的第 6/12 段（原第 3252-3922 行）。
   加载顺序见 index.html 底部；全部是全局函数，跨文件可直接调用。 */
/* ============ 行 ============ */
/* 列级显示格式：日期 / 数字精度 / 千分位 / 百分比。
   存在 kb_column.options.display_format 里，不改变原始存储值。 */
function displayFormat(c,v){
  if(v===null||v===undefined||v==='') return v;
  var opts=c&&c.options;
  var df=(opts&&!Array.isArray(opts))?opts.display_format:null;
  if(!df) return v;
  if(df.kind==='date'){
    var m=/^(\d{4})-(\d{2})-(\d{2})/.exec(String(v));
    if(!m) return v;
    var p=df.pattern||'YYYY-MM-DD';
    return p.replace(/YYYY/g,m[1]).replace(/MM/g,m[2]).replace(/DD/g,m[3]);
  }
  if(df.kind==='number'){
    var n=Number(v);
    if(!isFinite(n)) return v;
    if(df.percent) n*=100;
    var prec=Math.max(0,Math.min(6,parseInt(df.precision,10)||0));
    var s=n.toFixed(prec);
    if(df.thousand){
      var parts=s.split('.');
      parts[0]=parts[0].replace(/\B(?=(\d{3})+(?!\d))/g,',');
      s=parts.join('.');
    }
    if(df.percent) s+='%';
    return s;
  }
  return v;
}
/* 防御性：历史数据/旧接口里偶尔会把 {url,name,...} 原样塞进文本列。
   表格里只显示人能读的 name/url/text，不再把 JSON 大括号甩给用户。 */
function readJsonCell(v){
  if(typeof v!=='string') return v;
  var s=v.trim();
  if(!s || (s[0]!=='{' && s[0]!=='[')) return v;
  try {
    var o=JSON.parse(s);
    function flat(x, depth){
      if(x===null||x===undefined) return '';
      if(typeof x==='string'){
        var t=x.trim();
        if(t && (t[0]==='{'||t[0]==='[')){
          try{ return flat(JSON.parse(t),depth+1); }catch(e){}
        }
        return x;
      }
      if(typeof x!=='object') return String(x);
      if(depth>4) return '';
      if(Array.isArray(x)) return x.map(function(y){return flat(y,depth+1);}).filter(Boolean).join('、');
      var keys=['name','label','text','url','value','title','nick','identifier'];
      for(var i=0;i<keys.length;i++){ if(x[keys[i]]!==undefined && x[keys[i]]!==null && String(x[keys[i]]).trim()!=='') return String(x[keys[i]]); }
      if(x.data!==undefined) { var d=flat(x.data,depth+1); if(d) return d; }
      var vals=[];
      Object.keys(x).forEach(function(k){ var z=flat(x[k],depth+1); if(z) vals.push(z); });
      return vals.slice(0,3).join(' ');
    }
    var out=flat(o,0);
    return out || '—';
  } catch(e){ return v; }
}
function cellHtml(v,c){
  if(v===null||v===undefined||v===''||(Array.isArray(v)&&!v.length)) return '<span class="cell-empty">—</span>';
  if(c.type==='text') v=readJsonCell(v);
  if(c.type==='number'||c.type==='date'||c.type==='formula'||c.type==='text') v=displayFormat(c,v);
  var s=String(v);
  if(c.type==='checkbox') return '<span class="tag '+(v?'tag-green':'tag-gray')+'">'+(v?'✓ 是':'否')+'</span>';
  if(c.type==='select') return '<span class="tag '+tagFor(s,c)+'">'+esc(s)+'</span>';
  if(c.type==='multiselect') return (Array.isArray(v)?v:[v]).map(function(x){return '<span class="tag '+tagFor(x,c)+'">'+esc(x)+'</span>';}).join(' ');
  if(c.type==='image'){
    if(/^(https?:\/\/|\/api\/tables\/)/i.test(s)) return '<img class="cell-img" src="'+esc(s)+'" loading="lazy" alt="" title="双击修改图片">';
    return esc(s);
  }
  if(/^https?:\/\//i.test(s)) return '<a class="cell-link" href="'+esc(s)+'" target="_blank" title="'+esc(s)+'">'+esc(s)+'</a>';
  return esc(s);
}
/* 行数据本地缓存：切 Sheet / 切表先用上次结果秒开，再后台对齐。
   结构变更清空全部，行变更只清对应的那张表（见 invalidateRows）；最多保留 ROWS_CACHE_MAX 份。 */
var ROWS_CACHE = {}, rowsSeq = 0;

function rowsKey(tid, page, kw, sort, dir, filters, size) {
  return tid + '|' + (size === undefined ? state.size : size) + '|' + page + '|' + kw + '|' + sort + '|' + dir + '|' + JSON.stringify(filters || {});
}
function curRowsKey(tid) {
  return rowsKey(tid, state.page, state.kw, state.sort, state.dir, state.filters, state.size);
}
var ROWS_CACHE_MAX = 30;   // 同组各 Sheet 的第 1 页 + 一些翻页/筛选结果
function rowsCachePut(key, d) {
  delete ROWS_CACHE[key];              // 先删再放：最近用过的排在最后，淘汰时从最旧的开始
  ROWS_CACHE[key] = d;
  var ks = Object.keys(ROWS_CACHE);
  for (var i = 0; i < ks.length - ROWS_CACHE_MAX; i++) delete ROWS_CACHE[ks[i]];
}
/* 行缓存失效：结构变了（建表 / 删表 / 改列 / 改名）清全部；
   只是某一张表的行变了，就只清这一张的 —— 同组其它 Sheet 预取好的数据照样能用。 */
function invalidateRows(tid) {
  if (tid === undefined || tid === null) { ROWS_CACHE = {}; return; }
  var pre = tid + '|';
  Object.keys(ROWS_CACHE).forEach(function (k) { if (k.lastIndexOf(pre, 0) === 0) delete ROWS_CACHE[k]; });
}

var ROWDATA = {};
var GRID = null, GRID_RAF = 0;

/* 大页只渲染可视窗口：300 行 × 29 列不再一次性塞 8700 个单元格。
   行高固定 40/42px，用上下占位行撑住总高度，滚动时换窗口。 */
function gridRowH() {
  return (window.matchMedia && window.matchMedia('(max-width:860px)').matches) ? 42 : 40;
}

/* ============ 行选择（勾选后批量操作） ============ */
var ROW_SEL = Object.create(null), ROW_SEL_TID = null, ROW_SEL_COUNT = 0;
var ROW_SEL_DRAG = null, ROW_SEL_BEFORE = null, ROW_SEL_BEFORE_COUNT = 0, ROW_SEL_SUPPRESS_CLICK = false;
var ROW_SEL_MOVE = null, ROW_SEL_RAF = 0;
function rowSelIds() {
  return Object.keys(ROW_SEL).map(Number).filter(function (id) { return isFinite(id); });
}
function rowSelCount() { return ROW_SEL_COUNT; }
function rowSelHas(id) { return !!ROW_SEL[id]; }
function setRowSel(id, on) {
  if (on) {
    if (!ROW_SEL[id]) ROW_SEL_COUNT++;
    ROW_SEL[id] = 1;
  } else {
    if (ROW_SEL[id]) ROW_SEL_COUNT--;
    delete ROW_SEL[id];
  }
  syncRowSelUI(); syncBatchBar();
}
function clearRowSel() {
  ROW_SEL = Object.create(null);
  ROW_SEL_COUNT = 0;
  syncRowSelUI(); syncBatchBar();
}
function pruneRowSel(rows) {
  var live = Object.create(null);
  (rows || []).forEach(function (r) { live[r.id] = 1; });
  Object.keys(ROW_SEL).forEach(function (id) {
    if (!live[id]) { delete ROW_SEL[id]; ROW_SEL_COUNT--; }
  });
  if (ROW_SEL_COUNT < 0) ROW_SEL_COUNT = 0;
}
function syncRowSelUI() {
  var all = document.getElementById('row-select-all');
  var rows = (GRID && GRID.d && Array.isArray(GRID.d.rows)) ? GRID.d.rows : [];
  var picked = ROW_SEL_COUNT;
  if (all) {
    all.checked = rows.length > 0 && picked === rows.length;
    all.indeterminate = picked > 0 && picked < rows.length;
    all.disabled = rows.length === 0;
  }
  document.querySelectorAll('#tbody [data-row-check]').forEach(function (cb) {
    cb.checked = rowSelHas(+cb.getAttribute('data-row-check'));
  });
}
function syncBatchBar() {
  var bar = document.getElementById('batch-bar');
  if (!bar) return;
  var n = rowSelCount();
  bar.style.display = n ? 'flex' : 'none';
  var label = document.getElementById('batch-count');
  if (label) label.textContent = '已选 ' + n + ' 行';
}
function toggleAllRows(on) {
  if (!GRID || !GRID.d) return;
  (GRID.d.rows || []).forEach(function (r) {
    if (on) ROW_SEL[r.id] = 1; else delete ROW_SEL[r.id];
  });
  ROW_SEL_COUNT = on ? GRID.d.rows.length : 0;
  syncRowSelUI(); syncBatchBar();
}
function rowSelSnapshot() {
  var out = Object.create(null);
  Object.keys(ROW_SEL).forEach(function (id) { out[id] = 1; });
  return out;
}
function applyRowSelRange(anchor, target, on) {
  if (!GRID || !GRID.d) return;
  var a = Math.min(anchor, target), b = Math.max(anchor, target);
  for (var i = a; i <= b; i++) {
    var id = GRID.d.rows[i].id;
    if (on) {
      if (!ROW_SEL[id]) ROW_SEL_COUNT++;
      ROW_SEL[id] = 1;
    } else {
      if (ROW_SEL[id]) ROW_SEL_COUNT--;
      delete ROW_SEL[id];
    }
  }
}
function startRowSelDrag(rid, on) {
  var i = gridRowIndex(rid);
  if (i < 0) return;
  ROW_SEL_DRAG = { anchor: i, target: i, on: !!on };
  ROW_SEL_BEFORE = rowSelSnapshot();
  ROW_SEL_BEFORE_COUNT = ROW_SEL_COUNT;
  // 先处理按下的这一行；后面的 mousemove 再把范围扩展出去。
  ROW_SEL = rowSelSnapshot();
  applyRowSelRange(i, i, !!on);
  syncRowSelUI(); syncBatchBar();
  document.body.classList.add('row-sel-dragging');
}
function moveRowSelDrag(clientX, clientY) {
  if (!ROW_SEL_DRAG || !GRID || !GRID.d) return;
  var wrap = document.querySelector('.tbl-wrap');
  if (wrap) {
    // 拖到列表上下边缘时自动滚，一次挪一行；长表也能从当前页一路拉过去。
    var wr = wrap.getBoundingClientRect();
    var before = wrap.scrollTop;
    if (clientY < wr.top + 24) wrap.scrollTop = Math.max(0, before - gridRowH());
    else if (clientY > wr.bottom - 24) wrap.scrollTop = Math.min(wrap.scrollHeight, before + gridRowH());
    if (wrap.scrollTop !== before) {
      drawGridWindow(false);
      queueRowSelMove(clientX, clientY);
      return;
    }
  }
  var el = document.elementFromPoint(clientX, clientY);
  var tr = el && el.closest && el.closest('#tbody tr[data-rid]');
  if (!tr) return;
  var i = gridRowIndex(+tr.getAttribute('data-rid'));
  if (i < 0) return;
  ROW_SEL_DRAG.target = i;
  // 每移动一次都从按下前的快照重算，往回拖时原来多选的行会恢复，不会越拖越多。
  ROW_SEL = rowSelSnapshotFrom(ROW_SEL_BEFORE);
  ROW_SEL_COUNT = ROW_SEL_BEFORE_COUNT;
  applyRowSelRange(ROW_SEL_DRAG.anchor, i, ROW_SEL_DRAG.on);
  syncRowSelUI(); syncBatchBar();
}
function queueRowSelMove(x, y) {
  ROW_SEL_MOVE = { x: x, y: y };
  if (ROW_SEL_RAF) return;
  var run = function () {
    ROW_SEL_RAF = 0;
    var p = ROW_SEL_MOVE;
    if (p && ROW_SEL_DRAG) moveRowSelDrag(p.x, p.y);
  };
  ROW_SEL_RAF = window.requestAnimationFrame ? window.requestAnimationFrame(run) : setTimeout(run, 16);
}
function rowSelSnapshotFrom(src) {
  var out = Object.create(null);
  Object.keys(src || {}).forEach(function (id) { out[id] = 1; });
  return out;
}
function endRowSelDrag() {
  if (!ROW_SEL_DRAG) return;
  ROW_SEL_DRAG = null;
  ROW_SEL_BEFORE = null;
  ROW_SEL_MOVE = null;
  if (ROW_SEL_RAF && window.cancelAnimationFrame) window.cancelAnimationFrame(ROW_SEL_RAF);
  ROW_SEL_RAF = 0;
  document.body.classList.remove('row-sel-dragging');
  syncRowSelUI(); syncBatchBar();
}
function batchCellText(v) {
  if (v === null || v === undefined) return '';
  if (Array.isArray(v)) v = v.join('、');
  if (typeof v === 'boolean') return v ? '是' : '否';
  return String(v).replace(/\t/g, ' ').replace(/\r?\n/g, ' ');
}
function batchCopySelected() {
  if (!GRID || !GRID.d) return;
  var rows = (GRID.d.rows || []).filter(function (r) { return rowSelHas(r.id); });
  if (!rows.length) { toast('请先勾选行'); return; }
  var cols = curCols();
  var lines = [cols.map(function (c) { return batchCellText(c.label); }).join('\t')];
  rows.forEach(function (r) {
    lines.push(cols.map(function (c) { return batchCellText(r.data[c.key]); }).join('\t'));
  });
  copyText(lines.join('\n'));
}
function batchDeleteSelected() {
  if (!canEditRows()) { toast('只读权限，不能删除'); return; }
  if (!GRID || !GRID.d) return;
  var rows = (GRID.d.rows || []).filter(function (r) { return rowSelHas(r.id); });
  if (!rows.length) { toast('请先勾选行'); return; }
  appConfirm('批量删除',
    '确定删除选中的 <b>' + rows.length + '</b> 行？'
    + '<div class="del-row-sub">删除后从当前表移除；如果这些行在副本里，主表对应行也会一起删除。</div>',
    '删除 ' + rows.length + ' 行', true).then(function (ok) {
    if (!ok) return;
    var ids = rows.map(function (r) { return r.id; });
    showBusy('正在删除 ' + ids.length + ' 行…');
    api('/api/tables/' + state.tid + '/rows/bulk-delete', 'POST', { ids: ids })
      .then(function (res) {
        var deleted = (res && res.deleted) || [];
        var errors = (res && res.errors) || [];
        clearRowSel();
        invalidateRows(state.tid);
        refreshMeta(state.tid).then(loadRows, loadRows);
        var msg = '已删除 ' + deleted.length + ' 行';
        if (errors.length) msg += '，' + errors.length + ' 行未删除';
        toast(msg);
      })
      .catch(function (e) { toast('批量删除失败：' + e.message); })
      .then(hideBusy, hideBusy);
  });
}
function initBatchBar() {
  var bar = document.getElementById('batch-bar');
  if (!bar || bar._bound) return;
  bar._bound = true;
  var copy = document.getElementById('batch-copy');
  var del = document.getElementById('batch-delete');
  var clear = document.getElementById('batch-clear');
  if (copy) copy.onclick = batchCopySelected;
  if (del) del.onclick = batchDeleteSelected;
  if (clear) clear.onclick = clearRowSel;
  var all = document.getElementById('row-select-all');
  if (all) all.onchange = function () { toggleAllRows(this.checked); };
  syncBatchBar();
}
function gridRowHtml(r, gi, cols, canEdit) {
  var idx = state.size > 0 ? (state.page - 1) * state.size + gi + 1 : gi + 1;
  var html = '<tr data-rid="' + r.id + '"><td class="sel-col"><input type="checkbox" class="row-check" data-row-check="' + r.id + '"'
    + (rowSelHas(r.id) ? ' checked' : '') + ' aria-label="选择第 ' + idx + ' 行" title="选择此行"></td>'
    + '<td class="idx-col" title="行 #' + r.id + ' · 双击打开/关闭行详情 · 拖动可调整顺序">' + idx + '</td>';
  cols.forEach(function (c) {
    var isF = c.type === 'formula';
    var cv = r.data[c.key];
    var ttl = (c.type === 'formula' && c.expr)
      ? ' title="公式：' + esc(c.expr) + '"'
      : ((c.type === 'text' && cv != null && String(cv).length > 16)
        ? ' title="' + esc(String(cv)) + '"' : '');
    var cn = (CMT_SUM[state.tid] || {})[cmtKey(r.id, c.key)] || 0;
    html += '<td data-f="' + esc(c.key) + '" class="' + (isF ? 'formula' : (c.type === 'number' || c.type === 'formula' ? 'num ' : '') + 'editable') + '"'
      + ' data-ver="' + r.ver + '"' + ttl + '>' + cellHtml(cv, c)
      + (cn ? '<span class="cmt-dot" data-cmt="' + r.id + '|' + esc(c.key) + '" title="' + cn + ' 条批注">' + cn + '</span>' : '')
      + '</td>';
  });
  html += '<td class="row-ops">'
    + (canEdit ? '<button class="row-del" data-del-row="' + r.id + '" title="删除此行" aria-label="删除此行"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2"/></svg></button>' : '')
    + '</td></tr>';
  return html;
}
function drawGridWindow(force) {
  if (!GRID) return;
  var wrap = document.querySelector('.tbl-wrap');
  GRID.rowH = gridRowH();
  var total = GRID.d.rows.length, rowH = GRID.rowH;
  var start = 0, end = total;
  if (total > 120 && wrap) {
    var visible = Math.max(1, Math.ceil(wrap.clientHeight / rowH));
    var buffer = state.size > 0 ? 10 : 24;   // 全部行模式加大可视缓冲：快速滚动不露白
    var first = Math.max(0, Math.floor(wrap.scrollTop / rowH));
    start = Math.max(0, first - buffer);
    end = Math.min(total, start + visible + buffer * 2);
  }
  if (!force && GRID.start === start && GRID.end === end) return;
  GRID.start = start; GRID.end = end;
  hideRowInsert();
  var html = '', colspan = GRID.cols.length + 3;
  if (start > 0) html += '<tr class="vsp"><td colspan="' + colspan + '" style="height:' + (start * rowH) + 'px"></td></tr>';
  for (var i = start; i < end; i++) html += gridRowHtml(GRID.d.rows[i], i, GRID.cols, GRID.canEdit);
  if (end < total) html += '<tr class="vsp"><td colspan="' + colspan + '" style="height:' + ((total - end) * rowH) + 'px"></td></tr>';
  $('tbody').innerHTML = html;
  paintSel();
}
function onGridScroll() {
  hideRowInsert();
  var wrapEl = document.querySelector('.tbl-wrap');
  if (wrapEl) wrapEl.classList.toggle('scrolled', wrapEl.scrollTop > 4);
  var ae = document.activeElement;
  if (ae && ae.closest && ae.closest('.mt-editor')) { try { ae.blur(); } catch (e) {} }
  if (GRID_RAF) return;
  GRID_RAF = setTimeout(function () { GRID_RAF = 0; drawGridWindow(false); }, 16);
}
function gridRowIndex(rid) {
  if (!GRID) return -1;
  for (var i = 0; i < GRID.d.rows.length; i++) if (GRID.d.rows[i].id === rid) return i;
  return -1;
}
function revealRow(rid) {
  if (!GRID) return false;
  var i = gridRowIndex(rid); if (i < 0) return false;
  var wrap = document.querySelector('.tbl-wrap'); if (!wrap) return false;
  var rowH = GRID.rowH, top = i * rowH;
  if (top < wrap.scrollTop || top + rowH > wrap.scrollTop + wrap.clientHeight) {
    wrap.scrollTop = Math.max(0, top - Math.floor(wrap.clientHeight / 2) + rowH / 2);
    drawGridWindow(true);
  }
  return true;
}
function initGridEvents() {
  /* 拖选：按住左键从一格拖到另一格；Shift+单击从锚点扩展 */
  var tb = $('tbody');
  if (tb) {
    tb.addEventListener('mousedown', function (e) {
      if (e.button !== 0) return;
      if (e.target.closest('button') || e.target.closest('a')) return;
      // 编辑框已经在格子里时，把鼠标交还给 input/textarea，否则 caret 定位和拖选文字
      // 都会被“整格拖选”拦掉，表现为无论点哪里光标都在末尾。
      if (e.target.closest('input, textarea, select, [contenteditable="true"], .mt-editor')) return;
      var td = e.target.closest('td[data-f]');
      if (!td || !GRID) return;
      SEL_DRAG = true;
      SEL_MOVED = false;
      selectCell(td, e.shiftKey);
      e.preventDefault();
    });
    document.addEventListener('mousemove', function (e) {
      if (!SEL_DRAG || !SEL) return;
      var el = document.elementFromPoint(e.clientX, e.clientY);
      var td = el && el.closest && el.closest('#tbody td[data-f]');
      if (!td) return;
      var rc = cellRC(td); if (!rc) return;
      if (SEL.rid1 !== rc.rid || SEL.key1 !== rc.key) {
        SEL.rid1 = rc.rid; SEL.key1 = rc.key; SEL_MOVED = true; paintSel();
      }
    });
    document.addEventListener('mouseup', function () { SEL_DRAG = false; });
    // 编辑中的格子：只要在它外面的任何地方单击/双击/触摸，就退出编辑（input 的
    // onblur 会提交）；日期选择器、选项浮层等属于编辑过程，点击它们不退出。
    document.addEventListener('mousedown', function (e) {
      var input = document.querySelector('#tbody .mt-editor-ipt');
      if (!input || !input.isConnected) return;
      var td = input.closest('td[data-f]');
      if (td && td.contains(e.target)) return;
      if (e.target.closest && e.target.closest('.cell-pop, .dp-pop, .dp-panel, .dp-calendar, #dp-pop, #dp-panel, #modal-root, .f-pop, .ctx-menu')) return;
      try { if (typeof closeDatePicker === 'function') closeDatePicker(); } catch (_) {}
      try { input.blur(); } catch (_) {}
    }, true);
  }
  var wrap = document.querySelector('.tbl-wrap');
  if (wrap) wrap.addEventListener('scroll', onGridScroll, { passive: true });
  window.addEventListener('resize', function () {
    if (!GRID) return;
    GRID.rowH = gridRowH();
    drawGridWindow(true);
  });
}
/* 键盘习惯（表格软件里通用的那一套）：单击选中一格之后
   Enter / F2 进入编辑；直接打字就用这个字开始改；
   ← → 左右移动；Esc 取消选中。Tab 在编辑框里是“提交并跳到右边一格”。 */
document.addEventListener('keydown', function (e) {
  if (e.defaultPrevented || e.isComposing || e.key === 'Process') return;
  var el = document.activeElement, tag = el && el.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'BUTTON' || tag === 'A'
      || (el && el.isContentEditable)) return;          // 焦点在控件上时交给控件自己
  if (!$('table-view') || !$('table-view').classList.contains('on')) return;
  if ($('mask') || openFilter || document.querySelector('.cell-pop')) return;   // 弹窗/浮层打开时让它们处理键盘
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'c' || e.key === 'C')) {
    if (copySelection()) e.preventDefault();
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  var sel = document.querySelector('#tbody td.cell-sel');
  if (!sel || !sel.isConnected) return;
  if (e.key === 'Enter' || e.key === 'F2') { e.preventDefault(); openEdit(sel); return; }
  if (e.key === 'Escape') { clearCellSel(); return; }
  if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); clearSelectionCells(); return; }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === 'ArrowUp' || e.key === 'ArrowDown') {
    e.preventDefault();
    var dr = e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : 0;
    var dc = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
    moveSel(dr, dc, e.shiftKey);
    return;
  }
  if (e.key.length === 1 && e.key !== ' ') {
    var cc = colByKey(sel.getAttribute('data-f'));
    if (cc && (cc.type === 'text' || cc.type === 'number')) { e.preventDefault(); openEdit(sel, e.key); }
  }
});
function renderRows(d) {
  if (!d || !Array.isArray(d.rows)) return;   // 错误响应/坏缓存不渲染，避免该表永久卡在加载中
  hideRowInsert();
  FACETS = d.facets || {};
  ROWDATA = {};
  d.rows.forEach(function (r) { ROWDATA[r.id] = r.data; });
  if (RP && !d.rows.some(function (r) { return r.id === RP.rid; })) closeRowPanel();
  var pages = state.size > 0 ? Math.max(1, Math.ceil(d.total / state.size)) : 1;
  var cols = curCols();
  var canEdit = canEditRows();
  if (ROW_SEL_TID !== state.tid) {
    ROW_SEL = Object.create(null);
    ROW_SEL_COUNT = 0;
    ROW_SEL_TID = state.tid;
  }
  pruneRowSel(d.rows);
  GRID = { d: d, cols: cols, canEdit: canEdit, rowH: gridRowH(), start: -1, end: -1 };
  ensureServerViews(state.tid);          // 团队视图：打开表时预取，视图菜单里直接可用
  drawGridWindow(true);
  syncRowSelUI();
  syncBatchBar();
  var emptyEl = $('empty');
  if (d.total) { emptyEl.style.display = 'none'; }
  else {
    emptyEl.style.display = 'block';
    if (viewDirty()) {
      // 有数据但被筛没了：明确告诉你是筛掉的，并给一键清掉，而不是只说“还没有数据”
      emptyEl.innerHTML = '<div>没有符合搜索/筛选条件的行</div>'
        + '<div class="empty-sub">共 ' + ((curTable() || {}).count || 0) + ' 行，都被当前的搜索/筛选条件挡住了</div>'
        + '<button class="btn" id="empty-reset" type="button">清除搜索 / 筛选 / 排序</button>';
      var er = $('empty-reset'); if (er) er.onclick = resetView;
    } else {
      emptyEl.innerHTML = canEdit
        ? '<div>还没有数据</div><div class="empty-sub">点右上角「＋ 行」添加第一行，或用「导入」把 Excel 贴进来</div>'
        : '<div>还没有数据</div>';
    }
  }
  var pgBtns = $('pg-btns');
  if (state.size > 0) {
    var btns = ''; var pp = pagerPages(state.page, pages);
    btns += '<button class="pg-btn" data-p="' + (state.page - 1) + '"' + (state.page <= 1 ? ' disabled' : '') + '>‹</button>';
    pp.forEach(function (x) { btns += x === '...' ? '<span>…</span>' : '<button class="pg-btn' + (x === state.page ? ' on' : '') + '" data-p="' + x + '">' + x + '</button>'; });
    btns += '<button class="pg-btn" data-p="' + (state.page + 1) + '"' + (state.page >= pages ? ' disabled' : '') + '>›</button>';
    pgBtns.innerHTML = btns;
    pgBtns.style.display = 'flex';
    pgBtns.querySelectorAll('.pg-btn').forEach(function (b) { b.onclick = function () { if (!b.disabled) { state.page = +b.getAttribute('data-p'); loadRows(); } }; });
  } else {
    pgBtns.innerHTML = '';            // 全部行模式没有翻页：连隐藏节点也不留
    pgBtns.style.display = 'none';
  }
  var pgT = $('pg-total');
  if (pgT) {
    var allN = (curTable() || {}).count;
    var narrowed = !!(state.kw || hasAnyFilter());     // 只有搜索/筛选会减少行数，排序不会
    if (narrowed && allN) pgT.textContent = '筛选后 ' + d.total + ' 行（全部 ' + Math.max(allN, d.total) + ' 行）';
    else pgT.textContent = '共 ' + d.total + ' 行';
  }
  updateViewChrome();
  updateFunnels(); bindCells();
  saveView();   // 搜索/筛选/翻页/排序变化都随刷刷新回到原位
  if (typeof rememberTableFilters === 'function') rememberTableFilters(state.tid);   // 每张表各记一份筛选，切表/刷新都回到这张表自己的条件
  // 注意：这里**不能**自动推送共享筛选——切表/加行/重置等操作也会渲染，会把空筛选推给所有人。
  // 共享筛选只在用户“应用筛选”时显式推送（filters-tools.js 里）。
}

async function loadRows() {
  var t = curTable(); if (!t) return;
  ensureCommentSummary(t.id);            // 批注角标：每张表拉一次汇总，之后走缓存
  var my = ++rowsSeq;
  var key = curRowsKey(t.id);
  var hit = ROWS_CACHE[key];
  if (hit) renderRows(hit);                 // 先用缓存画，交互零等待
  var p = new URLSearchParams({ page: state.page, size: state.size, q: state.kw, sort: state.sort,
    dir: state.dir > 0 ? 'asc' : 'desc', filters: JSON.stringify(state.filters) });
  var d = await api('/api/tables/' + t.id + '/rows?' + p);
  if (my !== rowsSeq) return;               // 期间切走了，丢弃返回
  var pages = state.size > 0 ? Math.max(1, Math.ceil(d.total / state.size)) : 1;
  if (state.page > pages) { state.page = pages; return loadRows(); }
  var same = hit && JSON.stringify(hit) === JSON.stringify(d);
  rowsCachePut(key, d);                   // 只更新这一份，不再把别的 Sheet 预取好的数据一起清掉
  if (!same) renderRows(d);                 // 行数据没变就不二次重绘，避免闪烁
}

/* ============ 切回页面时静默刷新当前页 ============
   别人刚改的数据不用手动刷新/重启就能看到：标签页从后台切回来、窗口重新获得焦点时，
   静默重取当前页（数据没变就不重绘，滚动位置不动，也不显示加载动画）。
   正在编辑格子、行编辑侧栏开着、弹窗里在填表、或者正在跑「删除/导入」这类忙碌操作时一律跳过，
   免得把你手上没提交的输入冲掉。 */
var SOFT_REF_AT = 0, SOFT_REF_TIMER = null;
function softRefreshRows() {
  if (!state.tid || !curTable()) return;
  if (editing || BUSY_TIMER) return;
  if (document.querySelector('#modal-root .box') || document.querySelector('#row-panel.on')) return;
  if (!document.getElementById('table-view').classList.contains('on')) return;   // 不在表格页（分析页等）
  var now = Date.now();
  if (now - SOFT_REF_AT < (state.size > 0 ? 4000 : 10000)) return;   // 全部行模式全量重取更贵，拉长到 10s
  SOFT_REF_AT = now;
  if (LIVE.tid === state.tid) liveRefresh(); else loadRows();   // 能只补变化的行就不整页重绘
}
function scheduleSoftRefresh() {
  if (SOFT_REF_TIMER) clearTimeout(SOFT_REF_TIMER);
  SOFT_REF_TIMER = setTimeout(function () { SOFT_REF_TIMER = null; softRefreshRows(); }, 400);
}
document.addEventListener('visibilitychange', function () { if (!document.hidden) scheduleSoftRefresh(); });
window.addEventListener('focus', scheduleSoftRefresh);

/* ============ 实时刷新：服务器推送（SSE）+ 轮询兜底 ============
   页面开着某张表时挂一条长连接；服务端有人写入就推「哪几行变了」。
   收到提示只做一件事：静默重取当前页（数据没变就不重绘，滚动位置不动）。
   并发与冲突：多条提示 300ms 内合并成一次；正在取数时先记下、取完再补一次；
   正在编辑格子 / 行编辑侧栏开着 / 弹窗里在填表 / 忙碌遮罩时先攒着，等手上的动作结束再刷新。
   推送只带"哪几行变了"、不带数据，所以永远不会把你没保存的输入冲掉；
   两个人同时改同一格由服务端的版本号（乐观锁）裁决，后保存的那个会收到 409 提示。 */
var LIVE = { es: null, tid: null, poll: null, timer: null, retry: null, lastSeq: 0, gen: 0,
             inflight: false, dirty: false, pending: false, failed: 0, updateIds: null };
function liveClose() {
  if (LIVE.es) { try { LIVE.es.close(); } catch (e) {} LIVE.es = null; }
  if (LIVE.poll) { clearInterval(LIVE.poll); LIVE.poll = null; }
  if (LIVE.timer) { clearTimeout(LIVE.timer); LIVE.timer = null; }
  if (LIVE.retry) { clearTimeout(LIVE.retry); LIVE.retry = null; }
  LIVE.tid = null; LIVE.lastSeq = 0; LIVE.dirty = false; LIVE.pending = false; LIVE.failed = 0;
  LIVE.updateIds = null;
  LIVE.gen = (LIVE.gen || 0) + 1; LIVE.inflight = false;   // 旧请求作废：回调按 gen/tid 丢弃
}
function liveBusy() {
  return !!(editing || BUSY_TIMER || document.querySelector('#modal-root .box')
            || document.querySelector('#row-panel.on'));
}
/* 最小化刷新：先按变更日志判断，能只补一行就只补那一行，其他行一个字节都不动。
   只有行集合变了（新增/删除/翻页/总数变化）才退回整页重绘。 */
function liveFetchPage() {
  var t = curTable(); if (!t) return Promise.reject(new Error('no table'));
  var p = new URLSearchParams({ page: state.page, size: state.size, q: state.kw, sort: state.sort,
    dir: state.dir > 0 ? 'asc' : 'desc', filters: JSON.stringify(state.filters) });
  return api('/api/tables/' + t.id + '/rows?' + p);
}
function livePatchRows(d) {
  var g = GRID;
  if (!g || !g.d || !d || !Array.isArray(d.rows)) return false;
  var byId = {}, i;
  g.d.rows.forEach(function (r) { byId[r.id] = r; });
  var sameSet = d.rows.length === g.d.rows.length &&
                d.rows.every(function (r) { return !!byId[r.id]; });
  if (!sameSet || d.total !== g.d.total) return false;      // 行集合/总数变了 → 整页重绘
  var changed = [];
  d.rows.forEach(function (r, idx) {
    var o = byId[r.id];
    if (!o || o.ver !== r.ver || JSON.stringify(o.data) !== JSON.stringify(r.data)) changed.push(idx);
  });
  g.d = d; FACETS = d.facets || FACETS;
  ROWDATA = {}; d.rows.forEach(function (r) { ROWDATA[r.id] = r.data; });
  try { rowsCachePut(curRowsKey(state.tid), d); } catch (e) {}
  changed.forEach(function (idx) {
    var r = d.rows[idx];
    var tr = document.querySelector('#tbody tr[data-rid="' + r.id + '"]');
    if (!tr || !tr.parentNode) return;
    // 这一行正在编辑：先不动它，等编辑结束（下次变更/切回页面）再补
    if (editing && tr.querySelector('input, textarea, [contenteditable="true"]')) return;
    var tmp = document.createElement('tbody');
    tmp.innerHTML = gridRowHtml(r, idx, g.cols, g.canEdit);
    var ntr = tmp.firstElementChild;
    if (ntr) tr.parentNode.replaceChild(ntr, tr);
  });
  return true;
}
/* 只重画指定的几行（配合 /rows/by-ids：变更日志说哪几行变了就只取、只画这几行） */
function livePatchSomeRows(rows) {
  var g = GRID;
  if (!g || !g.d) return false;
  var byIdx = {};
  g.d.rows.forEach(function (r, i) { byIdx[r.id] = i; });
  var cache = ROWS_CACHE[curRowsKey(state.tid)];
  (rows || []).forEach(function (r) {
    var i = byIdx[r.id];
    if (i === undefined) return;                       // 不在当前页：不用重画
    g.d.rows[i] = r; ROWDATA[r.id] = r.data;
    if (cache && cache.rows) {
      for (var ci = 0; ci < cache.rows.length; ci++) if (cache.rows[ci].id === r.id) cache.rows[ci] = r;
    }
    var tr = document.querySelector('#tbody tr[data-rid="' + r.id + '"]');
    if (!tr || !tr.parentNode) return;
    if (editing && tr.querySelector('input, textarea, [contenteditable="true"]')) return;
    var tmp = document.createElement('tbody');
    tmp.innerHTML = gridRowHtml(r, i, g.cols, g.canEdit);
    var ntr = tmp.firstElementChild;
    if (ntr) tr.parentNode.replaceChild(ntr, tr);
  });
  return true;
}
function liveStateKey() {
  return [state.tid, state.page, state.size, state.kw, state.sort, state.dir,
          JSON.stringify(state.filters || {})].join('|');
}
function liveRefresh() {
  if (!state.tid || LIVE.tid !== state.tid) return;
  if (!document.getElementById('table-view').classList.contains('on')) return;
  if (liveBusy()) { LIVE.pending = true; liveRetryLater(); return; }   // 手上有动作，先攒着
  LIVE.pending = false;
  if (LIVE.inflight) { LIVE.dirty = true; return; }
  var ids = LIVE.updateIds; LIVE.updateIds = null;
  var fast = !!(ids && ids.length);
  var gen = LIVE.gen, tid = state.tid, sk = liveStateKey();
  var req = fast ? api('/api/tables/' + state.tid + '/rows/by-ids?ids=' + ids.join(','))
                 : liveFetchPage();
  LIVE.inflight = true;
  req.then(function (d) {
    if (gen !== LIVE.gen || LIVE.tid !== tid) return;   // 已切表/重连：旧响应直接丢
    LIVE.inflight = false;
    if (sk !== liveStateKey()) { LIVE.dirty = true; liveSchedule(); return; }  // 翻页/筛选已变：重取
    if (LIVE.dirty) { LIVE.dirty = false; liveSchedule(); }
    var patched = false;
    try { patched = fast ? livePatchSomeRows(d && d.rows) : livePatchRows(d); } catch (e) { patched = false; }
    if (!patched) renderRows(d);            // 行集合变了才整页重绘
  }).catch(function () {
    if (gen === LIVE.gen && LIVE.tid === tid) LIVE.inflight = false;
  });
}
function liveRetryLater() {
  if (LIVE.retry) return;
  LIVE.retry = setTimeout(function () {
    LIVE.retry = null;
    if (!LIVE.pending || LIVE.tid !== state.tid) return;
    if (liveBusy()) { liveRetryLater(); return; }
    LIVE.pending = false; liveSchedule();
  }, 1000);
}
function liveSchedule() {
  if (LIVE.timer) return;                                   // 15ms 内的多次提示合并成一次
  LIVE.timer = setTimeout(function () {
    LIVE.timer = null;
    if (LIVE.inflight) { LIVE.dirty = true; return; }       // 正在取数：取完再补
    liveRefresh();
  }, 15);
}
function liveOnChange(msg) {
  try {
    var evs = (msg && msg.events) || [], me = (ME && ME.username) || '';
    var reset = false;
    if (msg && typeof msg.seq === 'number' && msg.seq !== LIVE.lastSeq) {
      // 服务重启过：进程里的序号从 0 重新开始，比手里的还小 → 整页重取一次（否则这个页面以后永远收不到新变更）
      reset = msg.seq < LIVE.lastSeq;
      LIVE.lastSeq = msg.seq;
    }
    if (evs.some(function (e) { return e.kind === 'reset'; })) reset = true;
    if (reset) { LIVE.updateIds = null; liveSchedule(); return; }
    if (!evs.length) return;              // 序号对齐了、但没有变化：什么都不用刷
    // 自己刚保存触发的提示不用再刷一次（数据就是自己刚写的）
    if (evs.length && me && evs.every(function (e) { return e.actor === me; })) return;
    // 批注变了：角标计数要重取（这个只能整表重画可见行，批注本来就少）
    if (evs.length && evs.every(function (e) { return e.kind === 'comment'; }) && state.tid) {
      delete CMT_SUM[state.tid];
      ensureCommentSummary(state.tid);
      return;
    }
    // 全是"改行"且都在当前页 → 只取这几行（最小化刷新）；有增删/拖动/结构变化 → 走整页
    var upd = evs.filter(function (e) { return e.kind === 'update'; });
    if (evs.length && upd.length === evs.length) {
      var ids = [];
      upd.forEach(function (e) { (e.rows || []).forEach(function (id) { if (ids.indexOf(id) === -1) ids.push(id); }); });
      var onPage = ids.length > 0 && ids.length <= 20 && ids.every(function (id) {
        return !!(GRID && GRID.d && GRID.d.rows.some(function (r) { return r.id === id; }));
      });
      LIVE.updateIds = onPage ? ids : null;
    } else {
      LIVE.updateIds = null;
    }
  } catch (e) {}
  liveSchedule();
}
function liveStartPolling() {
  if (LIVE.es) { try { LIVE.es.close(); } catch (e) {} LIVE.es = null; }
  if (LIVE.poll || !LIVE.tid) return;
  LIVE.poll = setInterval(function () {
    if (!state.tid || LIVE.tid !== state.tid || document.hidden || liveBusy()) return;
    api('/api/tables/' + state.tid + '/changes?since=' + LIVE.lastSeq).then(function (d) {
      if (d) liveOnChange(d);
    }).catch(function () {});
  }, 5000);
}
function liveConnect() {
  liveClose();
  if (!state.tid) return;
  LIVE.tid = state.tid;
  if (!window.EventSource) { liveStartPolling(); return; }
  try {
    var es = new EventSource('/api/tables/' + state.tid + '/events');
    LIVE.es = es;
    es.addEventListener('hello', function (e) {
      LIVE.failed = 0;
      var s = 0;
      try { s = (JSON.parse(e.data) || {}).seq || 0; } catch (err) {}
      if (s < LIVE.lastSeq) { LIVE.updateIds = null; liveSchedule(); }   // 服务重启过：序号倒退，整页重取
      LIVE.lastSeq = s;
    });
    es.addEventListener('change', function (e) {
      try { liveOnChange(JSON.parse(e.data)); } catch (err) {}
    });
    es.onerror = function () {
      // EventSource 自己会重连；彻底断了（CLOSED）或连续失败多次才退回轮询
      LIVE.failed++;
      if (es.readyState === 2 || LIVE.failed > 6) liveStartPolling();
    };
  } catch (e) { liveStartPolling(); }
}

/* 空闲时只预取当前分组里最近的 2~4 个 Sheet；17 张全预取会平白多传 1.6MB、拖慢首屏 */
function prefetchRows() {
  if (!state.tid || !document.getElementById('table-view').classList.contains('on')) return;
  if (!state.size) return;   // 全部行模式不预取别的表：一次预取会把 2~4 张全表都拉下来
  var grp = curGroup();
  var maxN = state.size >= 200 ? 2 : 4;
  var todo = ((grp && grp.sheets) || []).filter(function (t) { return t.id !== state.tid; }).slice(0, maxN);
  var idle = window.requestIdleCallback || function (fn) { return setTimeout(fn, 300); };
  (function next() {
    var t = todo.shift(); if (!t) return;
    var key = rowsKey(t.id, 1, '', '', 1, {}, state.size);
    if (ROWS_CACHE[key] || (state.tid === t.id && state.page === 1 && !state.kw && !state.sort)) { idle(next, {timeout: 2000}); return; }
    idle(function () {
      fetch('/api/tables/' + t.id + '/rows?page=1&size=' + state.size + '&q=&sort=&dir=asc&filters=%7B%7D')
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d && Array.isArray(d.rows)) rowsCachePut(key, d); })
        .catch(function () {})
        .then(function () { setTimeout(next, 200); });
    }, {timeout: 4000});
  })();
}
function pagerPages(cur,total){
  if(total<=7){var a=[];for(var i=1;i<=total;i++)a.push(i);return a;}
  var s=[1,total,cur-1,cur,cur+1].filter(function(x){return x>=1&&x<=total;}).sort(function(a,b){return a-b;});
  var o=[],last=0; s.forEach(function(x){ if(x-last>1)o.push('...'); if(o[o.length-1]!==x)o.push(x); last=x; }); return o;
}
function updateFunnels(){
  var ak=advFilterKeys();
  $('thead').querySelectorAll('.th-f[data-c]').forEach(function(f){
    var k=f.getAttribute('data-c'), c=colByKey(k);
    f.classList.toggle('on',filterActive(k)||ak.indexOf(k)!==-1);
    f.style.display='';
  });
}

/* 双击编辑（带 ver 乐观锁，公式列不可编辑） */
function bindCells() { /* 事件已用委托绑在 tbody 上，重绘时无需逐格绑定 */ }

/* ---------- 行号间悬浮 +：在指定位置插入一行 ---------- */
/* 在副本里新增行时，新行默认是空白，往往不满足当前筛选，会“插入后在汇总有、副本没有”。
   这里把当前筛选里能正向赋值的条件转成新行初始数据（选项/文本/数字/日期/是/否），
   让新行尽量落在当前视图里；无法正向表达的条件（不等于/为空/不包含）跳过。 */
function filterSeedData() {
  var out = {};
  function colOf(k) { return (curTable().columns || []).filter(function(c) { return c.key === k; })[0] || null; }
  function put(col, v) {
    if (!col || col.type === 'formula' || col.type === 'image' || v === undefined || v === null || v === '') return;
    if (col.type === 'checkbox') {
      out[col.key] = (v === true || v === 1 || String(v) === '是' || String(v) === 'true');
      return;
    }
    if (col.type === 'multiselect') {
      if (Array.isArray(v)) { if (v.length) out[col.key] = v.slice(); return; }
      var parts = String(v).split(/[\u0001,，]/).filter(Boolean);
      if (parts.length) out[col.key] = parts;
      return;
    }
    out[col.key] = v;
  }
  function applyCond(c) {
    if (!c || !c.key || c.conds) return;
    var col = colOf(c.key);
    if (!col) return;
    var op = c.op || 'eq', v = c.value;
    if (op === 'empty' || op === 'notempty' || op === 'neq' || op === 'notcontains') return;
    if (op === 'cb_yes') { put(col, true); return; }
    if (op === 'cb_no') { put(col, false); return; }
    if (op === 'daterange' || op === 'between') {
      put(col, v || c.value2);
      return;
    }
    if (op === 'contains' || op === 'eq' || op === 'gte' || op === 'lte' || op === 'gt' || op === 'lt') {
      put(col, v);
    }
  }
  function walk(item) {
    if (!item) return;
    if (item.conds) { item.conds.forEach(walk); return; }
    applyCond(item);
  }
  var f = state.filters || {};
  if (isAdvFilter(f)) {
    (f.conds || []).forEach(walk);
  } else {
    Object.keys(f).forEach(function(k) {
      var col = colOf(k); if (!col || col.type === 'formula' || col.type === 'image') return;
      var v = f[k];
      if (Array.isArray(v)) {
        if (col.type === 'multiselect') put(col, v);
        else put(col, v[0]);
      } else if (v && typeof v === 'object') {
        if (v.from || v.to) put(col, v.from || v.to);
        else applyCond({ key: k, op: v.op || 'eq', value: v.value, value2: v.value2 });
      } else if (v !== undefined && v !== null) {
        put(col, v);
      }
    });
  }
  return out;
}

var ROW_INS_EL = null;
function hideRowInsert() {
  if (ROW_INS_EL) ROW_INS_EL.classList.remove('on');
  ROW_INS_EL && (ROW_INS_EL._target = null);
}
function initRowInsert() {
  var btn = document.createElement('button');
  btn.type = 'button'; btn.className = 'row-ins'; btn.id = 'row-ins';
  btn.title = '在此处插入一行'; btn.setAttribute('aria-label', '在此处插入一行');
  btn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>';
  document.body.appendChild(btn);
  ROW_INS_EL = btn;
  btn.addEventListener('mousedown', function (e) { e.preventDefault(); });

  function canInsert() {
    // 筛选/排序/搜索下也允许插行：位置仍按被悬浮的锚点行算；
    // 新行可能不满足筛选而暂时看不到，插入后提示用户清筛选查看。
    return !!(state.tid && canEditRows()
      && window.matchMedia && window.matchMedia('(hover:hover)').matches);
  }

  document.addEventListener('mousemove', function (e) {
    if (e.target === btn || btn.contains(e.target)) return;   // 移到按钮上时不重新计算/隐藏
    if (!canInsert()) { hideRowInsert(); return; }
    var td = e.target.closest && e.target.closest('td.idx-col');
    if (!td) { hideRowInsert(); return; }
    var tr = td.closest('tr'); if (!tr) { hideRowInsert(); return; }
    var rect = tr.getBoundingClientRect();
    var dTop = Math.abs(e.clientY - rect.top), dBottom = Math.abs(e.clientY - rect.bottom);
    if (Math.min(dTop, dBottom) > 14) { hideRowInsert(); return; }   // 只在行号上下边界附近出现
    var rid = +tr.getAttribute('data-rid');
    var atTop = dTop <= dBottom;
    var y = atTop ? rect.top : rect.bottom;
    var ix = td.getBoundingClientRect();
    btn._target = { before_id: atTop ? rid : null, after_id: atTop ? null : rid };
    btn.style.left = Math.round(ix.left + 2) + 'px';
    btn.style.top = Math.round(y) + 'px';
    btn.classList.add('on');
  }, { passive: true });

  var wrap = document.querySelector('.tbl-wrap');
  if (wrap) wrap.addEventListener('scroll', hideRowInsert, { passive: true });
  window.addEventListener('resize', hideRowInsert);

  btn.onclick = async function (e) {
    e.preventDefault(); e.stopPropagation();
    var target = btn._target;
    if (!target || btn.disabled) return;
    btn.disabled = true;
    hideRowInsert();
    try {
      var seed = filterSeedData();
      var res = await api('/api/tables/' + state.tid + '/rows', 'POST',
        { data: seed, before_id: target.before_id, after_id: target.after_id, filters: state.filters || {} });
      if (state.size > 0 && res.pos) state.page = Math.max(1, Math.ceil(res.pos / state.size));
      await refreshMeta(state.tid);
      await loadRows();
      var narrowed = !!(state.kw || state.sort || (state.filters && Object.keys(state.filters).length && !Object.keys(seed).length));
      var tr = narrowed ? null : await waitRowEl(res.id, 1200);   // 被筛选挡住时不必等它出现
      if (tr) focusRowEl(res.id);
      var seeded = Object.keys(seed).length;
      toast(narrowed
        ? '已插入一行；当前搜索/筛选/排序可能看不到它，要看清先清掉'
        : (seeded ? '已插入一行，并按当前筛选填入 ' + seeded + ' 个字段' : '已插入一行'));
    } catch (err) {
      toast('插入失败：' + err.message);
    } finally { btn.disabled = false; }
  };
}

function initTbodyEvents() {
  var tb = $('tbody');
  tb.addEventListener('mousedown', function (e) {
    var cb = e.target.closest('[data-row-check]');
    if (!cb || e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    ROW_SEL_SUPPRESS_CLICK = true;
    startRowSelDrag(+cb.getAttribute('data-row-check'), !rowSelHas(+cb.getAttribute('data-row-check')));
  });
  document.addEventListener('mousemove', function (e) {
    if (ROW_SEL_DRAG) queueRowSelMove(e.clientX, e.clientY);
  });
  document.addEventListener('mouseup', function () {
    if (!ROW_SEL_DRAG) return;
    endRowSelDrag();
    // click 在 mouseup 之后同步触发；让它先读到 true，再清掉，避免把刚拖好的选择又反选一次。
    setTimeout(function () { ROW_SEL_SUPPRESS_CLICK = false; }, 0);
  });
  tb.addEventListener('click', function (e) {
    var cb = e.target.closest('[data-row-check]');
    if (cb) {
      e.preventDefault();
      e.stopPropagation();
      if (ROW_SEL_SUPPRESS_CLICK) { ROW_SEL_SUPPRESS_CLICK = false; return; }
      setRowSel(+cb.getAttribute('data-row-check'), !rowSelHas(+cb.getAttribute('data-row-check')));
      return;
    }
    // 拖选结束时浏览器还会补发一次 click；不拦住的话会被当成单击，
    // selectCell 把刚拖出来的区域重置成一格，表现就是“松开就掉”。
    if (SEL_MOVED) {
      SEL_MOVED = false;
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    var cmtDot = e.target.closest('.cmt-dot');
    if (cmtDot) {
      e.stopPropagation();
      var parts = cmtDot.getAttribute('data-cmt').split('|');
      openCellComments(+parts[0], parts[1], cmtDot);
      return;
    }
    var delRow = e.target.closest('[data-del-row]');
    if (delRow) { e.stopPropagation(); confirmDeleteRow(+delRow.getAttribute('data-del-row')); return; }
    if (isMobile()) {
      var midx = e.target.closest('td.idx-col');
      if (midx) {
        var mtr = midx.closest('tr');
        if (mtr) { toggleRowPanel(+mtr.getAttribute('data-rid')); return; }
      }
    }
    if (e.target.closest('a') || e.target.closest('.cell-expand')) return;
    var td = e.target.closest('td.editable, td.formula');
    if (td && !td.querySelector('input')) {
      var cc = colByKey(td.getAttribute('data-f'));
      if (cc && cc.type === 'checkbox') {          // 勾选列：单击直接切换
        td.setAttribute('data-ts', String(Date.now()));
        openEdit(td);
        return;
      }
      selectCell(td, e.shiftKey);
      // 单击只留圆角虚影，不弹输入框/光标；双击才进入编辑。
      // 单击后直接打字仍由上面的 keydown 处理（会打开编辑并显示光标）。
    }
  });
  tb.addEventListener('dblclick', function (e) {
    if (e.target.closest('a') || e.target.closest('.cell-expand')) return;
    var idx = e.target.closest('td.idx-col');
    if (idx) {
      var itr = idx.closest('tr');
      if (itr) toggleRowPanel(+itr.getAttribute('data-rid'));
      return;
    }
    var td = e.target.closest('td.editable');
    if (td) {
      if (Date.now() - (+td.getAttribute('data-ts') || 0) < 600) {  // 刚单击切换过勾选
        td.removeAttribute('data-ts');
        return;
      }
      selectCell(td); openEdit(td, null, e);   // 编辑时保留同一个虚影框，不额外画一层矩形边线
    }
  });
  initBatchBar();
}

