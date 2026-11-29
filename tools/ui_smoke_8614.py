# -*- coding: utf-8 -*-
"""8614 多维表 · 提交前必跑的界面冒烟（真实浏览器 CDP）

覆盖：打开表 / 高级筛选应用 / ＋行 不被隐藏 / 硬刷新保持 / 切页签回来保持 /
清除筛选后服务端归零 / 工具按钮齐全。

用法：
  python ui_smoke_8614.py            # 用 chrome01 (9221) 里已登录的实例
  python ui_smoke_8614.py --port 9223
退出码 0 = 全过，1 = 有失败项（可直接当提交门禁用）。
"""
import argparse
import json
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
import websocket

BASE = 'https://127.0.0.1:8614'


def api_login(user='admin', pwd='admin123'):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj),
                                     urllib.request.HTTPSHandler(context=ctx))
    body = json.dumps({'username': user, 'password': pwd}).encode()
    req = urllib.request.Request(BASE + '/__auth/login', data=body, method='POST',
                                 headers={'Content-Type': 'application/json'})
    op.open(req, timeout=20).read()
    return op


def get_meta(op):
    raw = op.open(BASE + '/api/meta', timeout=20).read()
    return json.loads(raw.decode())


class UI:
    def __init__(self, port):
        tabs = json.loads(urllib.request.urlopen('http://127.0.0.1:%d/json/list' % port, timeout=8).read())
        page = [t for t in tabs if t['type'] == 'page' and str(t.get('url', '')).startswith(BASE)]
        if not page:
            # 没有多维表的标签页就自己开一个（别去驱动别的页面，比如协作台）
            tabs = json.loads(urllib.request.urlopen('http://127.0.0.1:%d/json/new?%s' % (port, BASE), timeout=8).read()) if False else None
            raise SystemExit('端口 %d 上没有打开 %s 的标签页，请先打开它' % (port, BASE))
        self.ws = websocket.create_connection(page[0]['webSocketDebuggerUrl'], timeout=40, max_size=None)
        self.i = 0
        self.cmd('Runtime.enable')
        self.cmd('Page.enable')

    def cmd(self, method, **params):
        self.i += 1
        self.ws.send(json.dumps({'id': self.i, 'method': method, 'params': params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get('id') == self.i:
                return msg.get('result', {})

    def js(self, expr):
        r = self.cmd('Runtime.evaluate', expression=expr, returnByValue=True, awaitPromise=True)
        v = r.get('result', {})
        if v.get('subtype') == 'error':
            return 'JSERR:' + str(v.get('description'))[:160]
        return v.get('value')

    def reload(self, wait=5.5):
        self.cmd('Page.reload', ignoreCache=True)
        time.sleep(wait)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


RESULTS = []


def check(name, cond, detail=''):
    RESULTS.append((bool(cond), name, detail))
    print(('PASS  ' if cond else 'FAIL  '), '|', name, '|', detail)


def visible_buttons(ui):
    v = ui.js("(function(){return Array.from(document.querySelectorAll('.tb-tools .btn'))"
              ".filter(function(b){return b.offsetParent}).map(function(b){return b.id||b.className}).sort()})()")
    return v if isinstance(v, list) else None


def check_toolbar(name, ui, before, added_ok=(), missing_ok=()):
    """操作前后工具栏可见按钮集合必须只剩声明的 delta；失败时打印少了/多了哪些 id。"""
    after = visible_buttons(ui)
    if before is None or after is None:
        check(name, False, 'visibleButtons 取值失败 before=%r after=%r' % (before, after))
        return after or before
    missing = sorted(set(before) - set(after))
    added = sorted(set(after) - set(before))
    ok = missing == sorted(missing_ok) and added == sorted(added_ok)
    detail = '' if ok else 'missing=%s added=%s（预期 added=%s missing=%s）' % (
        missing, added, sorted(added_ok), sorted(missing_ok))
    check(name, ok, detail)
    return after


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=9221)
    ap.add_argument('--tid', type=int, default=0, help='要测的表 id（默认取第一张）')
    args = ap.parse_args()

    op = api_login()
    meta = get_meta(op)
    tid = args.tid or (meta['tables'][0]['id'] if meta.get('tables') else 0)
    other = next((t['id'] for t in meta.get('tables') or [] if t['id'] != tid), 0)
    if not tid:
        raise SystemExit('库里没有表可测')

    ui = UI(args.port)
    ui.reload()
    if not ui.js("(typeof ME!=='undefined'&&ME)?ME.username:''"):
        ui.js("(function(){var u=document.getElementById('u'),p=document.getElementById('p'),b=document.getElementById('b');"
              "if(u&&p&&b){u.value='admin';p.value='admin123';b.click();return 'login'}return 'no-form'})()")
        time.sleep(4)

    # 1) 打开表
    ui.js('openSheet(%d)' % tid)
    time.sleep(3)
    # 规范化起点：如果表本来就带筛选，先清掉，保证工具行快照从「无筛选」开始
    if ui.js("(function(){var b=document.getElementById('btn-reset');return !!(b&&b.offsetParent)})()") is True:
        ui.js("document.getElementById('btn-reset').click()")
        time.sleep(2.5)
    check('打开表后有行', ui.js("document.querySelectorAll('#tbody tr').length") > 0,
          '行数=%s' % ui.js("document.querySelectorAll('#tbody tr').length"))
    check('＋行按钮显示', ui.js("(function(){var b=document.getElementById('btn-add-row');return !!(b&&b.offsetParent)})()") is True)
    check('筛选按钮显示', ui.js("(function(){var b=document.getElementById('btn-filter');return !!(b&&b.offsetParent)})()") is True)
    check('建立副本按钮显示', ui.js("(function(){var b=document.getElementById('btn-replica');return !!(b&&b.offsetParent)})()") is True)
    tb = ui.js("""(function(){
      var w=document.querySelector('.tb-tools'); if(!w) return null;
      var ks=Array.from(w.children).filter(function(e){return e.offsetParent});
      var cs=ks.map(function(e){return e.offsetTop+e.offsetHeight/2});
      return {h:w.offsetHeight, cmin:Math.min.apply(null,cs), cmax:Math.max.apply(null,cs),
              over:w.scrollWidth-w.clientWidth};
    })()""")
    check('工具栏单行且不溢出',
          isinstance(tb, dict) and tb.get('h', 999) <= 40 and tb.get('cmax', 0) - tb.get('cmin', 0) <= 1
          and tb.get('over', 999) <= 1, str(tb))
    base_btns = visible_buttons(ui)
    check('工具栏按钮快照非空', bool(base_btns), 'buttons=%s' % (base_btns,))

    # 延迟 /api/meta：刷新期间 META 未就绪（curTable 取不到表）时，applyRoleUI 不能把＋行藏掉
    meta_delay = ui.js("""(async function(){
      var origApi=api, origMeta=META, release=null;
      try {
        api=function(path){
          if(path.indexOf('/api/meta')===0){ return new Promise(function(res){ release=function(){ origApi(path).then(res,res); }; }); }
          return origApi.apply(null, arguments);
        };
        var p=refreshMeta(state.tid);
        await new Promise(function(r){ setTimeout(r, 300); });
        var b=document.getElementById('btn-add-row');
        var during=!!(b&&b.offsetParent);
        META={tables:[]}; applyRoleUI(); META=origMeta; applyRoleUI();
        var nullMeta=!!(b&&b.offsetParent);
        if(release) release();
        await p.catch(function(){});
        return 'during='+during+' nullMeta='+nullMeta;
      } finally {
        api=origApi; META=origMeta; applyRoleUI();
        try { if(release) release(); } catch(e){}
      }
    })()""")
    md = (meta_delay or '').lower() if isinstance(meta_delay, str) else ''
    check('延迟 /api/meta 期间＋行不被隐藏',
          'during=true' in md and 'nullmeta=true' in md, str(meta_delay))

    # 2) 用高级筛选设一个条件（选第一列 + 包含 一个必然存在不了的值 → 结果应 0 行，便于判定）
    ui.js("document.getElementById('btn-filter').click()")
    time.sleep(1.2)
    check('筛选面板打开', ui.js("!!document.querySelector('#adv-conds .adv-cond')") is True)
    ui.js("""(function(){var row=document.querySelector('#adv-conds .adv-cond');
      var op=row.querySelector('.adv-op'); op.value='empty'; op.dispatchEvent(new Event('change',{bubbles:true})); return 1})()""")
    time.sleep(0.8)
    ui.js("document.getElementById('adv-ok').click()")
    time.sleep(3.5)

    check('筛选后 ＋行仍在', ui.js("(function(){var b=document.getElementById('btn-add-row');return !!(b&&b.offsetParent)})()") is True)
    check_toolbar('筛选后工具栏集合不变', ui, base_btns, added_ok=['btn-reset'])
    meta2 = get_meta(op)
    sf = [t for t in meta2['tables'] if t['id'] == tid][0].get('shared_filter')
    check('筛选已写进服务端（共享）', bool(sf and sf.get('filters')), 'shared_filter=%s' % (json.dumps(sf, ensure_ascii=False)[:80] if sf else None))

    # 3) 硬刷新保持
    ui.reload(6)
    check('硬刷新后仍是筛选状态', ui.js("(function(){return !!(state.filters&&state.filters.conds&&state.filters.conds.length)})()") is True,
          'filters=%s' % str(ui.js("JSON.stringify(state.filters)"))[:60])
    check('硬刷新后 ＋行仍在', ui.js("(function(){var b=document.getElementById('btn-add-row');return !!(b&&b.offsetParent)})()") is True)
    check_toolbar('硬刷新后工具栏集合不变', ui, base_btns, added_ok=['btn-reset'])

    # 4) 切页签再回来
    if other:
        ui.js("(function(){var el=Array.from(document.querySelectorAll('.sheet-tab[data-id]')).filter(function(x){return +x.getAttribute('data-id')===%d})[0]; if(el) el.click(); return 1})()" % other)
        time.sleep(2.5)
        ui.js("(function(){var el=Array.from(document.querySelectorAll('.sheet-tab[data-id]')).filter(function(x){return +x.getAttribute('data-id')===%d})[0]; if(el) el.click(); return 1})()" % tid)
        time.sleep(2.5)
        check('切走再切回仍是筛选状态', ui.js("(function(){return !!(state.filters&&state.filters.conds&&state.filters.conds.length)})()") is True)
        check('切回来 ＋行仍在', ui.js("(function(){var b=document.getElementById('btn-add-row');return !!(b&&b.offsetParent)})()") is True)
        check_toolbar('切回来工具栏集合不变', ui, base_btns, added_ok=['btn-reset'])

    # 5) 清除筛选
    ui.js("document.getElementById('btn-filter').click()")
    time.sleep(1.2)
    ui.js("document.getElementById('adv-clear').click()")
    time.sleep(3)
    meta3 = get_meta(op)
    sf3 = [t for t in meta3['tables'] if t['id'] == tid][0].get('shared_filter')
    check('清除后服务端归零', not sf3, 'shared_filter=%s' % sf3)
    check('清除后 ＋行仍在', ui.js("(function(){var b=document.getElementById('btn-add-row');return !!(b&&b.offsetParent)})()") is True)
    check_toolbar('清除后工具栏集合不变', ui, base_btns)

    ui.close()
    fails = [r for r in RESULTS if not r[0]]
    print()
    print('总计 %d，FAIL %d' % (len(RESULTS), len(fails)))
    for _ok, name, det in fails:
        print('  FAIL:', name, '|', det)
    return 0 if not fails else 1


if __name__ == '__main__':
    sys.exit(main())
