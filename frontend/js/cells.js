/* cells.js — index.html 内联脚本拆出的第 7/12 段（原第 3923-4527 行）。
   加载顺序见 index.html 底部；全部是全局函数，跨文件可直接调用。 */
/* ---------- 单击选中：右侧出现「展开编辑」按钮 ---------- */
/* 同一行里左右相邻的可编辑单元格（公式列不可编辑，跳过） */
function cellNeighbor(td, dir){
  var tr=td.closest('tr'); if(!tr) return null;
  var tds=[].slice.call(tr.querySelectorAll('td[data-f]')).filter(function(x){return !x.classList.contains('formula');});
  var i=tds.indexOf(td); if(i<0) return null;
  return tds[i+dir]||null;
}
function clearCellSel(){
  document.querySelectorAll('#tbody td.cell-sel').forEach(function(td){
    td.classList.remove('cell-sel');
    var b=td.querySelector('.cell-expand'); if(b) b.remove();
    var cb=td.querySelector('.cell-cmt'); if(cb) cb.remove();
  });
  document.querySelectorAll('#tbody td.in-sel, #tbody td.fill-target').forEach(function(td){
    td.classList.remove('in-sel'); td.classList.remove('fill-target');
  });
  SEL = null; SEL_DRAG = false; SEL_MOVED = false; FILL = null;
  hideFillHandle();
  hideCellStats();
}
function selectCell(td, extend){
  var rc = cellRC(td);
  if (!rc) return;
  if (extend && SEL) { SEL.rid1 = rc.rid; SEL.key1 = rc.key; }
  else { SEL = { rid0: rc.rid, key0: rc.key, rid1: rc.rid, key1: rc.key }; }
  document.querySelectorAll('#tbody td.cell-sel').forEach(function(x){
    x.classList.remove('cell-sel');
    var b=x.querySelector('.cell-expand'); if(b) b.remove();
    var cb=x.querySelector('.cell-cmt'); if(cb) cb.remove();
  });
  td.classList.add('cell-sel');
  var btn=document.createElement('button');
  btn.className='cell-expand';
  btn.title='放大编辑';
  btn.innerHTML='<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 4H4v5M15 20h5v-5M4 4l6 6M20 20l-6-6"/></svg>';
  btn.onclick=function(e){ e.stopPropagation(); openCellModal(td); };
  td.appendChild(btn);
  // 批注入口：没批注的格子也能从这里写
  var cmt=document.createElement('button');
  cmt.className='cell-cmt'; cmt.type='button'; cmt.title='批注';
  cmt.innerHTML='<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 0 1-8 8H7l-4 3v-6.5A8 8 0 0 1 11 4h2a8 8 0 0 1 8 8z"/></svg>';
  cmt.onclick=function(e){ e.stopPropagation(); openCellComments(+td.closest('tr').getAttribute('data-rid'), td.getAttribute('data-f'), td); };
  td.appendChild(cmt);
  paintSel();
}

/* ==================== 区域选择（拖选 / Shift / 方向键）、批量清空、复制、填充柄 ====================
   选区只记“行 id + 列 key”，跟渲染窗口无关：滚动、翻页、别人改数据都不会错位。 */
