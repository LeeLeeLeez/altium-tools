# -*- coding: utf-8 -*-
"""make_layout_html.py —— 把 altium-layout-v1 的 JSON 变成独立可看的 HTML。

用法：
    python make_layout_html.py "E:\\project\\...\\altium-layout-20261211-210451.json"
    python make_layout_html.py <json> -o <输出.html>      # 指定输出
    python make_layout_html.py <json> --no-embed          # 走 fetch 读同目录 json

输出默认是同目录的 `<json文件名>.view.html`，JSON 直接嵌在脚本里，双击就能看，
不依赖后端、不需要起服务（file:// 直接打开）。
"""
import argparse
import json
import os
import sys

TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>__TITLE__</title>
<style>
:root{
  --bg:#f5f7fa; --surface:#ffffff; --border:#e1e7ef; --text:#1f2937; --muted:#6b7280;
  --accent:#2563eb; --accent2:#1d4ed8; --ok:#16a34a; --warn:#ea580c; --danger:#ef4444;
  --glass:rgba(255,255,255,.72);
}
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0;background:
    radial-gradient(1200px 600px at 12% -10%,#dbeafe 0%,transparent 60%),
    radial-gradient(900px 500px at 100% 0%,#e0f2fe 0%,transparent 55%),
    var(--bg);
  color:var(--text);font-family:"Microsoft YaHei UI","Segoe UI",system-ui,sans-serif;
  display:flex;flex-direction:column;overflow:hidden;
}
header{
  display:flex;align-items:center;gap:12px;flex-wrap:wrap;
  padding:12px 18px;background:var(--glass);backdrop-filter:blur(14px);
  border-bottom:1px solid var(--border);z-index:5;
}
h1{margin:0;font-size:15px;font-weight:700;letter-spacing:.2px}
.sub{font-size:12px;color:var(--muted);margin-top:2px}
.spacer{flex:1 1 auto}
.chip{
  display:inline-flex;align-items:center;gap:6px;padding:5px 10px;border-radius:999px;
  border:1px solid var(--border);background:#fff;font-size:12px;color:var(--text);
  cursor:pointer;user-select:none;transition:.15s;
}
.chip:hover{border-color:#bfdbfe;background:#f8fbff}
.chip.on{background:var(--accent);border-color:var(--accent);color:#fff}
.chip .dot{width:9px;height:9px;border-radius:50%;background:currentColor;opacity:.85}
.chip.off{opacity:.42;text-decoration:line-through}
.btn{
  padding:6px 12px;border-radius:9px;border:1px solid var(--border);background:#fff;
  font-size:12px;color:var(--text);cursor:pointer;transition:.15s;
}
.btn:hover{border-color:#bfdbfe;background:#f8fbff}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{background:var(--accent2)}
main{flex:1 1 auto;display:flex;min-height:0;gap:0}
#stage{position:relative;flex:1 1 auto;min-width:0}
canvas{display:block;width:100%;height:100%;cursor:grab}
canvas.drag{cursor:grabbing}
aside{
  width:300px;flex:0 0 300px;border-left:1px solid var(--border);
  background:var(--glass);backdrop-filter:blur(14px);overflow:auto;padding:14px;
}
aside h2{font-size:12px;color:var(--muted);font-weight:700;letter-spacing:.4px;
  text-transform:uppercase;margin:16px 0 8px}
aside h2:first-child{margin-top:0}
.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 10px;font-size:12.5px;line-height:1.7}
.kv b{font-weight:600;color:var(--muted)}
.kv span{word-break:break-all}
.lines{font-size:12px;color:#374151;line-height:1.9}
.lines div::before{content:"• ";color:var(--accent)}
footer{
  padding:6px 14px;font-size:12px;color:var(--muted);background:var(--glass);
  border-top:1px solid var(--border);display:flex;gap:14px;align-items:center;
}
.tip{font-family:ui-monospace,Consolas,monospace}
details{margin-top:10px}
summary{cursor:pointer;font-size:12px;color:var(--muted)}
pre{margin:8px 0 0;padding:10px;border-radius:10px;background:#0b1220;color:#cbd5e1;
  font-size:11px;line-height:1.5;max-height:240px;overflow:auto}
</style>
</head>
<body>
<header>
  <div>
    <h1 id="title">布局视图</h1>
    <div class="sub" id="subtitle"></div>
  </div>
  <div class="spacer"></div>
  <button class="btn" id="fit">适应窗口</button>
  <button class="btn primary" id="iso">同构预览</button>
  <button class="btn primary" id="onlyGroups">只看组外形</button>
  <button class="btn" id="saveJson">导出同构 JSON</button>
  <button class="btn" id="showAll">全部显示</button>
  <button class="btn" id="labels">位号</button>
</header>
<main>
  <div id="stage"><canvas id="cv"></canvas></div>
  <aside>
    <h2>板信息</h2>
    <div class="kv" id="info"></div>
    <h2>组外形</h2>
    <div id="groups" style="display:flex;flex-wrap:wrap;gap:6px"></div>
    <h2>扫描摘要</h2>
    <div class="lines" id="lines"></div>
    <details><summary>原始 JSON（点开）</summary><pre id="raw"></pre></details>
  </aside>
</main>
<footer>
  <span>滚轮缩放 · 拖动平移 · 双击适应窗口 · 同构预览可切换</span>
  <span class="spacer"></span>
  <span class="tip" id="coord">—</span>
</footer>

<script id="payload" type="application/json">__DATA__</script>
<script>
(async () => {
  const P = JSON.parse(document.getElementById('payload').textContent);
  const D = P.data || P;
  const cv = document.getElementById('cv');
  const ctx = cv.getContext('2d');
  const W = () => D.width || 100, H = () => D.height || 100;

  const GROUPS = ['组1','组2','组3','组4','组5','组6','组7','组8'];
  const COLORS = {
    '组1':'#2563eb','组2':'#db2777','组3':'#ea580c','组4':'#16a34a',
    '组5':'#7c3aed','组6':'#0891b2','组7':'#ca8a04','组8':'#dc2626'
  };
  const OTHER = '#94a3b8';

  // ================= 同构预览（组1 为基准）=================
  // 只发生在这份 HTML 里：不改 PCB、不改源 JSON。
  //   组2~组6：整组替换为组1 的几何（平移对齐各自外框左边界）
  //   组7/组8：保留自己的直线，只把「两两叠放的小圆」换成组1 的长椭圆（按 X 位置对位）
  function bbOf(o) {
    if (o.points && o.points.length) {
      const xs = o.points.map(p => p[0]), ys = o.points.map(p => p[1]);
      return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    }
    return [Math.min(o.x1, o.x2), Math.min(o.y1, o.y2),
            Math.max(o.x1, o.x2), Math.max(o.y1, o.y2)];
  }
  function shiftItem(o, dx) {
    const c = JSON.parse(JSON.stringify(o));
    if (c.points) c.points = c.points.map(([x, y]) => [x + dx, y]);
    else { c.x1 += dx; c.x2 += dx; }
    return c;
  }
  const isCurve = o => !!(o.points && o.points.length >= 12);
  const SRC_OVERLAY = (D.overlay || []).map(o => JSON.parse(JSON.stringify(o)));

  function anchorX(items) {
    let m = Infinity;
    items.forEach(o => {
      if (isCurve(o)) return;
      const b = bbOf(o);
      if (b[1] > 22.6) return;            // 跳过组1 那条伸到 y≈28.2 的杂线
      m = Math.min(m, b[0]);
    });
    return isFinite(m) ? m : Math.min(...items.map(o => bbOf(o)[0]));
  };

  function buildIso() {
    const by = {};
    SRC_OVERLAY.forEach(o => { const k = o.group || ''; (by[k] = by[k] || []).push(o); });
    if (!by['组1']) return SRC_OVERLAY.slice();

    const g1 = by['组1'];
    const a1 = anchorX(g1);
    // 组1 模板：只要在组1 框内、不越到下沿杂线的部分
    const template = g1.filter(o => {
      const b = bbOf(o);
      return b[1] >= 5.9 && b[3] <= 22.6 && b[0] >= a1 - 0.6;
    });

    const out = [];
    SRC_OVERLAY.forEach(o => { if (!o.group || o.group === '组1') out.push(o); });

    ['组2', '组3', '组4', '组5', '组6'].forEach(name => {
      const items = by[name];
      if (!items) return;
      const dx = anchorX(items) - a1;
      template.forEach(o => {
        const c = shiftItem(o, dx);
        c.group = name;
        out.push(c);
      });
    });

    // 组1 的「芯窗」是一整圈：4 段半圆弧 + 4 条切线（y=6.15/9.80/18.85/22.50），
    // 少一条线就不闭合。所以搬的时候整圈一起搬，别只搬弧。
    const arcs = template.filter(isCurve);
    const cxMin = Math.min(...arcs.map(o => bbOf(o)[0]));
    const cxMax = Math.max(...arcs.map(o => bbOf(o)[2]));
    const core = template.filter(o => {
      const b = bbOf(o);
      return b[0] >= cxMin - 0.05 && b[2] <= cxMax + 0.05;
    });
    const g1CoreCx = (cxMin + cxMax) / 2;

    ['组7', '组8'].forEach(name => {
      const items = by[name];
      if (!items) return;
      const myArcs = items.filter(isCurve);
      if (!myArcs.length) { items.forEach(o => out.push(o)); return; }
      const sx0 = Math.min(...myArcs.map(o => bbOf(o)[0]));
      const sx1 = Math.max(...myArcs.map(o => bbOf(o)[2]));
      // 保留外框/内框等，丢掉「两个小圆之间」的横线（它们和新芯窗不匹配）
      items.filter(o => !isCurve(o)).forEach(o => {
        const b = bbOf(o);
        const inside = b[0] >= sx0 - 0.02 && b[2] <= sx1 + 0.02;
        if (!inside) out.push(o);
      });
      const dx = (sx0 + sx1) / 2 - g1CoreCx;
      core.forEach(o => {
        const c = shiftItem(o, dx);
        c.group = name;
        out.push(c);
      });
    });
    return out;
  }

  const ISO_OVERLAY = buildIso();
  let overlay = ISO_OVERLAY;

  const state = {
    scale: 1, ox: 0, oy: 0,
    iso: true,
    // 没有器件的板子（如磁芯/绕组工装板）默认只看组外形
    onlyGroups: ((D.component_count ?? 0) === 0),
    labels: false,
    groups: Object.fromEntries(GROUPS.map(g => [g, true])),
  };

  document.getElementById('title').textContent = D.board_name || '布局视图';
  const exported = P.exported_at ? '导出 ' + P.exported_at.replace('T',' ') : '';
  document.getElementById('subtitle').textContent =
    `${(+D.width).toFixed(2)} × ${(+D.height).toFixed(2)} mm` +
    (exported ? ' · ' + exported : '') +
    (D.board_path ? ' · ' + D.board_path.split(/[\\/]/).pop() : '');

  const info = {
    '板框': (D.outline || []).length + ' 点',
    '器件': (D.component_count ?? 0) + ' 个',
    'TopOverlay': (D.overlay_count ?? (D.overlay||[]).length) + ' 段',
    '安装孔': (D.mount_count ?? 0) + ' 个',
    '铜排/铜条': (D.busbar_count ?? 0) + ' / ' + (D.copper_bar_count ?? 0),
  };
  document.getElementById('info').innerHTML = Object.entries(info)
    .map(([k,v]) => `<b>${k}</b><span>${v}</span>`).join('');
  document.getElementById('lines').innerHTML =
    (D.lines || []).map(s => `<div>${s}</div>`).join('') +
    '<div>同构预览（默认开）：组2~组6 = 组1；组7/组8 椭圆 = 组1 —— 仅此 HTML，未改 PCB</div>';
  document.getElementById('raw').textContent =
    JSON.stringify(P, null, 1).slice(0, 60000);

  // ---- 组统计 / 开关 ----
  const groupEl = document.getElementById('groups');
  function countsOf() {
    const c = {};
    overlay.forEach(o => { if (o.group) c[o.group] = (c[o.group] || 0) + 1; });
    return c;
  }
  function renderChips() {
    groupEl.innerHTML = '';
    GROUPS.forEach(g => {
      const n = countsOf()[g] || 0;
      const el = document.createElement('span');
      el.className = 'chip' + (state.groups[g] ? ' on' : ' off');
      el.innerHTML = `<i class="dot" style="background:${COLORS[g]}"></i>${g} · ${n}`;
      el.onclick = () => { state.groups[g] = !state.groups[g]; renderChips(); draw(); };
      groupEl.appendChild(el);
    });
  }
  renderChips();

  // ---- 坐标变换（PCB y 向上，canvas y 向下）----
  function toScreen(x, y) {
    return [x * state.scale + state.ox, state.oy - y * state.scale];
  }
  function toModel(px, py) {
    return [(px - state.ox) / state.scale, (state.oy - py) / state.scale];
  }
  function resize() {
    const r = cv.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.max(1, Math.floor(r.width * dpr));
    cv.height = Math.max(1, Math.floor(r.height * dpr));
    cv.style.width = r.width + 'px';
    cv.style.height = r.height + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }
  function fit() {
    const r = cv.parentElement.getBoundingClientRect();
    const pad = 46;
    const bw = Math.max(W(), 1), bh = Math.max(H(), 1);
    state.scale = Math.min((r.width - pad * 2) / bw, (r.height - pad * 2) / bh);
    state.ox = (r.width - bw * state.scale) / 2;
    state.oy = (r.height + bh * state.scale) / 2;
    draw();
  }

  // ---- 绘制 ----
  function boxOf(o) {
    if (o.points && o.points.length) {
      const xs = o.points.map(p => p[0]), ys = o.points.map(p => p[1]);
      return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    }
    const x1 = Math.min(o.x1, o.x2), x2 = Math.max(o.x1, o.x2);
    const y1 = Math.min(o.y1, o.y2), y2 = Math.max(o.y1, o.y2);
    return [x1, y1, x2, y2];
  }
  function groupBoxes() {
    const m = {};
    overlay.forEach(o => {
      if (!o.group) return;
      const b = boxOf(o);
      const p = m[o.group];
      m[o.group] = p ? [Math.min(p[0],b[0]), Math.min(p[1],b[1]),
                        Math.max(p[2],b[2]), Math.max(p[3],b[3])] : b.slice();
    });
    return m;
  }

  function draw() {
    const r = cv.parentElement.getBoundingClientRect();
    ctx.clearRect(0, 0, r.width, r.height);

    // 网格（10 mm）
    ctx.save();
    ctx.strokeStyle = 'rgba(37,99,235,.07)';
    ctx.lineWidth = 1;
    for (let x = 0; x <= W(); x += 10) {
      const [sx] = toScreen(x, 0);
      ctx.beginPath(); ctx.moveTo(sx, 0); ctx.lineTo(sx, r.height); ctx.stroke();
    }
    for (let y = 0; y <= H(); y += 10) {
      const [, sy] = toScreen(0, y);
      ctx.beginPath(); ctx.moveTo(0, sy); ctx.lineTo(r.width, sy); ctx.stroke();
    }
    ctx.restore();

    // 板框
    const ol = D.outline || [];
    if (ol.length >= 3) {
      ctx.beginPath();
      ol.forEach(([x, y], i) => {
        const [sx, sy] = toScreen(x, y);
        i ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy);
      });
      ctx.closePath();
      ctx.fillStyle = 'rgba(255,255,255,.75)';
      ctx.fill();
      ctx.strokeStyle = '#0f172a';
      ctx.lineWidth = 1.6;
      ctx.stroke();
    }

    // 组外形底色 + 标题
    const gb = groupBoxes();
    {
      Object.entries(gb).forEach(([g, b]) => {
        if (state.groups[g] === false) return;
        const [x1, y1] = toScreen(b[0], b[3]);
        const [x2, y2] = toScreen(b[2], b[1]);
        ctx.fillStyle = COLORS[g] + '0f';
        ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
        ctx.fillStyle = COLORS[g];
        ctx.font = '600 11px "Microsoft YaHei UI",sans-serif';
        ctx.fillText(g, x1 + 2, y1 - 4);
      });
    }

    // 器件（有就画）
    if (!state.onlyGroups) {
      (D.components || []).forEach(c => {
        if (!c.bbox || c.bbox.length !== 4) return;
        const [x1, y1] = toScreen(c.bbox[0], c.bbox[3]);
        const [x2, y2] = toScreen(c.bbox[2], c.bbox[1]);
        ctx.fillStyle = (c.is_busbar ? '#7c3aed' : '#2563eb') + '22';
        ctx.strokeStyle = (c.is_busbar ? '#7c3aed' : '#2563eb') + 'aa';
        ctx.lineWidth = .8;
        ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
        ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
        if (state.labels && (x2 - x1) > 14) {
          ctx.fillStyle = '#1f2937';
          ctx.font = '9px ui-monospace,Consolas,monospace';
          ctx.fillText(c.designator || '', x1 + 1, y1 - 2);
        }
      });
    }

    // TopOverlay：分组着色，未归组灰色
    overlay.forEach(o => {
      const g = o.group || '';
      if (state.onlyGroups) {
        if (!g || state.groups[g] === false) return;
      } else if (g && state.groups[g] === false) return;
      ctx.strokeStyle = g ? COLORS[g] : OTHER;
      ctx.lineWidth = Math.max(.9, (o.width || .1) * state.scale * .9);
      ctx.beginPath();
      if (o.points && o.points.length > 1) {
        o.points.forEach(([x, y], i) => {
          const [sx, sy] = toScreen(x, y);
          i ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy);
        });
      } else if (o.x1 != null) {
        const [ax, ay] = toScreen(o.x1, o.y1);
        const [bx, by] = toScreen(o.x2, o.y2);
        ctx.moveTo(ax, ay); ctx.lineTo(bx, by);
      }
      ctx.stroke();
    });

    // 安装孔
    if (!state.onlyGroups) {
      (D.mounts || []).forEach(m => {
        const [sx, sy] = toScreen(m.x, m.y);
        const ro = Math.max(2, (m.outer || 2) * state.scale / 2);
        const ri = Math.max(1, (m.hole || 1) * state.scale / 2);
        ctx.beginPath(); ctx.arc(sx, sy, ro, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(100,116,139,.18)'; ctx.fill();
        ctx.strokeStyle = 'rgba(71,85,105,.7)'; ctx.lineWidth = .8; ctx.stroke();
        ctx.beginPath(); ctx.arc(sx, sy, ri, 0, Math.PI * 2);
        ctx.fillStyle = '#fff'; ctx.fill();
      });
      (D.busbars || []).forEach(b => {
        const [ax, ay] = toScreen(b.x1, b.y1);
        const [bx, by] = toScreen(b.x2, b.y2);
        ctx.strokeStyle = '#7c3aed'; ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      });
      (D.copper_bars || []).forEach(b => {
        const [sx, sy] = toScreen(b.x, b.y);
        ctx.fillStyle = '#6d28d9';
        ctx.font = '600 10px ui-monospace,Consolas,monospace';
        ctx.fillText(b.name || '', sx + 3, sy + 3);
      });
    }

    // 比例尺
    const mm = 20;
    const px = mm * state.scale;
    ctx.strokeStyle = '#0f172a'; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(16, r.height - 18); ctx.lineTo(16 + px, r.height - 18); ctx.stroke();
    ctx.font = '11px "Microsoft YaHei UI",sans-serif'; ctx.fillStyle = '#334155';
    ctx.fillText(mm + ' mm', 16, r.height - 24);
  }

  // ---- 交互 ----
  let dragging = false, lastX = 0, lastY = 0;
  cv.addEventListener('mousedown', e => { dragging = true; lastX = e.offsetX; lastY = e.offsetY; cv.classList.add('drag'); });
  window.addEventListener('mouseup', () => { dragging = false; cv.classList.remove('drag'); });
  cv.addEventListener('mousemove', e => {
    if (dragging) {
      state.ox += e.offsetX - lastX;
      state.oy += e.offsetY - lastY;
      lastX = e.offsetX; lastY = e.offsetY;
      draw();
    }
    const [mx, my] = toModel(e.offsetX, e.offsetY);
    let g = '';
    const gb2 = groupBoxes();
    for (const [name, b] of Object.entries(gb2)) {
      if (mx >= b[0] && mx <= b[2] && my >= b[1] && my <= b[3]) g = name;
    }
    document.getElementById('coord').textContent =
      `X ${mx.toFixed(2)} · Y ${my.toFixed(2)} mm` + (g ? ' · ' + g : '');
  });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    const [mx, my] = toModel(e.offsetX, e.offsetY);
    const k = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    state.scale = Math.min(60, Math.max(.4, state.scale * k));
    const [sx, sy] = toScreen(mx, my);
    state.ox += e.offsetX - sx;
    state.oy += e.offsetY - sy;
    draw();
  }, { passive: false });
  cv.addEventListener('dblclick', fit);
  window.addEventListener('resize', resize);

  document.getElementById('onlyGroups').classList.toggle('primary', state.onlyGroups);
  const isoBtn = document.getElementById('iso');
  isoBtn.classList.toggle('primary', state.iso);
  isoBtn.onclick = () => {
    state.iso = !state.iso;
    overlay = state.iso ? ISO_OVERLAY : SRC_OVERLAY;
    isoBtn.classList.toggle('primary', state.iso);
    renderChips();
    draw();
  };

  document.getElementById('saveJson').onclick = () => {
    const counts = countsOf();
    const payload = {
      format: 'altium-layout-v1',
      exported_at: new Date().toISOString().slice(0, 19),
      note: '同构预览：组2~组6 整组取组1；组7/组8 椭圆取组1。仅 HTML 端变换，未改 PCB。',
      data: Object.assign({}, D, {
        overlay, overlay_count: overlay.length, group_counts: counts,
        lines: (D.lines || []).concat(['同构预览：组2~组6 ← 组1，组7/组8 椭圆 ← 组1（HTML 变换）'])
      }),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (D.board_name || 'layout').replace(/[^\w\-]+/g, '_') + '.iso.json';
    a.click();
  };

  document.getElementById('fit').onclick = fit;
  document.getElementById('onlyGroups').onclick = () => {
    state.onlyGroups = !state.onlyGroups;
    document.getElementById('onlyGroups').classList.toggle('primary', state.onlyGroups);
    draw();
  };
  document.getElementById('showAll').onclick = () => {
    state.onlyGroups = false;
    document.getElementById('onlyGroups').classList.remove('primary');
    Object.keys(state.groups).forEach(g => state.groups[g] = true);
    renderChips(); draw();
  };
  document.getElementById('labels').onclick = () => {
    state.labels = !state.labels;
    document.getElementById('labels').classList.toggle('primary', state.labels);
    draw();
  };

  resize(); fit();
})();
</script>
</body>
</html>
"""


def build(json_path: str, out_path: str = "", embed: bool = True) -> str:
    with open(json_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    data = payload.get("data") or payload
    title = data.get("board_name") or os.path.basename(json_path)

    if embed:
        blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
        html = TEMPLATE.replace("__DATA__", blob)
    else:
        html = TEMPLATE.replace("__DATA__", "null")
        html = html.replace(
            "const P = JSON.parse(document.getElementById('payload').textContent);",
            "const P = await (await fetch(%s)).json();"
            % json.dumps(os.path.basename(json_path)))

    html = html.replace("__TITLE__", f"{title} · 布局视图")

    if not out_path:
        base = os.path.splitext(json_path)[0]
        out_path = base + ".view.html"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description="altium-layout JSON → 独立 HTML 视图")
    ap.add_argument("json", help="altium-layout-v1 JSON 路径")
    ap.add_argument("-o", "--out", default="", help="输出 html（默认 <json>.view.html）")
    ap.add_argument("--no-embed", action="store_true", help="不内嵌 JSON（同目录 fetch）")
    args = ap.parse_args()

    if not os.path.isfile(args.json):
        print("找不到 JSON：%s" % args.json)
        return 2
    out = build(args.json, args.out, embed=not args.no_embed)
    size = os.path.getsize(out)
    print("已生成：%s（%.1f KB）" % (out, size / 1024.0))
    head = open(out, "r", encoding="utf-8", errors="replace").read(200)
    print("头 80 字：%s" % head[:80].replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