var SEL = null, SEL_DRAG = false, SEL_MOVED = false, FILL = null, FILL_DRAG = false;
function cellRC(td){
  if (!td || !GRID) return null;
  var tr = td.closest('tr[data-rid]'); if (!tr) return null;
  var rid = +tr.getAttribute('data-rid'), ri = gridRowIndex(rid);
  var key = td.getAttribute('data-f'), ci = -1;
  GRID.cols.forEach(function (c, i) { if (c.key === key) ci = i; });
  if (ri < 0 || ci < 0) return null;
  return { ri: ri, ci: ci, rid: rid, key: key };
}
function selRange(){
  if (!SEL || !GRID) return null;
  var rm = {}, cm = {};
  GRID.d.rows.forEach(function (r, i) { rm[r.id] = i; });
  GRID.cols.forEach(function (c, i) { cm[c.key] = i; });
  var r0 = rm[SEL.rid0], r1 = rm[SEL.rid1], c0 = cm[SEL.key0], c1 = cm[SEL.key1];
  if (r0 === undefined || r1 === undefined || c0 === undefined || c1 === undefined) return null;
  return { r0: Math.min(r0, r1), r1: Math.max(r0, r1), c0: Math.min(c0, c1), c1: Math.max(c0, c1),
           ar: r0, ac: c0 };
}
function paintSel(){
  var tb = $('tbody'); if (!tb) return;
  tb.querySelectorAll('td.in-sel').forEach(function (t) { t.classList.remove('in-sel'); });
  var s = selRange();
  if (!s) { hideFillHandle(); hideCellStats(); return; }
  var rm = {}, cm = {};
  GRID.d.rows.forEach(function (r, i) { rm[r.id] = i; });
  GRID.cols.forEach(function (c, i) { cm[c.key] = i; });
  Array.prototype.forEach.call(tb.querySelectorAll('tr[data-rid]'), function (tr) {
    var ri = rm[+tr.getAttribute('data-rid')];
    if (ri === undefined || ri < s.r0 || ri > s.r1) return;
    Array.prototype.forEach.call(tr.querySelectorAll('td[data-f]'), function (td) {
      var ci = cm[td.getAttribute('data-f')];
      if (ci !== undefined && ci >= s.c0 && ci <= s.c1) td.classList.add('in-sel');
    });
  });
  positionFillHandle(s);
  scheduleCellStats(s);
}
function hideCellStats(){
  var el = $('cell-stats');
  if (el) el.classList.remove('on');
}
function statNumber(v){
  if (typeof v === 'number') return isFinite(v) ? v : null;
  if (v === null || v === undefined || v === '') return null;
  var s = String(v).trim()
    .replace(/[,\s，￥¥$]/g, '');
  if (!s || s === '—') return null;
  var pct = /%$/.test(s);
  if (pct) s = s.slice(0, -1);
  var m = /^(-?\d+(?:\.\d+)?)(万|亿|w|k)?$/i.exec(s);
  if (!m) return null;
  var n = parseFloat(m[1]);
  if (!isFinite(n)) return null;
  if (pct) n = n / 100;
  var unit = (m[2] || '').toLowerCase();
  if (unit === '万' || unit === 'w') n *= 10000;
  else if (unit === '亿') n *= 100000000;
  else if (unit === 'k') n *= 1000;
  return n;
}
function formatStat(n){
  return Number(n).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
}
function scheduleCellStats(s){
  if (typeof requestAnimationFrame !== 'function') { updateCellStats(s); return; }
  if (window.__cellStatsRaf) cancelAnimationFrame(window.__cellStatsRaf);
  window.__cellStatsRaf = requestAnimationFrame(function () {
    window.__cellStatsRaf = 0;
    updateCellStats(s);
  });
}
function updateCellStats(s){
  var el = $('cell-stats');
  if (!el) {
    el = document.createElement('div');
    el.id = 'cell-stats';
    document.body.appendChild(el);
  }
  var sum = 0, count = 0;
  for (var ri = s.r0; ri <= s.r1; ri++) {
    var row = GRID.d.rows[ri]; if (!row) continue;
    for (var ci = s.c0; ci <= s.c1; ci++) {
      var c = GRID.cols[ci];
      if (!c || (c.type !== 'number' && c.type !== 'formula')) continue;
      var n = statNumber((row.data || {})[c.key]);
      if (n !== null) { sum += n; count += 1; }
    }
  }
  if (count < 2) { el.classList.remove('on'); return; }
  el.innerHTML = '';
  [
    ['计数', String(count)],
    ['求和', formatStat(sum)],
    ['平均值', formatStat(sum / count)]
  ].forEach(function (item) {
    var box = document.createElement('span'); box.className = 'cs-item';
    var label = document.createElement('span'); label.className = 'cs-label'; label.textContent = item[0];
    var value = document.createElement('span'); value.className = 'cs-value'; value.textContent = item[1];
    box.appendChild(label); box.appendChild(value); el.appendChild(box);
  });
  var endTd = null;
  var endKey = GRID.cols[s.c1] && GRID.cols[s.c1].key;
  var tb = $('tbody');
  Array.prototype.forEach.call(tb ? tb.querySelectorAll('td[data-f]') : [], function (td) {
    if (td.getAttribute('data-f') !== endKey) return;
    if (gridRowIndex(+td.closest('tr').getAttribute('data-rid')) === s.r1) endTd = td;
  });
  if (!endTd) { el.classList.remove('on'); return; }
  var r = endTd.getBoundingClientRect();
  el.classList.add('on');
  var w = el.offsetWidth, h = el.offsetHeight;
  var left = Math.min(window.innerWidth - w - 8, Math.max(8, r.right - w));
  var top = r.bottom + 8;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
  el.style.left = Math.round(left) + 'px';
  el.style.top = Math.round(top) + 'px';
}
function hideFillHandle(){ var h = $('fill-handle'); if (h) h.style.display = 'none'; }
function refreshFillHandle(){
  if (typeof SEL === 'undefined' || !SEL || !GRID) { hideFillHandle(); return; }
  var s = selRange();
  if (s) positionFillHandle(s); else hideFillHandle();
}
function positionFillHandle(s){
  var tb = $('tbody'); if (!tb) return;
  var endKey = GRID.cols[s.c1].key, endCell = null;
  Array.prototype.forEach.call(tb.querySelectorAll('td[data-f]'), function (td) {
    if (td.getAttribute('data-f') !== endKey) return;
    var ri = gridRowIndex(+td.closest('tr').getAttribute('data-rid'));
    if (ri === s.r1) endCell = td;
  });
  var h = $('fill-handle');
  if (!h) {
    h = document.createElement('div'); h.id = 'fill-handle';
    h.title = '向下拖动填充（重复选区的第一行）';
    h.addEventListener('mousedown', beginFillDrag);
    document.body.appendChild(h);
  }
  if (!endCell || !GRID.canEdit) { h.style.display = 'none'; return; }   // 只读账号不显示填充柄
  var r = endCell.getBoundingClientRect();
  h.style.display = 'block';
  h.style.left = Math.round(r.right - 5) + 'px';
  h.style.top = Math.round(r.bottom - 5) + 'px';
}
function moveSel(dr, dc, extend){
  var s = selRange(); if (!s) return;
  var ar = extend ? s.r1 : s.r0, ac = extend ? s.c1 : s.c0;
  var nr = Math.max(0, Math.min(GRID.d.rows.length - 1, ar + dr));
  var nc = Math.max(0, Math.min(GRID.cols.length - 1, ac + dc));
  var row = GRID.d.rows[nr]; if (!row) return;
  var key = GRID.cols[nc].key;
  if (extend) { SEL.rid1 = row.id; SEL.key1 = key; }
  else { SEL = { rid0: row.id, key0: key, rid1: row.id, key1: key }; }
  revealRow(row.id);
  paintSel();
  var tb = $('tbody'), hit = null;
  Array.prototype.forEach.call(tb ? tb.querySelectorAll('td[data-f]') : [], function (td) {
    if (td.getAttribute('data-f') === key && +td.closest('tr').getAttribute('data-rid') === row.id) hit = td;
  });
  if (hit) { document.querySelectorAll('#tbody td.cell-sel').forEach(function (x) { x.classList.remove('cell-sel'); }); hit.classList.add('cell-sel'); }
}
/* 批量写：一次请求改多行 / 补建缺少的行。某几行冲突或值不合法只影响那几行。 */
function bulkRows(items){
  /* 接口一次最多 500 行：多的自动分批发（粘贴几千行也不会被拦） */
  var out = { updated: 0, created: [], conflicts: [], errors: [], synced_back: 0, sync_errors: [] };
  var CH = 500;
  var chain = Promise.resolve(out);
  for (var i = 0; i < items.length; i += CH) {
    (function (off, part) {
      chain = chain.then(function (acc) {
        return api('/api/tables/' + state.tid + '/rows/bulk', 'POST', { rows: part }).then(function (r) {
          acc.updated += (r.updated || 0);
          acc.created = acc.created.concat(r.created || []);
          acc.synced_back = (acc.synced_back || 0) + (r.synced_back || 0);
          acc.sync_errors = (acc.sync_errors || []).concat(r.sync_errors || []);
          (r.conflicts || []).forEach(function (x) { acc.conflicts.push(x); });
          (r.errors || []).forEach(function (x) { x.index = (x.index || 0) + off; acc.errors.push(x); });
          return acc;
        });
      });
    })(i, items.slice(i, i + CH));
  }
  return chain;
}
async function fillRange(s, valueFn){
  if (!canEditRows()) { toast('只读权限，不能修改'); return 0; }
  var items = [], cells = [], n = 0;
  for (var ri = s.r0; ri <= s.r1; ri++) {
    var row = GRID.d.rows[ri]; if (!row) continue;
    var data = {};
    for (var ci = s.c0; ci <= s.c1; ci++) {
      var c = GRID.cols[ci];
      if (!c || c.type === 'formula' || c.type === 'image') continue;
      var v = valueFn(ri, ci);
      if (v === undefined) continue;
      var old = (row.data || {})[c.key];
      if (sameVal(old, v)) continue;
      data[c.key] = v;
      cells.push({ rid: row.id, key: c.key, old: old === undefined ? null : old, new: v });
      n++;
    }
    if (Object.keys(data).length) items.push({ id: row.id, ver: row.ver, data: data });
  }
  if (!items.length) { toast('没有需要改动的格子'); return 0; }
  showBusy('正在写入 ' + n + ' 格…');
  try {
    var r = await bulkRows(items);
    if (cells.length) undoPush({ tid: state.tid, label: '批量修改 ' + cells.length + ' 格', cells: cells });
    // 改到排序/筛选/搜索列才可能改变行位置；普通填充只补当前页的行，避免整页重绘造成的拖影/抖动。
    var affected = !!state.kw || cells.some(function (c) {
      return state.sort === c.key || filterUsesKey(c.key);
    });
    if (affected) {
      await loadRows();
    } else if (items.length > 500) {
      // 选区很大时不要再拼一个超长 URL：用本地已知的新值重画当前行即可。
      var localRows = [];
      items.forEach(function (it) {
        var row = null;
        for (var j = 0; j < GRID.d.rows.length; j++) if (GRID.d.rows[j].id === it.id) { row = GRID.d.rows[j]; break; }
        if (!row) return;
        row.data = Object.assign({}, row.data || {}, it.data);
        row.ver = (+row.ver || 1) + 1;
        localRows.push(row);
      });
      livePatchSomeRows(localRows);
    } else {
      var ids = items.map(function (it) { return it.id; }).join(',');
      try {
        var d = await api('/api/tables/' + state.tid + '/rows/by-ids?ids=' + ids);
        if (!(d && d.rows && livePatchSomeRows(d.rows))) await loadRows();
      } catch (_) { await loadRows(); }
    }
    // 填充/清空走的是批量接口，不会经过 _saveRowValue 的单格查重；这里补上。
    checkDupCells(state.tid, cells.map(function (c) {
      return { rid: c.rid, key: c.key, val: c.new };
    }));
    var bad = (r.conflicts || []).length + (r.errors || []).length;
    var backBad = (r.sync_errors || []).length;
    toast('已写入 ' + n + ' 格'
      + (bad ? '，' + bad + ' 行没成功（可能别人刚改过）' : '')
      + (backBad ? '，' + backBad + ' 行回写汇总失败' : ''));
    return n;
  } catch (e) { toast('写入失败：' + e.message); return -1; }
  finally { hideBusy(); }
}
function clearSelectionCells(){
  var s = selRange(); if (!s) return;
  fillRange(s, function () { return null; });
}
function fillSelectionWithValue(s, v){
  return fillRange(s, function () { return v; });
}
function copySelection(){
  var text = buildSelectionText();
  if (text === null) return false;
  var n = text.n;
  var done = function () { toast('已复制 ' + n + ' 格'); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text.value).then(done).catch(function(){ legacyCopyText(text.value); done(); });
  } else { legacyCopyText(text.value); done(); }
  return true;
}
function buildSelectionText(){
  var s = selRange(); if (!s) return null;
  var lines = [];
  for (var ri = s.r0; ri <= s.r1; ri++) {
    var row = GRID.d.rows[ri], cells = [];
    for (var ci = s.c0; ci <= s.c1; ci++) {
      var v = (row.data || {})[GRID.cols[ci].key];
      if (Array.isArray(v)) v = v.join(',');
      else if (v === null || v === undefined) v = '';
      cells.push(String(v).replace(/[\t\r\n]+/g, ' '));
    }
    lines.push(cells.join('\t'));
  }
  return { value: lines.join('\n'), n: (s.r1 - s.r0 + 1) * (s.c1 - s.c0 + 1) };
}
/* Ctrl+C 走浏览器原生 copy 事件：同步写入 clipboardData，避免 iframe 里
   navigator.clipboard 权限异步失败导致的“复制没反应/慢半拍”。 */
document.addEventListener('copy', function (e) {
  var el = document.activeElement;
  var tag = el && el.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return;
  if (!$('table-view') || !$('table-view').classList.contains('on')) return;
  if ($('mask') || openFilter) return;
  if (!SEL || !document.querySelector('#tbody td.cell-sel')) return;
  var text = buildSelectionText();
  if (!text) return;
  if (e.clipboardData && e.clipboardData.setData) {
    e.preventDefault();
    e.clipboardData.setData('text/plain', text.value);
    toast('已复制 ' + text.n + ' 格');
  }
});
function legacyCopyText(text){
  var ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px'; ta.style.top = '0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch (e) {}
  ta.remove();
}
function beginFillDrag(e){
  e.preventDefault(); e.stopPropagation();
  var s = selRange(); if (!s || !GRID) return;
  FILL = { s: s, to: s.r1 }; FILL_DRAG = true;
  document.body.classList.add('filling');
  document.addEventListener('mousemove', onFillMove);
  document.addEventListener('mouseup', endFillDrag, { once: true });
}
function onFillMove(e){
  if (!FILL_DRAG || !FILL || !GRID) return;
  var wrap = document.querySelector('.tbl-wrap'); if (!wrap) return;
  var r = wrap.getBoundingClientRect();
  var y = e.clientY - r.top + wrap.scrollTop;
  var ri = Math.max(0, Math.min(GRID.d.rows.length - 1, Math.floor(y / GRID.rowH)));
  FILL.to = Math.max(FILL.s.r1, ri);
  paintFillPreview();
}
function paintFillPreview(){
  var tb = $('tbody'); if (!tb || !FILL) return;
  tb.querySelectorAll('td.fill-target').forEach(function (t) { t.classList.remove('fill-target'); });
  var s = FILL.s, rm = {};
  GRID.d.rows.forEach(function (r, i) { rm[r.id] = i; });
  var cm = {}; GRID.cols.forEach(function (c, i) { cm[c.key] = i; });
  Array.prototype.forEach.call(tb.querySelectorAll('tr[data-rid]'), function (tr) {
    var ri = rm[+tr.getAttribute('data-rid')];
    if (ri === undefined || ri <= s.r1 || ri > FILL.to) return;
    Array.prototype.forEach.call(tr.querySelectorAll('td[data-f]'), function (td) {
      var ci = cm[td.getAttribute('data-f')];
      if (ci !== undefined && ci >= s.c0 && ci <= s.c1) td.classList.add('fill-target');
    });
  });
}
function endFillDrag(){
  document.removeEventListener('mousemove', onFillMove);
  FILL_DRAG = false; document.body.classList.remove('filling');
  var s = FILL && FILL.s, to = FILL && FILL.to;
  FILL = null;
  document.querySelectorAll('#tbody td.fill-target').forEach(function (t) { t.classList.remove('fill-target'); });
  if (!s || to <= s.r1) return;
  var h = s.r1 - s.r0 + 1;
  fillRange({ r0: s.r1 + 1, r1: Math.min(to, GRID.d.rows.length - 1), c0: s.c0, c1: s.c1 },
    function (ri, ci) {
      var src = GRID.d.rows[s.r0 + ((ri - s.r0) % h)];
      var v = (src.data || {})[GRID.cols[ci].key];
      return v === undefined ? null : v;
    });
}

/* ---------- 图片编辑：上传 / 粘贴 / 拖入 / 外链 ---------- */
function openImageEditor(tr, c, td) {
  var rid = +tr.getAttribute('data-rid');
  var cur = (ROWDATA[rid] || {})[c.key] || '';
  var url = cur, uploading = false;
  var body = '<div class="img-preview" id="im-prev"></div>'
    + '<div class="img-actions"><label class="img-upload">上传图片'
    + '<input type="file" id="im-file" accept="image/png,image/jpeg,image/gif,image/webp,image/bmp" style="display:none"></label>'
    + '<button class="btn" id="im-clear" type="button">移除</button></div>'
    + '<div class="img-msg" id="im-msg">支持 Ctrl+V 粘贴、拖入图片或上传本地文件，最大 8MB</div>'
    + '<div class="frm" style="margin-top:10px"><label>图片链接</label>'
    + '<input id="im-url" placeholder="https://... 或上传本地图片"></div>';
  modal('编辑图片', body,
    '<button class="btn" id="im-cancel">取消</button><button class="btn btn-primary" id="im-save">保存</button>',
    function (root) {
      root.querySelector('.box').classList.add('img-box');
      var prev = $('im-prev'), msg = $('im-msg');
      function preview(u) {
        prev.innerHTML = u
          ? '<img src="' + esc(u) + '" alt="">'
          : '<div class="img-preview-empty">还没有图片</div>';
      }
      function setUrl(u, sync) {
        url = u || '';
        preview(url);
        if (sync) $('im-url').value = url;
      }
      setUrl(cur, true);
      $('im-cancel').onclick = closeModal;
      $('im-clear').onclick = function () { setUrl('', true); msg.textContent = ''; };
      $('im-file').onchange = function () {
        var f = this.files && this.files[0];
        this.value = '';
        upload(f);
      };
      $('im-url').oninput = function () {
        url = this.value.trim();
        preview(url);
      };
      async function upload(f) {
        if (!f) return;
        if (f.size > 8 * 1024 * 1024) { msg.textContent = '图片不能超过 8MB'; return; }
        uploading = true;
        $('im-save').disabled = true;
        msg.textContent = '上传中…';
        try {
          var d = await uploadImageFile(state.tid, f);
          setUrl(d.url, true);
          msg.textContent = '已上传';
        } catch (e) {
          msg.textContent = '上传失败：' + e.message;
        }
        uploading = false;
        $('im-save').disabled = false;
      }
      root.addEventListener('paste', function (e) {
        var items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        for (var i = 0; i < items.length; i++) {
          if (items[i].type && items[i].type.indexOf('image/') === 0) {
            e.preventDefault();
            upload(items[i].getAsFile());
            return;
          }
        }
      });
      prev.addEventListener('dragover', function (e) { e.preventDefault(); });
      prev.addEventListener('drop', function (e) {
        e.preventDefault();
        var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        upload(f);
      });
      $('im-save').onclick = function () {
        if (uploading) { toast('图片还在上传，请稍候'); return; }
        var u = $('im-url').value.trim();
        closeModal(); clearCellSel();
        patchCell(tr, c.key, u);
      };
    });
}

/* ---------- 放大编辑弹窗（按列类型给对应控件） ---------- */
function openCellModal(td){
  var tr=td.closest('tr'), rid=+tr.getAttribute('data-rid');
  var c=colByKey(td.getAttribute('data-f'));
  if(!c) return;
  var et=curTable();
  if(et && et.my_role!=='editor'){ openRowPanel(rid); return; }
  if(c.type==='image'){ openImageEditor(tr,c,td); return; }
  var data=ROWDATA[rid]||{};
  var v=data[c.key];
  var body='';
  if(c.type==='formula'){
    body='<div class="cell-big-view">'+(v===null||v===undefined||v===''?'—':esc(String(v)))+'</div>'
        +'<div class="hint">公式列只读</div>';
  } else if(c.type==='select'){
    var opts=(c.options||[]);
    body='<div class="frm"><label>'+esc(c.label)+'</label><select id="cm-val"><option value="">（空）</option>'
      +opts.map(function(o){return '<option value="'+esc(o)+'"'+(String(v)===String(o)?' selected':'')+'>'+esc(o)+'</option>';}).join('')
      +'</select></div>';
  } else if(c.type==='multiselect'){
    var arr=Array.isArray(v)?v.map(String):(v?[String(v)]:[]);
    body='<div class="frm"><label>'+esc(c.label)+'</label><div class="cm-checks">'
      +(c.options||[]).map(function(o){return '<label class="cm-check"><input type="checkbox" value="'+esc(o)+'"'+(arr.indexOf(String(o))!==-1?' checked':'')+'> '+esc(o)+'</label>';}).join('')
      +'</div></div>';
  } else if(c.type==='checkbox'){
    body='<div class="frm"><label>'+esc(c.label)+'</label><label class="cm-check"><input type="checkbox" id="cm-val"'+(v?' checked':'')+'> 是</label></div>';
  } else if(c.type==='number'){
    body='<div class="frm"><label>'+esc(c.label)+'</label><input id="cm-val" type="text" inputmode="decimal" autocomplete="off" value="'+(v===null||v===undefined?'':esc(String(v)))+'"></div>';
  } else if(c.type==='date'){
    body='<div class="frm"><label>'+esc(c.label)+'</label><div class="date-field">'
      + '<input id="cm-val" readonly placeholder="选择日期" value="'+esc(String(v||'').slice(0,10))+'">'
      + '<button type="button" class="date-btn" id="cm-date-btn">'+DATE_ICON_SVG+'</button></div></div>';
  } else {
    body='<div class="frm"><label>'+esc(c.label)+'</label><textarea id="cm-val" class="cell-big" rows="10" placeholder="在这里输入…">'+esc(v===null||v===undefined?'':String(v))+'</textarea></div>';
  }
  var foot = c.type==='formula'
    ? '<button class="btn" id="cm-close">关闭</button>'
    : '<button class="btn" id="cm-cancel">取消</button><button class="btn btn-primary" id="cm-ok">保存</button>';
  modal('编辑 · '+c.label, body, foot, function(){
    $('cm-close') && ($('cm-close').onclick=function(){ closeModal(); });
    $('cm-cancel') && ($('cm-cancel').onclick=function(){ closeModal(); });
    var ok=$('cm-ok'); if(!ok) return;
    if(c.type==='date'){
      var cmv=$('cm-val'), cmb=$('cm-date-btn');
      if(cmv) cmv.onclick=function(){ openDatePicker(cmv); };
      if(cmb) cmb.onclick=function(e){ e.preventDefault(); openDatePicker(cmv); };
    }
    ok.onclick=function(){
      var val;
      if(c.type==='multiselect'){
        val=Array.from(document.querySelectorAll('.cm-checks input:checked')).map(function(x){return x.value;});
      } else if(c.type==='checkbox'){
        val=$('cm-val').checked;
      } else {
        val=$('cm-val').value;
      }
      closeModal(); clearCellSel();
      patchCell(tr, c.key, val);
    };
  });
}
/* ---------- 单选：双击弹出可选项浮层 ---------- */
var cellPop = null;
function closeCellPop(){ if(cellPop){ cellPop.remove(); cellPop=null; } }
function openSelectPop(td, c){
  closeCellPop();
  var tr=td.closest('tr'), key=c.key, rid=+tr.getAttribute('data-rid');
  var rawv=(ROWDATA[rid]||{})[key];
  var cur=(rawv===null||rawv===undefined)?'':String(rawv);
  var pop=document.createElement('div');
  pop.className='cell-pop';
  var r=td.getBoundingClientRect();
  pop.style.left=Math.max(8,Math.min(r.left, window.innerWidth-250))+'px';
  pop.style.top=Math.min(r.bottom+4, window.innerHeight-300)+'px';
  pop.style.minWidth=Math.max(r.width,170)+'px';
  pop.innerHTML=(c.options||[]).map(function(o){
    return '<div class="cp-opt'+(o===cur?' on':'')+'" data-v="'+esc(o)+'">'
      + '<span class="tag '+tagFor(o,c)+'">'+esc(o)+'</span>'
      + (o===cur?'<span class="cp-check">✓</span>':'')+'</div>';
  }).join('') + '<div class="cp-opt cp-clear" data-v="">（空）</div>';
  document.body.appendChild(pop); cellPop=pop;
  pop.onclick=function(e){
    e.stopPropagation();
    var it=e.target.closest('.cp-opt'); if(!it) return;
    var v=it.getAttribute('data-v');
    closeCellPop(); clearCellSel();
    patchCell(tr, key, v);
  };
  setTimeout(function(){
    document.addEventListener('click', function h(ev){
      if(!ev.target.closest('.cell-pop')){ closeCellPop(); document.removeEventListener('click',h); }
    });
  },0);
}

/* ---------- 多选：双击弹出勾选浮层 ---------- */
function openMultiPop(td, c){
  closeCellPop();
  var tr=td.closest('tr'), key=c.key, rid=+tr.getAttribute('data-rid');
  var raw=(ROWDATA[rid]||{})[key];
  var arr=Array.isArray(raw)?raw.map(String):(raw?[String(raw)]:[]);
  var pop=document.createElement('div');
  pop.className='cell-pop cell-pop-multi';
  var r=td.getBoundingClientRect();
  pop.style.left=Math.max(8,Math.min(r.left, window.innerWidth-260))+'px';
  pop.style.top=Math.min(r.bottom+4, window.innerHeight-340)+'px';
  pop.style.minWidth=Math.max(r.width,190)+'px';
  pop.innerHTML=(c.options||[]).map(function(o){
    return '<label class="cp-opt cp-multi" data-v="'+esc(o)+'">'
      + '<input type="checkbox" value="'+esc(o)+'"'+(arr.indexOf(String(o))!==-1?' checked':'')+'>'
      + '<span class="tag '+tagFor(o,c)+'">'+esc(o)+'</span></label>';
  }).join('') + '<div class="cp-foot"><button class="btn" data-act="cancel">取消</button>'
    + '<button class="btn btn-primary" data-act="ok">确定</button></div>';
  document.body.appendChild(pop); cellPop=pop;
  pop.onclick=function(e){ e.stopPropagation(); };
  function commitMulti(){
    if (!pop.isConnected) return;
    var vals=Array.from(pop.querySelectorAll('input:checked')).map(function(x){return x.value;});
    closeCellPop(); clearCellSel();
    patchCell(tr, key, vals);
  }
  pop.querySelector('[data-act="cancel"]').onclick=function(){ closeCellPop(); };
  pop.querySelector('[data-act="ok"]').onclick=commitMulti;
  setTimeout(function(){
    document.addEventListener('mousedown', function h(ev){
      if (ev.target.closest && ev.target.closest('.cell-pop')) return;
      commitMulti();                       // 点到外面 = 保存当前勾选，而不是丢掉
      document.removeEventListener('mousedown', h, true);
    }, true);
  },0);
}

/* 网格里显示的是格式化后的值（百分比/千分位/批注角标），编辑要的是原始值。
   cellPlainText 去掉批注角标；submitCellValue 把带 % 的显示值还原成原值。 */
function cellPlainText(td){
  var clone=td.cloneNode(true);
  clone.querySelectorAll('.cmt-dot').forEach(function(x){ x.remove(); });
  return clone.textContent.trim();
}
function hasPercentFormat(c){
  var opts=c&&c.options;
  var df=(opts&&!Array.isArray(opts))?opts.display_format:null;
  return !!(df&&df.percent);
}
function submitCellValue(c,v){
  if(hasPercentFormat(c)){
    var s=String(v==null?'':v).trim();
    if(/%\s*$/.test(s)){
      var n=parseFloat(s.replace(/[,\s%]/g,''));
      if(isFinite(n)) return n/100;
    }
  }
  return v;
}
/* 粘贴/填充时按列类型归一化。日期列允许 12月21日、12/21、2026年12月21日
   等常见来源格式，统一落成 YYYY-MM-DD，避免同一列里中文日期和 ISO 日期共存。 */
function normalizePastedDate(v){
  var s=String(v==null?'':v).trim();
  if(!s) return null;
  s=s.replace(/\s+(?:[0-2]?\d:[0-5]\d(?::[0-5]\d)?).*$/,'');
  var y=new Date().getFullYear(), m;
  if((m=/^(\d{4})[-\/.年](\d{1,2})[-\/.月](\d{1,2})(?:[日号])?$/.exec(s))){
    y=+m[1];
  } else if((m=/^(\d{4})(\d{2})(\d{2})$/.exec(s))){
    y=+m[1];
  } else if((m=/^(\d{1,2})[-\/.月](\d{1,2})(?:[日号])?$/.exec(s))){
    var mm=+m[1], dd=+m[2];
    m=[null,y,mm,dd];
  } else if((m=/^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$/.exec(s))){
    y=+m[3]; var mm2=+m[1], dd2=+m[2]; m=[null,y,mm2,dd2];
  } else {
    return s;
  }
  var mo=+m[2], da=+m[3];
  if(mo<1||mo>12||da<1||da>31) return s;
  function p(n){ return (n<10?'0':'')+n; }
  return y+'-'+p(mo)+'-'+p(da);
}
function normalizePastedValue(c,v){
  if(v===null||v===undefined||v==='') return null;
  if(c&&c.type==='date') return normalizePastedDate(v);
  return v;
}
function openEdit(td, seed, ev){
  if(td.querySelector('input')||document.querySelector('.cell-pop')) return;   // 已在编辑
  var c=colByKey(td.getAttribute('data-f'));
  if(!c||c.type==='formula') return;
  var et=curTable();
  if(et && et.my_role!=='editor'){ toast('只读权限，不能修改数据'); return; }
  if(c.type==='image'){ openImageEditor(td.closest('tr'),c,td); return; }
  if(c.type==='checkbox'){
    var tr0=td.closest('tr'), rid0=+tr0.getAttribute('data-rid');
    var cur0=!!((ROWDATA[rid0]||{})[c.key]);
    patchCell(tr0, c.key, !cur0); return;
  }
  if(c.type==='select'){ openSelectPop(td,c); return; }
  if(c.type==='multiselect'){ openMultiPop(td,c); return; }
  var rid=+td.closest('tr').getAttribute('data-rid');
  var rawVal=(ROWDATA[rid]||{})[c.key];
  var raw;
  if(c.type==='number') raw=cellPlainText(td);                 // 显示值（百分比保留），提交时还原
  else if(c.type==='date') raw=normalizePastedDate(rawVal) || String(rawVal==null?'':rawVal).slice(0,10);
  else raw=(typeof rawVal==='string'||typeof rawVal==='number')?String(rawVal):cellPlainText(td);
  if(raw==='—')raw='';
  var orig=td.innerHTML;
  if(c.type==='date'){
    var rawD=raw.slice(0,10);
    td.innerHTML='<div class="mt-editor mt-date"><input class="mt-editor-ipt" readonly placeholder="选择日期" value="'+esc(rawD)+'"><span class="mt-date-ic">'+DATE_ICON_SVG+'</span></div>';
    var iptD=td.querySelector('input');
    var commitD=function(v){
      iptD.onblur=null;
      if(String(v||'')===String(rawD)){ td.innerHTML=orig; editing=false; return; }
      patchCell(td.closest('tr'), c.key, submitCellValue(c, v));
    };
    iptD.focus();
    iptD.onclick=function(){ openDatePicker(iptD,{onPick:commitD}); };
    iptD.onkeydown=function(e){
      if(e.key==='Enter'){
        e.preventDefault();
        if(DP && DP.sel) return;                 // 交给全局 Enter：选中的日期
        e.stopPropagation(); closeDatePicker(); commitD(iptD.value);
      } else if(e.key==='Escape'){
        e.stopPropagation(); closeDatePicker(); iptD.onblur=null; td.innerHTML=orig; editing=false;
      }
    };
    iptD.onblur=function(){ if(DP && DP.input===iptD) return; commitD(iptD.value); };
    editing=true;
    openDatePicker(iptD,{onPick:commitD});
    return;
  }
  // 数字列用文本框：库里允许「2万 / 1.8万 / 4.7万」这类带单位的值，
  // type=number 会把它们判为非法并清空，失焦保存就把原值覆盖没了
  var inputType = c.type==='number' ? ' type="text" inputmode="decimal" autocomplete="off"' : '';
  td.innerHTML='<div class="mt-editor"><input class="mt-editor-ipt"'+inputType+'></div>';
  var ipt=td.querySelector('input');
  ipt.value = (typeof seed==='string' && seed.length) ? seed : raw;   // 直接打字编辑：用新输入的字替换原值
  ipt.focus();
  var len = ipt.value.length;
  // 双击修改现有内容时光标固定在末尾，不按点击位置落在中间。
  try { ipt.setSelectionRange(len, len); } catch(e) {}
  var commit = function(){
    var v = ipt.value;
    ipt.onblur = null;
    if (v === raw) { td.innerHTML = orig; editing = false; return; }
    patchCell(td.closest('tr'), c.key, submitCellValue(c, v));
  };
  ipt.onkeydown=function(e){
    if(e.key==='Enter'){ e.preventDefault(); e.stopPropagation(); commit(); }
    else if(e.key==='Escape'){ e.stopPropagation(); ipt.onblur=null; td.innerHTML=orig; editing=false; }
    else if(e.key==='Tab'){
      // 表格习惯：Tab 提交并跳到右边一格，Shift+Tab 往左
      e.preventDefault(); e.stopPropagation();
      var nb=cellNeighbor(td, e.shiftKey?-1:1);
      commit();
      if(nb && nb.isConnected) selectCell(nb);
    }
  };
  ipt.onblur=commit;
  editing=true;
}
/* 同一行连续保存必须串行：后一个请求要等前一个回来、g.ver 更新后再发，
   否则两次都带旧 ver，服务端会把用户自己的第二次编辑判成 409。 */
var ROW_SAVE_Q = Object.create(null);
function saveRowValue(rid,key,val){
  var tid=state.tid;        // 入队时捕获：排队期间切表，旧表的编辑不能打到新表
  var prev=ROW_SAVE_Q[rid]||Promise.resolve();
  var run=prev.then(function(){ return _saveRowValue(tid,rid,key,val); },
                    function(){ return _saveRowValue(tid,rid,key,val); });
  ROW_SAVE_Q[rid]=run;
  function done(){ if(ROW_SAVE_Q[rid]===run) delete ROW_SAVE_Q[rid]; }
  run.then(done, done);
  return run;
}
function filterUsesKey(key) {
  var f = state.filters || {};
  if (typeof isAdvFilter === 'function' && isAdvFilter(f)) {
    var hit = false;
    (function walk(c) {
      if (hit || !c) return;
      if (c.conds) { c.conds.forEach(walk); return; }
      if (c.key === key) hit = true;
    })(f);
    return hit;
  }
  return f[key] !== undefined;
}

async function _saveRowValue(tid,rid,key,val){
  if(state.tid!==tid){ toast('表已切换，这次编辑未保存'); var e0=new Error('table switched'); e0.kbSwitched=true; throw e0; }
  var tr=document.querySelector('#tbody tr[data-rid="'+rid+'"]');
  var g=null, gi=-1;
  if(GRID){ for(var i=0;i<GRID.d.rows.length;i++){ if(GRID.d.rows[i].id===rid){ g=GRID.d.rows[i]; gi=i; break; } } }
  if(!tr && !g) throw new Error('该行不在当前页');
  var td=tr ? tr.querySelector('td[data-f="'+CSS.escape(key)+'"]') : null;
  var ver=g ? (+g.ver||1) : (td ? (+td.getAttribute('data-ver')||1) : 1);
  var cc=colByKey(key), oldHtml=td ? td.innerHTML : null;
  var oldVal=(ROWDATA[rid]||{})[key];
  // 先就地显示新值，网络往返期间输入框已经消失，不让人等
  if(td && cc){ td.innerHTML=cellHtml(val,cc); td.setAttribute('data-ts',String(Date.now())); }
  var res;
  try { res=await api('/api/tables/'+tid+'/rows/'+rid,'PATCH',{data:{[key]:val},ver:ver}); }
  catch(e){ if(td && oldHtml!==null) td.innerHTML=oldHtml; throw e; }
  if (res && res.sync_error) toast('已保存，但同步回汇总失败：' + res.sync_error);
  if(state.tid!==tid) return res;   // 请求期间切表：结果已存原表，不再改当前表的 UI/缓存
  var row=res.row||{}; var nver=res.ver||ver+1;
  ROWDATA[rid]=row;
  if(g){ g.data=row; g.ver=nver; }
  // 记一笔撤销：把这一格的原值、新值存起来（Ctrl+Z 再把原值保存一次）
  if(!UNDO_SUPPRESS && !sameVal(oldVal,val)) undoPush({tid:tid,label:(cc&&cc.label)||key,cells:[{rid:rid,key:key,old:oldVal===undefined?null:oldVal,new:val}]});
  // 只有搜索、排序本列、筛选本列才可能改变这一行的可见位置；改别的列时
  // 只就地更新这一行，别为每一格都整页重拉（那是输入抖动的来源）。
  var needsReload = !!(state.kw || state.sort === key || filterUsesKey(key));
  invalidateRows(tid);                    // 只有这张表的行变了
  if(tr && tr.isConnected){
    tr.querySelectorAll('td[data-f]').forEach(function(cell){
      var c2=colByKey(cell.getAttribute('data-f')); if(!c2)return;
      cell.innerHTML=cellHtml(row[c2.key],c2);
      cell.setAttribute('data-ver',nver);
    });
  }
  if (needsReload) await loadRows();
  if (cc && cc.dup_warn && !sameVal(oldVal, val)) checkDupAfterSave(tid, rid, key, val);
  return res;
}
async function patchCell(tr,key,val){
  editing=false;
  try { await saveRowValue(+tr.getAttribute('data-rid'),key,val); }
  catch(e){ if(!e.kbSwitched) toast('保存失败：'+e.message); await loadRows(); }
}

/* 列配置了「重复值提示」时，保存后跨主表/兄弟副本查重；命中只提示、不回滚保存。
   红色闪烁加在刚填写的格子上，3 秒后自动消失。 */
function flashDupCell(rid, key) {
  var td = document.querySelector('#tbody tr[data-rid="' + rid + '"] td[data-f="' + CSS.escape(key) + '"]');
  if (!td) return;
  if (td._dupTimer) window.clearTimeout(td._dupTimer);
  td.classList.remove('cell-dup');
  void td.offsetWidth;
  td.classList.add('cell-dup');
  // 动画 1s × 3 次（共 3s），留 200ms 余量后再摘类，避免提前截断。
  td._dupTimer = window.setTimeout(function(){ td.classList.remove('cell-dup'); }, 3200);
}
async function checkDupAfterSave(tid, rid, key, val) {
  var c = colByKey(key);
  if (!c || !c.dup_warn) return;
  if (val === null || val === undefined || val === '' || (Array.isArray(val) && !val.length)) return;
  try {
    var raw = (typeof val === 'object') ? JSON.stringify(val) : String(val);
    var url = '/api/tables/' + tid + '/duplicates?key=' + encodeURIComponent(key)
      + '&value=' + encodeURIComponent(raw) + '&rid=' + encodeURIComponent(rid);
    var r = await api(url);
    if (r && r.count > 0) {
      flashDupCell(rid, key);
      toast('该列有重复值：' + r.count + ' 行（同列，含其他副本）');
    }
  } catch (_) {
    /* 查重失败不影响已保存的数据 */
  }
}
/* 批量粘贴/填充后的查重：和单格保存共用同一套接口和闪烁。
   不阻塞写入结果，查重失败也不影响已保存的数据。 */
function checkDupCells(tid, cells) {
  (cells || []).forEach(function (x) {
    if (!x || !x.rid || !x.key) return;
    checkDupAfterSave(tid, x.rid, x.key, x.val);
  });
}

/* ============ 撤销 / 重做（Ctrl+Z / Ctrl+Y） ============
   栈里存“一组单元格改动”：单格编辑是一条，批量粘贴是一条。撤销就是把旧值再保存一遍，
   仍然走乐观锁（期间别人改过这一行会失败并提示），并且只对当前这张表生效。 */
var UNDO_STACK = [], REDO_STACK = [], UNDO_MAX = 50;
var UNDO_SUPPRESS = false, UNDO_BUSY = false;
function sameVal(a, b) {
  return JSON.stringify(a === undefined ? null : a) === JSON.stringify(b === undefined ? null : b);
}
function undoPush(entry) {
  if (UNDO_SUPPRESS) return;
  UNDO_STACK.push(entry);
  if (UNDO_STACK.length > UNDO_MAX) UNDO_STACK.shift();
  REDO_STACK = [];
}
function rowVer(rid) {
  if (!GRID) return null;
  for (var i = 0; i < GRID.d.rows.length; i++) if (GRID.d.rows[i].id === rid) return +GRID.d.rows[i].ver || 1;
  return null;
}
/* 撤销要用的版本号：当前页拿不到（改完翻页/切过滤条件）就按 rid 现查一次，
   以前直接放弃 -> 用户翻页后 Ctrl+Z 只会提示“这几行不在当前页，没改动” */
async function verForUndo(rid) {
  var v = rowVer(rid);
  if (v !== null) return v;
  try {
    var d = await api('/api/tables/' + state.tid + '/rows/by-ids?ids=' + rid);
    var r = (d && d.rows && d.rows[0]) || null;
    return r ? (+r.ver || 1) : null;
  } catch (e) { return null; }
}
async function applyUndoEntry(entry, redo) {
  if (UNDO_BUSY) return false;
  UNDO_BUSY = true; UNDO_SUPPRESS = true;
  var ok = 0, fail = 0, lastErr = '';
  try {
    var byRow = {};
    entry.cells.forEach(function (c) { (byRow[c.rid] = byRow[c.rid] || []).push(c); });
    var rids = Object.keys(byRow);
    for (var i = 0; i < rids.length; i++) {
      var rid = +rids[i], list = byRow[rids[i]];
      var ver = await verForUndo(rid);
      if (ver === null) { fail += list.length; continue; }     // 查不到版本号（行被删了）
      var data = {};
      list.forEach(function (c) { data[c.key] = redo ? c.new : c.old; });
      try { await api('/api/tables/' + state.tid + '/rows/' + rid, 'PATCH', { data: data, ver: ver }); ok += list.length; }
      catch (e) { fail += list.length; lastErr = e.message; }
    }
  } finally { UNDO_SUPPRESS = false; UNDO_BUSY = false; }
  try { await loadRows(); } catch (e) {}
  if (ok) {
    toast((redo ? '已重做' : '已撤销') + '：' + entry.label + (fail ? ('（' + fail + ' 格没成功）') : ''));
  } else {
    toast((redo ? '重做失败' : '撤销失败') + '：' + (lastErr || '这几行不在当前页，没改动'));
  }
  return ok > 0;
}
async function doUndo() {
  var e = UNDO_STACK[UNDO_STACK.length - 1];
  if (!e) { toast('没有可撤销的修改'); return; }
  if (e.tid !== state.tid) { toast('最近一次修改在别的表，切回那张表再撤销'); return; }
  if (await applyUndoEntry(e, false)) { UNDO_STACK.pop(); REDO_STACK.push(e); }
}
async function doRedo() {
  var e = REDO_STACK[REDO_STACK.length - 1];
  if (!e) { toast('没有可重做的修改'); return; }
  if (e.tid !== state.tid) { toast('最近一次修改在别的表，切回那张表再重做'); return; }
  if (await applyUndoEntry(e, true)) { REDO_STACK.pop(); UNDO_STACK.push(e); }
}
document.addEventListener('keydown', function (e) {
  if (!(e.ctrlKey || e.metaKey)) return;
  var el = document.activeElement, tag = el && el.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return;  // 输入框里的撤销交给浏览器
  if (!$('table-view') || !$('table-view').classList.contains('on')) return;
  if ($('mask') || openFilter) return;
  var k = (e.key || '').toLowerCase();
  if (k === 'z' && !e.shiftKey) { e.preventDefault(); doUndo(); }
  else if ((k === 'z' && e.shiftKey) || k === 'y') { e.preventDefault(); doRedo(); }
});

