/* AI 文案中心 · V13 网页版前端（与 cw_webui.py 对接） */
const $ = (id) => document.getElementById(id);
const W = () => window.pywebview.api;

let APP = null;

const S = {
  page: 'library',
  stats: null,
  secure: true,
  presets: {},
  filterOptions: {},
  generateOptions: {},
  complianceTip: '',
  goldenTip: '',

  filters: { kw: '', project: '', copy_type: '', mechanism: '', hot: '', scope: '', brand: '', industry: '', fav: false },
  lib: { rows: [], total: 0 },

  gen: {
    project: '', scope: '', use_ref: true, ref_count: '5',
    product: '', copy_type: '', mechanism: '', platform: '', count: '3',
    requirement: '', deal: '', dealTip: '', compliance: true, golden: false, golden_count: '5',
    mode: 'structure_rhythm',
    template_id: '',
    lock_id: null, lock_title: '',
    results: [], checks: [], notice: '', info: '', footer: '', output: '', running: false,
  },

  an: { input: '', product: '', copy_type: '', scope: '自家', autofix: true, results: [], hint: '', running: false },

  pm: { rows: [], current: null, draft: null },
  pd: { rows: [], current: null, draft: {} },
  cmp: null,
  golden: { rows: [], total: 0, enabled: 0, min_copy: '2', min_len: '5', limit: '100', scanning: false },
  his: { rows: [], selected: null, detail: null },
  set: null,

  /* 纯界面状态（不落盘）：筛选区是否展开、金句勾选集合 */
  ui: { filterMore: false, goldenSel: [] },
};

let THEME = 'dark';
let _dlgCancel = null;

const ICON_SUN = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const ICON_MOON = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';

/* 仿写强度三种模式的悬浮说明 */
const MODE_TIPS = {
  structure_only: '只借用参考文案的段落骨架（开头 / 铺垫 / 卖点 / 收尾的顺序），句子和说法全部重写',
  structure_rhythm: '除了段落骨架，还照搬参考文案的句子长短、停顿节奏，读起来最像原片的口播',
  structure_logic: '骨架 + 表达逻辑都学：为什么先抛痛点再接卖点、怎么转折，改写幅度最小、最容易被说抄袭',
};

/* ================= 工具 ================= */
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}
function short(text, n = 90) {
  const s = String(text || '').replace(/\n/g, ' ').trim();
  return s.length <= n ? s : s.slice(0, n - 1) + '…';
}
function opts(list, cur, blankLabel) {
  const arr = Array.isArray(list) ? list : [];
  const hasBlank = arr.includes('');
  const items = arr.map((v) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(v === '' ? (blankLabel || '（不限）') : v)}</option>`).join('');
  if (!hasBlank && blankLabel && !arr.includes(cur)) {
    return `<option value="" selected>${esc(blankLabel)}</option>` + items;
  }
  return items;
}
function numOpts(list, cur) {
  return (list || []).map((v) => `<option value="${v}" ${String(v) === String(cur) ? 'selected' : ''}>${v}</option>`).join('');
}
function nowHm() {
  const d = new Date();
  const p = (x) => String(x).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* ================= 皮肤 / 轻提示 ================= */
function applyTheme(t) {
  THEME = t === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = THEME;
  try { localStorage.setItem('xf_theme', THEME); } catch (e) {}
  const icon = $('theme-icon'), btn = $('btn-theme');
  if (icon) icon.innerHTML = THEME === 'light' ? ICON_MOON : ICON_SUN;
  if (btn) btn.setAttribute('data-tip', THEME === 'light' ? '当前：亮色皮肤，点击切回暗色' : '当前：暗色皮肤，点击切到亮色');
}
async function toggleTheme() {
  const next = THEME === 'light' ? 'dark' : 'light';
  applyTheme(next);
  try { await W().set_theme(next); } catch (e) {}
  toast(next === 'light' ? '已切换到亮色皮肤' : '已切换到暗色皮肤');
}

// 两个窗口共用 config.json，低频读一下，另一边换了皮肤就跟着换
function startThemeSync() {
  setInterval(async () => {
    try {
      const t = await W().get_theme();
      if (t && t !== THEME) applyTheme(t);
    } catch (e) {}
  }, 800);
}

/* 成功类小提示走轻提示，不再弹窗打断 */
function toast(msg, kind) {
  const box = $('toast-box');
  if (!box) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind === 'warn' ? ' warn' : kind === 'err' ? ' err' : '');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => { el.classList.add('fade'); setTimeout(() => el.remove(), 300); }, 2400);
}

/* ================= 悬浮说明 ================= */
function initTooltip() {
  const tip = $('tip');
  const hide = () => tip.classList.add('hidden');
  document.addEventListener('mouseover', (e) => {
    const t = e.target.closest ? e.target.closest('[data-tip]') : null;
    if (!t) { hide(); return; }
    const text = t.getAttribute('data-tip');
    if (!text) { hide(); return; }
    tip.textContent = text;
    tip.classList.remove('hidden');
    const r = t.getBoundingClientRect();
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let x = r.left, y = r.bottom + 8;
    if (x + tw > window.innerWidth - 8) x = window.innerWidth - tw - 8;
    if (x < 8) x = 8;
    if (y + th > window.innerHeight - 8) y = r.top - th - 8;
    if (y < 8) y = 8;
    tip.style.left = x + 'px';
    tip.style.top = y + 'px';
  });
  document.addEventListener('mousedown', hide);
  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
}

/* ================= 原生模态弹窗 ================= */
function initNativeDialog(dlg) {
  if (!dlg || dlg.__inited) return;
  dlg.__inited = true;
  dlg.addEventListener('close', () => {
    if (_dlgCancel) { const f = _dlgCancel; _dlgCancel = null; try { f(); } catch (e) {} }
  });
  if (!('closedBy' in HTMLDialogElement.prototype)) {
    const outside = (e) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    dlg.addEventListener('pointerdown', (e) => { pressedOutside = outside(e); });
    dlg.addEventListener('pointerup', (e) => { if (pressedOutside && outside(e) && dlg.open) dlg.close(); });
  }
}

function openDialog(title, html, level = 'info', wide = false) {
  if (_dlgCancel) { const f = _dlgCancel; _dlgCancel = null; try { f(); } catch (e) {} }
  const dlg = $('dialog');
  const body = $('dialog-body');
  initNativeDialog(dlg);
  $('dialog-title').textContent = title || '提示';
  body.innerHTML = html;
  dlg.classList.toggle('wide', !!wide);
  dlg.dataset.level = level;
  body.scrollTop = 0;
  if (!dlg.open) {
    if (typeof dlg.showModal === 'function') dlg.showModal();
    else dlg.setAttribute('open', '');
  }
  requestAnimationFrame(() => {
    body.scrollTop = 0;
    const focusEl = body.querySelector('[autofocus], input:not([type="hidden"]):not(:disabled), select:not(:disabled), textarea:not(:disabled)');
    if (focusEl) focusEl.focus();
    else if ($('dialog-close')) $('dialog-close').focus();
  });
}

function closeDialog() {
  const dlg = $('dialog');
  if (dlg && dlg.open) {
    if (typeof dlg.close === 'function') dlg.close();
    else dlg.removeAttribute('open');
  } else if (_dlgCancel) {
    const f = _dlgCancel; _dlgCancel = null; try { f(); } catch (e) {}
  }
}

function alertMsg(title, html, level = 'info') {
  openDialog(title, `<div>${html || ''}</div><div class="dlg-actions"><button type="button" id="al-ok" class="primary" autofocus>知道了</button></div>`, level);
  $('al-ok').onclick = closeDialog;
}

function confirmAsync(title, html, okText = '确定', danger = false) {
  return new Promise((resolve) => {
    openDialog(title, `<div>${html || ''}</div>
      <div class="dlg-actions">
        <button type="button" id="cf-no" ${danger ? 'autofocus' : ''}>取消</button>
        <button type="button" id="cf-yes" class="${danger ? 'danger' : 'primary'}" ${danger ? '' : 'autofocus'}>${esc(okText)}</button>
      </div>`, danger ? 'warning' : 'info');
    $('cf-no').onclick = () => { _dlgCancel = null; closeDialog(); resolve(false); };
    $('cf-yes').onclick = () => { _dlgCancel = null; closeDialog(); resolve(true); };
    _dlgCancel = () => resolve(false);
  });
}

/* ================= 事件（Python 推过来） ================= */
window.__cwEvents = function (events) {
  for (const ev of events) {
    const h = handlers[ev.kind];
    if (h) { try { h(ev.data || {}); } catch (e) { console.error('event', ev.kind, e); } }
  }
};

const handlers = {
  generate_done: (d) => handleGenerateDone(d),
  analyze_done: (d) => handleAnalyzeDone(d),
  batch_done: (d) => handleBatchDone(d),
  reanalyze_done: (d) => handleReanalyzeDone(d),
  golden_done: (d) => handleGoldenDone(d),
  test_done: (d) => handleTestDone(d),
  log: (m) => console.log('[py]', m),
};

/* ================= 初始化 ================= */
window.addEventListener('pywebviewready', init);

async function init() {
  try {
    const data = await W().get_init();
    APP = data;
    S.stats = data.stats;
    S.secure = data.secure;
    S.presets = data.presets || {};
    S.filterOptions = data.filter_options || {};
    S.generateOptions = data.generate_options || {};
    S.complianceTip = data.compliance_tip || '';
    S.goldenTip = data.golden_tip || '';
    document.title = `AI 文案中心 ${data.app.version}`;
    applyTheme(data.theme || document.documentElement.dataset.theme || 'dark');
    if ($('side-ver')) $('side-ver').textContent = '版本 ' + data.app.version;

    initTooltip();
    renderNav();
    updateStatsUi();
    bindShell();
    await switchPage('library');

    await W().frontend_ready();
    window.__inited = true;
    startThemeSync();
  } catch (e) {
    console.error(e);
  }
}

function renderNav() {
  const box = $('nav');
  box.innerHTML = (APP.nav || []).map(([k, label]) =>
    `<button type="button" class="nav-item" data-key="${k}">${esc(label)}</button>`).join('');
  box.querySelectorAll('.nav-item').forEach((b) => {
    b.onclick = () => switchPage(b.dataset.key);
  });
  highlightNav();
}
function highlightNav() {
  document.querySelectorAll('.nav-item').forEach((b) => {
    const active = b.dataset.key === S.page;
    b.classList.toggle('active', active);
    if (active) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
}
function updateStatsUi() {
  const s = S.stats || {};
  const mode = S.secure ? 'DPAPI 加密' : '降级存储';
  $('side-stats').innerHTML = `<div class="st-grid">
    <div class="st-cell"><span class="sk">文案总数</span><span class="sv">${s.total ?? 0}</span></div>
    <div class="st-cell"><span class="sk">已拆解</span><span class="sv">${s.analyzed ?? 0}</span></div>
    <div class="st-cell"><span class="sk">被引用</span><span class="sv">${s.referenced ?? 0}</span></div>
    <div class="st-cell"><span class="sk">密钥安全</span><span class="sv ${S.secure ? 'ok' : 'warn'}">${esc(mode)}</span></div>
  </div>`;
}
async function refreshStats() {
  try {
    const r = await W().get_stats();
    if (r) {
      S.stats = r.stats || S.stats;
      S.secure = !!r.secure;
      updateStatsUi();
    }
  } catch (e) { console.error(e); }
}

function closeCardMenus(returnFocus) {
  document.querySelectorAll('.cc-menu:not(.hidden)').forEach((m) => {
    m.classList.add('hidden');
    const trigger = m.previousElementSibling;
    if (trigger && trigger.classList.contains('cc-more-btn')) {
      trigger.setAttribute('aria-expanded', 'false');
      if (returnFocus) trigger.focus();
    }
  });
}

function bindShell() {
  initNativeDialog($('dialog'));
  $('dialog-close').onclick = closeDialog;
  $('btn-theme').onclick = toggleTheme;
  $('btn-refresh-stats').onclick = refreshStats;
  $('btn-close-cw').onclick = async () => {
    try { await W().close_window(); } catch (e) {}
  };
  /* 点别处或按 Escape 关掉卡片上的「⋯」菜单 */
  document.addEventListener('click', (e) => {
    if (e.target.closest && e.target.closest('.cc-more-wrap')) return;
    closeCardMenus(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && document.querySelector('.cc-menu:not(.hidden)')) {
      closeCardMenus(true);
    }
  });
}

/* 切换页面：先 load 数据再渲染 */
async function switchPage(key) {
  S.page = key;
  highlightNav();
  const P = PAGES[key];
  try {
    if (P && P.load) await P.load();
  } catch (e) {
    console.error('load', key, e);
  }
  if (S.page !== key) return;
  render();
  if (P && P.after) { try { P.after(); } catch (e) { console.error('after', key, e); } }
}

function render() {
  const P = PAGES[S.page];
  if (!P) return;
  const main = $('content');
  const keepScroll = main.scrollTop;
  main.innerHTML = P.html();
  try { P.bind(); } catch (e) { console.error('bind', S.page, e); }
  main.scrollTop = keepScroll;
}

/* ================= 页面 1：文案库 ================= */
const EDIT_SPEC = [
  ['项目', 'project', 'combo'], ['文案类型', 'copy_type', 'combo'], ['核心机制', 'mechanism', 'combo'],
  ['平台', 'platform', 'combo'], ['归属', 'scope', 'combo'], ['品牌', 'brand', 'combo'],
  ['行业', 'industry', 'combo'], ['风格', 'style', 'entry'], ['钩子', 'hook', 'entry'],
  ['标签', 'tags', 'entry'], ['卖点', 'selling_points', 'entry'], ['目标人群', 'target_audience', 'entry'],
  ['情绪曲线', 'emotion_curve', 'entry'], ['行动号召', 'cta', 'entry'], ['来源', 'source', 'entry'],
];

function fieldOptionsFor(key) {
  if (key === 'platform') return S.presets.platform || [];
  if (key === 'copy_type' || key === 'mechanism') {
    const o = S.generateOptions || {};
    if (o[key] && o[key].length) return o[key].filter((v) => v !== '');
  }
  const fo = S.filterOptions || {};
  const list = (fo[key] || []).filter((v) => v !== '');
  if (list.length) return list;
  return (S.presets[key] || []).filter((v) => v !== '');
}

const Pages_library = {
  async load() {
    S.filterOptions = (await W().filter_options()) || {};
    S.lib = (await W().library_list(S.filters)) || { rows: [], total: 0 };
  },
  html() {
    const f = S.filters, fo = S.filterOptions || {};
    const hotList = ['', ...((APP.hot_levels || []).map((x) => x[0]))];
    const hotOpts = hotList.map((v) => `<option value="${esc(v)}" ${v === f.hot ? 'selected' : ''}>${esc(v || '（不限）')}</option>`).join('');
    const more = !!S.ui.filterMore;
    return `
    <div class="page">
      <div class="pg-head">
        <h1>文案库</h1>
        <div class="pg-actions">
          <button type="button" id="lib-reset" data-tip="清空所有筛选条件，显示全部文案">全部</button>
          <button type="button" id="lib-new" class="primary" data-tip="手动新增一条文案；正文必填，其它字段可选">新增文案</button>
        </div>
      </div>
      <search class="filter-card" aria-label="文案库筛选">
        <div class="filter-row">
          <input id="lib-kw" type="search" aria-label="搜索文案正文关键词" placeholder="搜索正文关键词（回车搜索）" value="${esc(f.kw)}">
          <button type="button" id="lib-search">搜索</button>
          <label for="lib-project">项目</label><select id="lib-project">${opts(fo.project || [''], f.project)}</select>
          <label for="lib-type">类型</label><select id="lib-type">${opts(fo.copy_type || [''], f.copy_type)}</select>
          <button type="button" class="filter-toggle" id="lib-more-toggle" aria-expanded="${more}" aria-controls="lib-more">${more ? '收起筛选 ▴' : '更多筛选 ▾'}</button>
          <span class="count" id="lib-count"></span>
        </div>
        <div class="filter-more-row ${more ? '' : 'hidden'}" id="lib-more">
          <label for="lib-mech">机制</label><select id="lib-mech">${opts(fo.mechanism || [''], f.mechanism)}</select>
          <label for="lib-hot">等级</label><select id="lib-hot">${hotOpts}</select>
          <label for="lib-scope">归属</label><select id="lib-scope">${opts(fo.scope || [''], f.scope)}</select>
          <label for="lib-brand">品牌</label><select id="lib-brand">${opts(fo.brand || [''], f.brand)}</select>
          <label for="lib-industry">行业</label><select id="lib-industry">${opts(fo.industry || [''], f.industry)}</select>
          <label class="check"><input type="checkbox" id="lib-fav" ${f.fav ? 'checked' : ''}><span>只看收藏</span></label>
        </div>
      </search>
      <div class="list" id="lib-list"></div>
    </div>`;
  },
  bind() {
    const f = S.filters;
    const reload = async () => {
      S.lib = (await W().library_list(S.filters)) || { rows: [], total: 0 };
      updateLibList();
    };
    $('lib-kw').oninput = (e) => { S.filters.kw = e.target.value; };
    $('lib-kw').onkeydown = (e) => { if (e.key === 'Enter' && !e.isComposing) reload(); };
    $('lib-search').onclick = reload;
    const bindSel = (id, key) => {
      const el = $(id); if (!el) return;
      el.onchange = () => { S.filters[key] = el.value; reload(); };
    };
    bindSel('lib-project', 'project'); bindSel('lib-type', 'copy_type');
    bindSel('lib-mech', 'mechanism'); bindSel('lib-hot', 'hot');
    bindSel('lib-scope', 'scope'); bindSel('lib-brand', 'brand');
    bindSel('lib-industry', 'industry');
    $('lib-fav').onchange = (e) => { S.filters.fav = e.target.checked; reload(); };
    $('lib-reset').onclick = () => {
      S.filters = { kw: '', project: '', copy_type: '', mechanism: '', hot: '', scope: '', brand: '', industry: '', fav: false };
      render();
      (async () => { S.lib = (await W().library_list(S.filters)) || { rows: [], total: 0 }; updateLibList(); })();
    };
    $('lib-new').onclick = () => openCopyEditor(null);
    $('lib-more-toggle').onclick = () => {
      S.ui.filterMore = !S.ui.filterMore;
      $('lib-more').classList.toggle('hidden', !S.ui.filterMore);
      $('lib-more-toggle').setAttribute('aria-expanded', String(S.ui.filterMore));
      $('lib-more-toggle').textContent = S.ui.filterMore ? '收起筛选 ▴' : '更多筛选 ▾';
    };

    $('lib-list').onclick = async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'more') {
        const menu = btn.closest('.cc-more-wrap').querySelector('.cc-menu');
        const willOpen = menu.classList.contains('hidden');
        closeCardMenus(false);
        if (willOpen) {
          menu.classList.remove('hidden');
          btn.setAttribute('aria-expanded', 'true');
          const firstItem = menu.querySelector('button');
          if (firstItem) firstItem.focus();
        }
        return;
      }
      closeCardMenus(false);
      const id = Number(btn.dataset.id);
      if (act === 'view') openCopyView(id);
      else if (act === 'edit') openCopyEditor(id);
      else if (act === 'fav') {
        await W().toggle_favorite(id);
        await Pages_library.load(); updateLibList(); refreshStats();
      } else if (act === 'rewrite') await rewriteCopy(id);
      else if (act === 'replace') await rewriteCopy(id, 'replace');
      else if (act === 'polish') await rewriteCopy(id, 'polish');
      else if (act === 'reanalyze') await reanalyzeCopy(id);
      else if (act === 'del') {
        const yes = await confirmAsync('确认删除', '删除后不可恢复，确定删除这条文案？', '删除', true);
        if (!yes) return;
        await W().delete_copy(id);
        await Pages_library.load(); updateLibList(); refreshStats();
      }
    };
    updateLibList();
  },
};

function updateLibList() {
  const box = $('lib-list');
  if (!box) return;
  const d = S.lib || { rows: [], total: 0 };
  if ($('lib-count')) $('lib-count').textContent = `共 ${d.total} 条` + (d.total > 200 ? '（显示前 200）' : '');
  if (!d.rows.length) {
    box.innerHTML = `<div class="empty-state"><b>还没有符合条件的文案</b>点右上角「新增文案」手动录入，或去「AI 入库」粘贴爆款自动拆解。${S.filters.kw || Object.values(S.filters).some((v) => v && v !== S.filters.kw) ? '<br>当前有筛选条件，可点「全部」清空后再看。' : ''}</div>`;
    return;
  }
  box.innerHTML = d.rows.map(copyCardHtml).join('');
}

function copyCardHtml(r) {
  const hot = Number(r.rating || 0);
  const parts = [];
  if (r.scope && r.scope !== '自家') parts.push(r.scope);
  ['project', 'mechanism', 'copy_type'].forEach((k) => { if (r[k]) parts.push(r[k]); });
  let meta = parts.join('｜') || '未分类';
  const extra = [r.brand, r.industry].filter(Boolean).join('、');
  if (extra) meta += `（${extra}）`;
  const badges = [];
  if (hot > 0 && (APP.hot_labels || {})[hot]) {
    badges.push(`<span class="badge hot">${esc(APP.hot_labels[hot])}</span>`);
  }
  if (r.is_favorite) badges.push('<span class="badge fav">收藏</span>');
  if (r.use_count) badges.push(`<span class="badge mut">引用 ${r.use_count} 次</span>`);
  return `<article class="copy-card">
    <div class="cc-top">
      <span class="meta">${esc(meta)}</span>${badges.join('')}
      <span class="date">${esc((r.created_at || '').slice(0, 16))}</span>
    </div>
    <div class="cc-body">${esc(short(r.content, 120))}</div>
    ${r.structure ? `<div class="cc-line">结构：${esc(short(r.structure, 110))}</div>` : ''}
    ${r.tags ? `<div class="cc-line tags">标签：${esc(short(r.tags, 90))}</div>` : ''}
    <div class="cc-ops">
      <button type="button" class="small" data-act="view" data-id="${r.id}">查看</button>
      <button type="button" class="small soft" data-act="rewrite" data-id="${r.id}" data-tip="跳到 AI 创作页，参考锁定为这一条（常规仿写）">仿写这条</button>
      <button type="button" class="small soft" data-act="replace" data-id="${r.id}" data-tip="换品复写：保留这条原文案的结构与主体内容，只替换产品名 / 配料 / 卖点 / 机制">换品仿写</button>
      <div class="cc-more-wrap">
        <button type="button" class="small ghost cc-more-btn" data-act="more" aria-label="更多操作" aria-haspopup="menu" aria-expanded="false" data-tip="去 AI 味润色 / 编辑 / 收藏 / AI 重新拆解 / 删除">⋯</button>
        <div class="cc-menu hidden" role="menu">
          <button type="button" role="menuitem" data-act="polish" data-id="${r.id}" data-tip="只改表达不改事实，去掉 AI 腔和书面腔">去 AI 味润色</button>
          <button type="button" role="menuitem" data-act="edit" data-id="${r.id}">编辑</button>
          <button type="button" role="menuitem" data-act="fav" data-id="${r.id}">${r.is_favorite ? '取消收藏' : '收藏'}</button>
          <button type="button" role="menuitem" data-act="reanalyze" data-id="${r.id}" data-tip="调用 AI 重新拆解这条文案的结构化字段">AI 重新拆解</button>
          <div class="sep" role="separator"></div>
          <button type="button" role="menuitem" class="danger" data-act="del" data-id="${r.id}">删除</button>
        </div>
      </div>
    </div>
  </article>`;
}

function copyDetailText(row) {
  const lines = [row.content || '', '', '─'.repeat(40)];
  const fields = [
    ['项目', 'project'], ['品牌', 'brand'], ['行业', 'industry'], ['平台', 'platform'],
    ['文案类型', 'copy_type'], ['核心机制', 'mechanism'], ['风格', 'style'], ['钩子', 'hook'],
    ['结构', 'structure'], ['卖点', 'selling_points'], ['目标人群', 'target_audience'],
    ['情绪曲线', 'emotion_curve'], ['行动号召', 'cta'], ['标签', 'tags'], ['来源', 'source'],
  ];
  for (const [label, key] of fields) {
    if (row[key]) lines.push(`${label}：${row[key]}`);
  }
  const hot = Number(row.rating || 0);
  lines.push(`爆款标签：${(APP.hot_labels || {})[hot] || '普通'}`);
  if (row.scope) lines.push(`归属：${row.scope}`);
  lines.push(`被引用：${row.use_count || 0} 次`);
  lines.push(`创建：${row.created_at || ''}`);
  return lines.join('\n');
}

async function openCopyView(cid) {
  const row = await W().get_copy(cid);
  if (!row || !row.id) return alertMsg('提示', '文案不存在', 'warning');
  const text = copyDetailText(row);
  const html = `<pre class="detail-pre" id="vw-pre">${esc(text)}</pre>
    <div class="dlg-actions">
      <button type="button" id="vw-copy">复制正文</button>
      <button type="button" id="vw-replace" data-tip="保留结构与主体内容，只替换产品名 / 配料 / 卖点 / 机制">换品仿写</button>
      <button type="button" id="vw-polish" data-tip="只改表达不改事实，去掉 AI 腔">去 AI 味润色</button>
      <button type="button" id="vw-close" class="primary" autofocus>关闭</button>
    </div>`;
  openDialog('文案详情', html, 'info', true);
  $('vw-close').onclick = closeDialog;
  $('vw-replace').onclick = () => { closeDialog(); rewriteCopy(cid, 'replace'); };
  $('vw-polish').onclick = () => { closeDialog(); rewriteCopy(cid, 'polish'); };
  $('vw-copy').onclick = async () => {
    const r = await W().copy_text(row.content || '');
    if (r && r.ok) toast('正文已复制到剪贴板');
    else alertMsg('复制失败', esc(r ? r.msg : ''), 'error');
  };
}

async function openCopyEditor(cid) {
  const row = cid ? (await W().get_copy(cid)) : {};
  if (cid && (!row || !row.id)) return alertMsg('提示', '文案不存在', 'warning');

  const datalists = [];
  const fieldsHtml = EDIT_SPEC.map(([label, key, kind]) => {
    const val = row[key] || '';
    if (kind === 'combo') {
      const list = fieldOptionsFor(key);
      const dlId = `dl_${key}`;
      datalists.push(`<datalist id="${dlId}">${list.map((v) => `<option value="${esc(v)}"></option>`).join('')}</datalist>`);
      return `<div class="field"><label for="ed-${key}">${esc(label)}</label><input type="text" id="ed-${key}" list="${dlId}" value="${esc(val)}" autocomplete="off"></div>`;
    }
    return `<div class="field"><label for="ed-${key}">${esc(label)}</label><input type="text" id="ed-${key}" value="${esc(val)}"></div>`;
  }).join('');

  const hot = Number(row.rating || 0);
  const ratingOpts = ['普通', '小爆', '大爆'].map((label, i) =>
    `<option value="${i}" ${i === hot ? 'selected' : ''}>${label}</option>`).join('');
  const scopeDefault = row.scope || (cid ? '' : '自家');

  const html = `
    <div class="ed-note">下拉框可直接输入新值，项目 / 产品 / 机制会自动记住，下次出现在候选里</div>
    <label for="ed-content">文案正文<span aria-hidden="true"> *</span></label>
    <textarea id="ed-content" rows="6" required aria-describedby="ed-content-err">${esc(row.content || '')}</textarea>
    <div id="ed-content-err" class="field-err hidden" role="alert"></div>
    <div class="ed-grid">${fieldsHtml}</div>
    ${datalists.join('')}
    <label for="ed-structure">结构（用 → 连接，这是 AI 仿写时最重要的字段）</label>
    <textarea id="ed-structure" rows="2">${esc(row.structure || '')}</textarea>
    <div class="ed-bar">
      <label for="ed-rating">爆款等级</label><select id="ed-rating">${ratingOpts}</select>
      <label class="check"><input type="checkbox" id="ed-fav" ${row.is_favorite ? 'checked' : ''}><span>收藏</span></label>
      <span class="grow"></span>
      <button type="button" id="ed-cancel">取消</button>
      <button type="button" id="ed-save" class="primary">保存</button>
    </div>`;
  openDialog(cid ? '编辑文案' : '新增文案', html, 'info', true);
  if (!cid) {
    const sc = $('ed-scope');
    if (sc && !sc.value) sc.value = scopeDefault;
  }
  const contentEl = $('ed-content');
  const contentErr = $('ed-content-err');
  if (contentEl) {
    contentEl.addEventListener('input', () => {
      if (contentEl.value.trim()) {
        contentEl.removeAttribute('aria-invalid');
        if (contentErr) { contentErr.textContent = ''; contentErr.classList.add('hidden'); }
      }
    });
  }
  $('ed-cancel').onclick = closeDialog;
  $('ed-save').onclick = async () => {
    const content = $('ed-content').value.trim();
    if (!content) {
      if (contentEl) { contentEl.setAttribute('aria-invalid', 'true'); contentEl.focus(); }
      if (contentErr) { contentErr.textContent = '文案正文不能为空，请先填写内容'; contentErr.classList.remove('hidden'); }
      return;
    }
    const data = { content, structure: $('ed-structure').value.trim() };
    for (const [, key] of EDIT_SPEC) {
      const el = $('ed-' + key);
      data[key] = el ? el.value.trim() : '';
    }
    data.rating = Number($('ed-rating').value) || 0;
    data.is_favorite = $('ed-fav').checked ? 1 : 0;

    const dup = await W().check_dup(content, cid || null);
    let go = true;
    if (dup && dup.level === 'exact') {
      const title = dup.title || short(dup.content_preview || '', 16);
      go = await confirmAsync('疑似重复',
        `库里已有完全相同的文案：<br><br>《${esc(title)}》（#${dup.id}）<br><br>仍要保存这一条吗？`, '仍要保存');
    } else if (dup && dup.level === 'fuzzy') {
      const title = dup.title || short(dup.content_preview || '', 16);
      const pct = Math.round((dup.similarity || 0) * 100);
      go = await confirmAsync('文案高度相似',
        `这条文案与库里《${esc(title)}》（#${dup.id}）相似度 ${pct}%：<br><br>已有：${esc(dup.content_preview || '')}<br>本次：${esc(short(content, 40))}<br><br>仍要保存吗？`, '仍要保存');
    }
    if (!go) return;

    const res = await W().save_copy(cid, data);
    if (!res || !res.ok) return alertMsg('保存失败', esc(res ? res.msg : '未知错误'), 'error');
    closeDialog();
    await refreshStats();
    await switchPage('library');
    toast(`文案已${cid ? '更新' : '新增'}到文案库`);
  };
}

function findTemplateId(keyword) {
  const ps = (S.generateOptions && S.generateOptions.prompts) || [];
  const hit = ps.find((x) => (x.name || '').includes(keyword));
  return hit ? String(hit.id) : '';
}

async function rewriteCopy(cid, kind) {
  const row = await W().get_copy(cid);
  if (!row || !row.id) return;
  const g = S.gen;
  // 确保模板列表已加载（例如刚打开文案中心就直接点按钮）
  if (!(S.generateOptions && S.generateOptions.prompts && S.generateOptions.prompts.length)) {
    await Pages_generate.load();
  }
  g.lock_id = cid;
  g.lock_title = (row.title || '').trim() || (row.content || '').trim().slice(0, 16);
  g.use_ref = true;
  if (kind === 'replace') {
    // 换品复刻：输出产品 / 本期机制要用户自己选、自己填，不沿用原文案的产品
    g.template_id = findTemplateId('换品复刻');
    g.count = '1';
    g.requirement = '按原案逐段复刻，只替换产品信息（配料、卖点、机制、对标物），保持段落顺序与字数对齐';
    if (row.copy_type) g.copy_type = row.copy_type;
  } else if (kind === 'polish') {
    g.template_id = findTemplateId('去 AI 味润色');
    g.count = '1';
    g.requirement = '';
  } else {
    g.template_id = '';
    if (row.project) { g.project = row.project; g.product = row.project; }
    if (row.copy_type) g.copy_type = row.copy_type;
    if (row.mechanism) g.mechanism = row.mechanism;
    if (row.scope) g.scope = row.scope;
  }
  await switchPage('generate');
  const req = $('gen-req'); if (req && kind !== 'polish') req.focus();
}

async function reanalyzeCopy(cid) {
  const res = await W().reanalyze_copy(cid);
  if (!res || !res.ok) {
    if (res && res.goto === 'settings') {
      alertMsg('AI 未配置', esc(res.msg), 'warning');
      switchPage('settings');
      return;
    }
    return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
  }
  // 等待 reanalyze_done 事件
}
function handleReanalyzeDone(d) {
  if (!d || !d.ok) return alertMsg('拆解失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
  toast('已重新拆解，结构化字段已更新');
  refreshStats();
  if (S.page === 'library') switchPage('library');
}

/* ================= 页面 2：AI 创作 ================= */
function buildGenOutput() {
  const g = S.gen;
  const parts = [];
  if (g.notice) parts.push(g.notice + '\n\n');
  const items = g.results || [];
  for (let i = 0; i < items.length; i++) {
    parts.push(`【文案 ${i + 1}】\n${items[i]}\n`);
    for (const c of (g.checks || [])) {
      if (Number(c.index) !== i + 1) continue;
      for (const h of (c.hits || [])) {
        const sug = h.suggest ? `  建议改成：${h.suggest}` : '';
        parts.push(`  [${h.level_label || ''}·${h.category || ''}] “${h.word}”  上下文：${h.context || ''}\n${sug}\n`);
      }
      for (const tp of (c.typos || [])) {
        parts.push(`  [疑似错别字] ${tp.wrong} → ${tp.right}  上下文：${tp.context || ''}\n`);
      }
    }
    parts.push('\n' + '─'.repeat(46) + '\n\n');
  }
  if (g.footer) parts.push(g.footer);
  return parts.join('');
}

const Pages_generate = {
  async load() {
    S.generateOptions = (await W().generate_options()) || S.generateOptions;
  },
  html() {
    const g = S.gen, o = S.generateOptions || {}, ml = (APP && APP.mode_labels) || {};
    const tpls = o.prompts || [];
    const curTpl = tpls.find((t) => String(t.id) === String(g.template_id))
      || tpls.find((t) => t.is_default) || tpls[0] || null;
    const curTplName = curTpl ? curTpl.name : '';
    const isReplace = curTplName.includes('换品复刻');
    const isPolish = curTplName.includes('去 AI 味');
    const isFixedTpl = isReplace || isPolish;
    const tplSelect = tpls.length ? `
      <div class="section-title first">创作模板</div>
      <select id="gen-template" aria-label="创作模板" data-tip="换品复刻 / 去 AI 味润色 各有专用内置提示词，可在 Prompt 页查看和调整">
        ${tpls.map((t) => `<option value="${t.id}" ${curTpl && t.id === curTpl.id ? 'selected' : ''}>${esc(t.name)}${t.is_default ? '（默认）' : ''}</option>`).join('')}
      </select>
      <div class="sub-hint" id="gen-template-hint">${esc((curTpl && curTpl.hint) || '')}</div>
      ${isReplace ? '<div class="tpl-note">换品复刻：保留原文案逐段结构，只替换产品信息。请确认「输出产品」是新产品、「本期机制」填的是这一期真实的价格 / 赠品；需求留空就按原案 1:1 复刻。</div>' : ''}
      ${isPolish ? '<div class="tpl-note">去 AI 味润色：只改表达不改事实。先从文案库点一条「去 AI 味润色」锁定原文，这里会自动带上。</div>' : ''}` : '';
    const lockBanner = g.lock_id ? `
      <div class="lock-banner">
        <div class="lock-text">已锁定参考，只仿写这一条：<br>《${esc(g.lock_title || ('#' + g.lock_id))}》<br>（点「开始 AI 创作」生效，生成一次后自动解除）</div>
        <button type="button" class="small" id="gen-unlock">解除锁定</button>
      </div>` : '';
    return `
    <div class="page">
      <div class="pg-head"><h1>AI 创作</h1><span class="sub">用库里文案做参考，让 AI 写出新文案</span></div>
      <div class="gen-body">
        <div class="card gen-form">
          <div class="form-intro">「参考范围」决定给 AI 看哪些范例；「输出方向」决定写给哪个产品与平台。留空表示自动判断。</div>
          ${tplSelect}
          ${lockBanner}
          <div class="section-title ${tpls.length ? '' : 'first'}">参考范围 <span class="sec-sub">决定学习样本</span></div>
          <label for="gen-project" data-tip="只从这一个项目里挑参考文案；留空 = 库里所有项目的文案都能当参考">参考项目（留空 = 全部项目）</label>
          <select id="gen-project">${opts(o.project || [''], g.project)}</select>
          <label for="gen-scope" data-tip="按归属筛参考文案：自家 / 对标品牌 / 跨行业参考 / 其他。留空 = 不限">参考归属</label>
          <select id="gen-scope">${opts(o.scope || [''], g.scope)}</select>
          <label class="check" data-tip="勾上后按「参考范围」自动从文案库挑最合适的几条给 AI 当范例；不勾就只用你自己锁定的那一条"><input type="checkbox" id="gen-use-ref" ${g.use_ref ? 'checked' : ''}><span>自动从数据库挑选参考文案</span></label>
          <div class="inline">
            <label for="gen-ref-count" data-tip="喂给 AI 的参考文案条数。条数多风格更接近、消耗 token 更多；锁定了单独一条时这里不生效">参考数量</label>
            <select id="gen-ref-count">${numOpts([0, 3, 5, 8, 10, 15, 20], g.ref_count)}</select>
          </div>
          <div class="sub-hint" id="gen-ref-hint">${g.lock_id ? `已锁定：只参考《${esc(g.lock_title)}》，参考数量不生效` : '参考文案按「参考范围」自动挑选'}</div>

          <div class="section-title">输出方向 <span class="sec-sub">决定目标与口吻</span></div>
          <label for="gen-product" data-tip="写出来的文案给哪个产品用。填了会带出该产品的包装、配料、卖点和禁用写法；留空 = 不限定">输出产品（即产品线，留空 = 自动档）</label>
          <select id="gen-product">${opts(o.products || [''], g.product)}</select>
          <div class="grid-2">
            <div><label for="gen-type" data-tip="成片文案的体裁，比如信息流口播 / 种草 / 促销 / 剧情；留空 = AI 照参考文案自己判断">文案类型</label><select id="gen-type">${opts(o.copy_type || [''], g.copy_type)}</select></div>
            <div><label for="gen-mech" data-tip="文案的说服套路：价格递进、痛点、对比、反转、福利、稀缺紧迫等；留空 = 自动">核心机制</label><select id="gen-mech">${opts(o.mechanism || [''], g.mechanism)}</select></div>
          </div>
          <div class="grid-2">
            <div><label for="gen-platform" data-tip="投放平台（抖音 / 千川 / 快手 / 视频号 / 小红书），影响语气和尺度；留空 = 自动">平台</label><select id="gen-platform">${opts(o.platform || [''], g.platform)}</select></div>
            <div><label for="gen-count" data-tip="一次生成几条文案，每条之间用分割线隔开，方便你挑着用">生成条数</label><select id="gen-count">${numOpts([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], g.count)}</select></div>
          </div>
          <label for="gen-req" data-tip="你想强调什么就写在这儿（口味、性价比、送礼场景等），写清楚比写得多有用">创作需求</label>
          <textarea id="gen-req" rows="4" placeholder="例：突出性价比，前 3 秒直接抛价格">${esc(g.requirement)}</textarea>

          <div class="row-between">
            <label for="gen-deal" data-tip="这一期真实的价格、赠品、活动。它是唯一被当成事实的内容，AI 不会自己编">本期机制（价格 / 赠品 / 活动）</label>
            <button type="button" class="small" id="gen-last-deal">带出上期</button>
          </div>
          <textarea id="gen-deal" rows="3">${esc(g.deal)}</textarea>
          <div class="sub-hint" id="gen-deal-tip">${esc(g.dealTip || '这里是唯一会被当成「事实」的东西。没有就填「无」——填了「无」，它一个字都不会提。')}</div>

          <label class="check" data-tip="生成前把这些词写进禁止清单，生成后再复检扫描标红"><input type="checkbox" id="gen-compliance" ${g.compliance ? 'checked' : ''}><span>违规词规避（生成前禁用 + 生成后复检）</span></label>
          <div class="sub-hint">${esc(S.complianceTip || '')}</div>

          <div class="inline">
            <label class="check" data-tip="把金句库里启用的高频表达一并交给 AI，让写出来更像你们常说的话"><input type="checkbox" id="gen-golden" ${g.golden ? 'checked' : ''}><span>附带金句</span></label>
            <select id="gen-golden-count" aria-label="附带金句条数" data-tip="这次注入几条金句，条数越多越贴近原有口吻，也越容易重复">${numOpts([3, 5, 8, 12, 20], g.golden_count)}</select>
          </div>
          <div class="sub-hint">${esc(S.goldenTip || '')}</div>

          ${isFixedTpl ? '' : `<span class="field-lbl" id="gen-mode-lbl" data-tip="决定 AI 抄参考文案抄得多深：只抄结构 / 结构加节奏 / 结构加表达逻辑">仿写强度</span>
          <div class="radios-col" role="radiogroup" aria-labelledby="gen-mode-lbl">${Object.entries(ml).map(([k, v]) =>
            `<label class="check" data-tip="${esc(MODE_TIPS[k] || '')}"><input type="radio" name="gen-mode" value="${k}" ${k === g.mode ? 'checked' : ''}><span>${esc(v)}</span></label>`).join('')}</div>`}

          <div class="gen-foot">
            <button type="button" class="primary wide" id="gen-go" ${g.running ? 'disabled' : ''}>${g.running ? 'AI 创作中…' : '开始 AI 创作'}</button>
          </div>
        </div>

        <div class="card gen-out">
          <div class="out-head">
            <h2>生成结果</h2>
            <span class="hint" id="gen-info">${esc(g.info || '')}</span>
            <span class="grow"></span>
            <button type="button" class="small" id="gen-replace" ${(g.results || []).length ? '' : 'disabled'} data-tip="把安全子集里的风险词（内置 + 自定义替换）一键换成推荐替代">一键替换风险词</button>
            <button type="button" class="small" id="gen-save-all" ${(g.results || []).length ? '' : 'disabled'} data-tip="把右边所有生成结果存入文案库（精确重复的会跳过）">全部入库</button>
          </div>
          <pre class="out-pre ${g.output ? '' : 'placeholder'}" id="gen-output">${esc(g.output || '在左侧填好需求后点「开始 AI 创作」，\n写好的文案会显示在这里，可一键替换风险词、全部入库。')}</pre>
        </div>
      </div>
    </div>`;
  },
  bind() {
    const g = S.gen;
    const bind = (id, key, isCheck, ev) => {
      const el = $(id); if (!el) return;
      el.addEventListener(ev || 'change', () => {
        S.gen[key] = isCheck ? el.checked : el.value;
      });
    };
    bind('gen-project', 'project'); bind('gen-scope', 'scope');
    bind('gen-use-ref', 'use_ref', true); bind('gen-ref-count', 'ref_count');
    bind('gen-product', 'product'); bind('gen-type', 'copy_type');
    bind('gen-mech', 'mechanism'); bind('gen-platform', 'platform');
    bind('gen-count', 'count');
    $('gen-req').addEventListener('input', (e) => { g.requirement = e.target.value; });
    $('gen-deal').addEventListener('input', (e) => { g.deal = e.target.value; });
    bind('gen-compliance', 'compliance', true); bind('gen-golden', 'golden', true);
    bind('gen-golden-count', 'golden_count');
    document.querySelectorAll('input[name="gen-mode"]').forEach((r) => {
      r.onchange = () => { if (r.checked) g.mode = r.value; };
    });
    const tplSel = $('gen-template');
    if (tplSel) tplSel.onchange = () => { g.template_id = tplSel.value; render(); };

    const unlock = $('gen-unlock');
    if (unlock) unlock.onclick = () => { g.lock_id = null; g.lock_title = ''; render(); };

    $('gen-go').onclick = genGo;
    $('gen-replace').onclick = genAutoReplace;
    $('gen-save-all').onclick = genSaveAll;
    $('gen-last-deal').onclick = genLastDeal;
  },
};

async function genLastDeal() {
  const g = S.gen;
  const res = await W().last_deal(g.product);
  if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'info');
  g.deal = res.deal;
  g.dealTip = `已带出「${res.name}」上期机制 —— 核对一遍再生成，过期的价格比不写更危险。`;
  render();
}

async function genGo() {
  const g = S.gen;
  if (g.running) return;
  const payload = {
    requirement: g.requirement, product: g.product, project: g.project,
    scope: g.scope, copy_type: g.copy_type, mechanism: g.mechanism,
    platform: g.platform, count: g.count, ref_count: g.ref_count,
    use_ref: g.use_ref, ref_lock_id: g.lock_id, mode: g.mode,
    compliance: g.compliance, golden: g.golden, golden_count: g.golden_count,
    deal: g.deal, prompt_id: g.template_id || null,
  };
  const res = await W().generate(payload);
  if (!res || !res.ok) {
    if (res && res.goto === 'settings') {
      alertMsg('AI 未配置', esc(res.msg), 'warning');
      switchPage('settings');
      return;
    }
    return alertMsg('无法开始', esc(res ? res.msg : ''), 'warning');
  }
  g.running = true;
  g.results = []; g.checks = []; g.notice = ''; g.footer = ''; g.info = '';
  g.output = g.lock_id ? `AI 正在仿写文案 #${g.lock_id}，请稍候…\n` : 'AI 正在创作，请稍候…\n';
  render();
}

function handleGenerateDone(d) {
  const g = S.gen;
  g.running = false;
  if (!d || !d.ok) {
    g.results = []; g.checks = []; g.notice = ''; g.footer = ''; g.info = '';
    g.output = `生成失败：\n${d ? (d.error || d.msg || '未知错误') : '未知错误'}\n`;
    if (S.page === 'generate') render();
    alertMsg('生成失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
    return;
  }
  g.lock_id = null; g.lock_title = '';
  g.results = d.results || [];
  g.checks = d.checks || [];
  const checks = g.checks;
  const nHit = checks.reduce((s, c) => s + (c.hits || []).length, 0);
  const nTypo = checks.reduce((s, c) => s + (c.typos || []).length, 0);
  g.notice = '';
  if (d.compliance_enabled) {
    if (checks.length) {
      g.notice = `注意：合规复检命中 ${nHit} 处风险词` +
        (nTypo ? `、${nTypo} 处疑似错别字` : '') +
        `，涉及 ${checks.length} 条文案，明细附在每条下方。`;
    } else {
      g.notice = '合规复检：未命中违规词';
    }
  }
  const refs = d.refs || [];
  const refTxt = refs.length
    ? refs.map((r) => `${r.product || '未命名'}/${r.mechanism || '无机制'}`).join('，')
    : '无';
  const usage = d.usage || {};
  g.info = `参考 ${refs.length} 条 · ${usage.tokens_out || 0} tokens · ${d.elapsed_ms || 0} ms`;
  g.footer = `参考文案：${refTxt}\n`;
  g.output = buildGenOutput();
  refreshStats();
  if (S.page === 'generate') render();
}

async function genAutoReplace() {
  const res = await W().auto_replace_risk();
  if (!res || !res.ok) return alertMsg('没有可自动替换的词', esc(res ? res.msg : ''), 'info');
  const g = S.gen;
  g.results = res.results || [];
  g.checks = res.checks || [];
  const applied = res.applied || {};
  const detail = Object.entries(applied).map(([w, v]) => `“${w}”→${v.alt}×${v.count}`).join('、');
  const nLeft = (res.checks || []).reduce((s, c) => s + (c.hits || []).length, 0);
  g.notice = `已自动替换 ${Object.keys(applied).length} 个词：${detail}\n` +
    (nLeft ? `\n复检：仍有 ${nLeft} 处风险词建议人工改写（明细附在每条下方）。`
           : '\n复检：未再命中风险词。');
  g.output = buildGenOutput();
  if (S.page === 'generate') render();
}

async function genSaveAll() {
  if (!(S.gen.results || []).length) return alertMsg('提示', '还没有生成结果', 'info');
  const g = S.gen;
  const res = await W().save_results({
    product: g.product, copy_type: g.copy_type,
    mechanism: g.mechanism, platform: g.platform,
  });
  if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
  let tip = `${res.saved} 条文案已存入文案库（未拆解，可在文案库里点「AI 重新拆解」补全结构）`;
  if (res.dup_n) tip += `<br>另有 ${res.dup_n} 条与库里已有文案完全一致，已跳过。`;
  if (res.fuzzy_n) {
    tip += `<br>另有 ${res.fuzzy_n} 条与库内文案相似度高（&gt;85%），已入库，建议到文案库对比差异后决定是否合并。`;
    const lines = (res.fuzzy || []).map((f) =>
      `  - 与 #${f.id}《${esc(f.title)}》相似 ${Math.round((f.similarity || 0) * 100)}%；本次：${esc(f.text)}`);
    tip += '<br>' + lines.join('<br>');
    if (res.fuzzy_n > lines.length) tip += `<br>  …还有 ${res.fuzzy_n - lines.length} 条`;
  }
  refreshStats();
  alertMsg('已入库', tip);
}

/* ================= 页面 3：AI 入库 ================= */
const Pages_analyze = {
  async load() {
    S.generateOptions = (await W().generate_options()) || S.generateOptions;
  },
  html() {
    const a = S.an, o = S.generateOptions || {};
    const scopeList = (o.scope && o.scope.length) ? o.scope : ['', ...(S.presets.scope || [])];
    return `
    <div class="page">
      <div class="pg-head">
        <h1>AI 入库</h1>
        <span class="sub">粘贴爆款文案，AI 自动拆解成结构化字段再入库</span>
        <div class="pg-actions">
          <button type="button" id="an-batch" data-tip="把文案库里尚未拆解的文案逐条调用 AI 补全结构化字段">入库数据库已有的</button>
        </div>
      </div>
      <div class="an-body">
        <div class="card an-left">
          <label for="an-input" data-tip="直接粘贴完整口播稿。一次贴多条时，每条之间用单独一行 --- 隔开">粘贴文案（多条用单独一行 --- 分隔）</label>
          <textarea id="an-input" placeholder="把爆款文案粘贴到这里">${esc(a.input)}</textarea>
          <label for="an-product" data-tip="这条文案属于哪个产品线。选对了会归到对应项目下，方便以后按项目筛选和当参考">项目（可选，即产品线）</label>
          <select id="an-product">${opts(o.products || [''], a.product)}</select>
          <label for="an-type" data-tip="不填就由 AI 自己判断体裁；已知是口播还是种草就先选好，拆得更准">文案类型（可选，留空由 AI 判断）</label>
          <select id="an-type">${opts(o.copy_type || [''], a.copy_type)}</select>
          <label for="an-scope" data-tip="自家 = 我们自己写的；对标品牌 / 跨行业参考 = 抄来的外部爆款，只参考不直接用">归属（粘贴对标品牌 / 跨行业参考时改这里）</label>
          <select id="an-scope">${opts(scopeList, a.scope, '（默认：自家）')}</select>
          <label class="check" data-tip="先过本地词典再让 AI 复核，把明显打错的字改对。不想改动就取消勾选"><input type="checkbox" id="an-autofix" ${a.autofix ? 'checked' : ''}><span>入库时自动纠正错别字（本地词典 + AI 复核）</span></label>
          <div class="sub-hint">纠正记录会显示在结果卡片上，误纠可在「编辑」里改回</div>
          <button type="button" class="primary wide" id="an-go" ${a.running ? 'disabled' : ''} style="margin-top:8px">${a.running ? '拆解中…' : 'AI 分析并入库'}</button>
        </div>
        <div class="card an-right">
          <div class="out-head"><h2>分析结果</h2><span class="hint">（AI 拆得不准可直接点「编辑」改）</span></div>
          <div class="an-list" id="an-list">${(a.results || []).length ? a.results.map(anCardHtml).join('')
            : '<div class="empty-state"><b>还没有分析结果</b>把文案粘贴到左边，点「AI 分析并入库」，<br>拆好的结构化字段会显示在这里。</div>'}</div>
          <pre class="an-hint" id="an-hint">${esc(a.hint || '粘贴文案后点「AI 分析并入库」。\n')}</pre>
        </div>
      </div>
    </div>`;
  },
  bind() {
    const a = S.an;
    $('an-input').addEventListener('input', (e) => { a.input = e.target.value; });
    $('an-product').onchange = (e) => { a.product = e.target.value; };
    $('an-type').onchange = (e) => { a.copy_type = e.target.value; };
    $('an-scope').onchange = (e) => { a.scope = e.target.value; };
    $('an-autofix').onchange = (e) => { a.autofix = e.target.checked; };
    $('an-go').onclick = analyzeGo;
    $('an-batch').onclick = analyzeBatch;
    $('an-list').onclick = async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const cid = Number(btn.dataset.id);
      const act = btn.dataset.act;
      if (act === 'edit') openCopyEditor(cid);
      else if (act === 'view') openCopyView(cid);
      else if (act === 'del') {
        const yes = await confirmAsync('确认删除', '删除这条入库的文案？', '删除', true);
        if (!yes) return;
        await W().delete_copy(cid);
        a.results = (a.results || []).filter((r) => Number(r.cid) !== cid);
        refreshStats();
        if (S.page === 'analyze') render();
      }
    };
  },
};

function anCardHtml(r) {
  const d = r.data || {};
  const rev = r.review || {};
  const fixes = r.fixes || [];
  const head = [];
  head.push(`<span class="cid">#${r.cid}</span>`);
  if (r.fuzzy) {
    head.push(`<span class="fuzzy-tag">疑似与 #${r.fuzzy.id}《${esc(r.fuzzy.title)}》重复 ${Math.round((r.fuzzy.similarity || 0) * 100)}%</span>`);
  }
  for (const key of ['product', 'copy_type', 'mechanism', 'platform']) {
    if (d[key]) head.push(`<span class="tag">${esc(d[key])}</span>`);
  }
  if (d.scope && d.scope !== '自家') head.push(`<span class="scope">${esc(d.scope)}</span>`);

  const lines = [];
  lines.push(`<div class="cc-body">${esc(short(d.content, 100))}</div>`);
  if (d.structure) lines.push(`<div class="line" style="color:var(--muted)">结构：${esc(short(d.structure, 90))}</div>`);
  if (fixes.length) {
    const detail = fixes.map((f) => `${f.wrong}→${f.right}`).join('、');
    lines.push(`<div class="line fix">已自动纠错：${esc(detail)}</div>`);
  }
  const typos = (rev.typos || '').trim();
  const risk = (rev.risk_notes || '').trim();
  if (typos) lines.push(`<div class="line typo">疑似错别字：${esc(typos.replace(/\n/g, '；'))}</div>`);
  if (risk) lines.push(`<div class="line risk">风险提示：${esc(risk.replace(/\n/g, '；'))}</div>`);

  return `<div class="an-card ${r.fuzzy ? 'fuzzy' : ''}">
    <div class="top">${head.join('')}</div>
    ${lines.join('')}
    <div class="cc-ops">
      <button type="button" class="small" data-act="edit" data-id="${r.cid}">编辑</button>
      <button type="button" class="small" data-act="view" data-id="${r.cid}">查看</button>
      <button type="button" class="small ghost ghost-danger right" data-act="del" data-id="${r.cid}">删除</button>
    </div>
  </div>`;
}

function dupScreenDialog(screen) {
  return new Promise((resolve) => {
    const items = screen.fuzzy_items || [];
    const html = `
      <div class="dup-summary">
        本地查重完成（未消耗 token）：<br>
        · ${screen.clean_n} 条无重复，将正常拆解<br>
        · ${screen.exact_n} 条与库内完全重复，将自动跳过<br>
        ${screen.batch_n ? `· ${screen.batch_n} 条为本次粘贴里的重复，将自动跳过<br>` : ''}
        · ${items.length} 条高度相似，需你确认
      </div>
      <div class="hint" style="margin:8px 0">以下文案与库内已有文案高度相似。默认跳过（不消耗 token），勾选「仍然拆解这条」才会调用 AI。</div>
      <div class="dup-list">
        ${items.map((it) => {
          const pct = Math.round((it.dup.similarity || 0) * 100);
          return `<div class="dup-item">
            <div class="dup-top">
              <label class="check"><input type="checkbox" class="dup-keep" data-idx="${it.idx}"> 仍然拆解这条</label>
              <span class="pct">相似 ${pct}%</span>
            </div>
            <div class="dup-warn">疑似与 #${it.dup.id}《${esc(it.dup.title)}》重复</div>
            <div class="dup-preview">${esc(it.preview)}</div>
            <div class="hint">库内已有：${esc(it.dup.content_preview)}</div>
          </div>`;
        }).join('')}
      </div>
      <div class="dlg-actions">
        <button type="button" id="dup-cancel" autofocus>取消</button>
        <button type="button" id="dup-go" class="primary">继续拆解（未勾选的相似项跳过）</button>
      </div>`;
    openDialog('拆解前查重', html, 'warning', true);
    $('dup-cancel').onclick = () => { _dlgCancel = null; closeDialog(); resolve(null); };
    $('dup-go').onclick = () => {
      const keep = [...document.querySelectorAll('.dup-keep:checked')].map((x) => Number(x.dataset.idx));
      _dlgCancel = null;
      closeDialog();
      resolve(keep);
    };
    _dlgCancel = () => resolve(null);
  });
}

async function analyzeGo() {
  const a = S.an;
  if (a.running) return;
  const screen = await W().analyze_screen(a.input);
  if (!screen || !screen.ok) return alertMsg('提示', esc(screen ? screen.msg : ''), 'warning');
  let keep = [];
  if (screen.fuzzy_n > 0) {
    const k = await dupScreenDialog(screen);
    if (k === null) {
      a.hint = '已取消，未消耗 token。\n';
      if (S.page === 'analyze') render();
      return;
    }
    keep = k;
  }
  const res = await W().analyze_run(screen.blocks, keep, {
    product: a.product, copy_type: a.copy_type, scope: a.scope, autofix: a.autofix,
  });
  if (!res || !res.ok) {
    if (res && res.goto === 'settings') {
      alertMsg('AI 未配置', esc(res.msg), 'warning');
      switchPage('settings');
      return;
    }
    a.hint = (res && res.msg ? res.msg : '') + '\n';
    alertMsg('提示', esc(res ? res.msg : ''), 'info');
    if (S.page === 'analyze') render();
    return;
  }
  a.running = true;
  a.results = [];
  a.hint = '开始拆解，请稍候…\n';
  if (S.page === 'analyze') render();
}

function handleAnalyzeDone(d) {
  const a = S.an;
  a.running = false;
  if (!d || !d.ok) {
    a.hint = `拆解失败：${d ? (d.error || d.msg || '') : ''}\n`;
    if (S.page === 'analyze') render();
    alertMsg('拆解失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
    return;
  }
  a.results = d.saved || [];
  const savedN = a.results.length;
  let tip = `已入库 ${savedN} 条。`;
  if (d.exact_n || d.batch_n) tip += `跳过 ${d.exact_n} 条库内完全重复、${d.batch_n} 条批内重复。`;
  if (d.fuzzy_skipped) tip += `${d.fuzzy_skipped} 条高度相似项按选择跳过。`;
  const fixedN = a.results.filter((r) => (r.fixes || []).length).length;
  const fuzzyShown = a.results.filter((r) => r.fuzzy).length;
  const warned = a.results.filter((r) => ((r.review || {}).typos || '').trim() || ((r.review || {}).risk_notes || '').trim()).length;
  if (fixedN) tip += `其中 ${fixedN} 条自动纠正了错别字。`;
  if (fuzzyShown) tip += `其中 ${fuzzyShown} 条与库内文案相似度高，卡片头部会标红，请确认是否合并。`;
  if (warned) tip += `${warned} 条有风险提示，建议点「编辑」核对。`;
  a.hint = tip + '\n拆错的字段直接点卡片上的「编辑」改。\n';
  refreshStats();
  if (S.page === 'analyze') render();
  if (fuzzyShown || d.exact_n || d.batch_n || d.fuzzy_skipped) alertMsg('拆解完成', esc(tip));
  else toast(`${savedN} 条已入库，可在「文案库」查看`);
}

async function analyzeBatch() {
  const res = await W().batch_analyze(false);
  if (!res || !res.ok) {
    if (res && res.goto === 'settings') {
      alertMsg('AI 未配置', esc(res.msg), 'warning');
      switchPage('settings');
      return;
    }
    return alertMsg('提示', esc(res ? res.msg : ''), 'info');
  }
  const n = res.confirm || 0;
  const yes = await confirmAsync('批量拆解',
    `将对 ${n} 条未拆解文案逐条调用 AI，可能耗时较久。确定继续？`, '开始');
  if (!yes) return;
  const start = await W().batch_analyze(true);
  if (!start || !start.ok) return alertMsg('提示', esc(start ? start.msg : ''), 'warning');
  S.an.hint = `批量拆解 ${n} 条，请稍候…\n`;
  if (S.page === 'analyze') render();
}

function handleBatchDone(d) {
  if (!d || !d.ok) {
    S.an.hint += `批量拆解失败：${d ? (d.error || d.msg || '') : ''}\n`;
    if (S.page === 'analyze') render();
    return alertMsg('批量拆解失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
  }
  S.an.hint = (S.an.hint && !S.an.hint.includes('请稍候')) ? S.an.hint : '';
  S.an.hint += `完成，成功拆解 ${d.n} 条（共 ${d.total} 条）\n`;
  refreshStats();
  if (S.page === 'analyze') render();
  toast(`批量拆解完成，成功 ${d.n} 条`);
}

/* ================= 页面 4：Prompt ================= */
const Pages_prompts = {
  async load() {
    S.pm.rows = (await W().list_prompts()) || [];
    if (S.pm.current) {
      const hit = S.pm.rows.find((r) => r.id === S.pm.current);
      if (!hit) S.pm.current = null;
    }
    if (!S.pm.current && S.pm.rows.length) {
      await loadPromptDraft(S.pm.rows[0]);
    } else if (S.pm.current) {
      const hit = S.pm.rows.find((r) => r.id === S.pm.current);
      if (hit) await loadPromptDraft(hit);
    } else {
      S.pm.draft = newPromptDraft();
    }
  },
  html() {
    const pm = S.pm, d = pm.draft || {};
    return `
    <div class="page">
      <div class="pg-head">
        <h1>Prompt 模板</h1>
        <div class="pg-actions">
          <button type="button" id="pm-refresh">刷新</button>
          <button type="button" id="pm-new" class="primary">新建</button>
        </div>
      </div>
      <div class="split">
        <div class="side-card" role="listbox" aria-label="模板列表">
          ${pm.rows.length ? pm.rows.map((r) => {
            const tag = r.is_default ? '<span class="def-tag">默认</span>' : '';
            const dis = r.enabled ? '' : '（停用）';
            const act = r.id === pm.current;
            return `<button type="button" class="list-item ${act ? 'active' : ''}" aria-current="${act ? 'true' : 'false'}" data-id="${r.id}"><span class="li-txt">${esc(r.name + dis)}</span>${tag}</button>`;
          }).join('') : '<div class="empty">还没有模板</div>'}
        </div>
        <div class="edit-card">
          <div class="inline" style="flex-wrap:wrap">
            <label for="pm-name">名称</label><input type="text" id="pm-name" style="width:220px" value="${esc(d.name || '')}">
            <label for="pm-scene">场景</label>
            <select id="pm-scene" style="width:164px">
              <option value="generate" ${d.scene === 'generate' ? 'selected' : ''}>generate（创作）</option>
              <option value="analyze" ${d.scene === 'analyze' ? 'selected' : ''}>analyze（拆解）</option>
            </select>
            <span class="grow"></span>
            <label class="check"><input type="checkbox" id="pm-enabled" ${d.enabled ? 'checked' : ''}><span>启用</span></label>
          </div>
          <label for="pm-system">System 提示词</label>
          <textarea id="pm-system" rows="6">${esc(d.system || '')}</textarea>
          <label for="pm-template">用户提示词模板（用 {变量名} 占位）</label>
          <textarea id="pm-template" class="tall" rows="10">${esc(d.template || '')}</textarea>
          <div class="vars-hint" id="pm-vars"></div>
          <div class="bar-row">
            <button type="button" id="pm-save" class="primary">保存</button>
            <button type="button" id="pm-default">设为默认</button>
            <button type="button" id="pm-reset" class="ghost">恢复内置</button>
            <span class="grow"></span>
            <button type="button" id="pm-del" class="ghost ghost-danger">删除</button>
          </div>
        </div>
      </div>
    </div>`;
  },
  bind() {
    const pm = S.pm;
    const syncDraft = () => {
      if (!pm.draft) pm.draft = newPromptDraft();
      pm.draft.name = $('pm-name').value;
      pm.draft.scene = $('pm-scene').value;
      pm.draft.enabled = $('pm-enabled').checked ? 1 : 0;
      pm.draft.system = $('pm-system').value;
      pm.draft.template = $('pm-template').value;
      updateVarsHint();
    };
    ['pm-name', 'pm-scene', 'pm-enabled', 'pm-system', 'pm-template'].forEach((id) => {
      const el = $(id); if (el) el.addEventListener('input', syncDraft);
      if (el && (id === 'pm-scene' || id === 'pm-enabled')) el.addEventListener('change', syncDraft);
    });
    updateVarsHint();

    $('pm-refresh').onclick = () => switchPage('prompts');
    $('pm-new').onclick = () => { pm.current = null; pm.draft = newPromptDraft(); render(); };
    $('pm-save').onclick = async () => {
      syncDraft();
      const res = await W().save_prompt({ ...pm.draft, id: pm.current || null });
      if (!res || !res.ok) return alertMsg('保存失败', esc(res ? res.msg : ''), 'warning');
      pm.current = res.id;
      toast(`模板「${pm.draft.name}」已保存`);
      switchPage('prompts');
    };
    $('pm-default').onclick = async () => {
      if (!pm.current) return alertMsg('提示', '请先选中一个模板', 'info');
      const res = await W().set_default_prompt(pm.current);
      if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
      switchPage('prompts');
    };
    $('pm-reset').onclick = async () => {
      if (!pm.current) return;
      const yes = await confirmAsync('恢复内置', '将覆盖当前内容，确定？', '恢复');
      if (!yes) return;
      const res = await W().reset_prompt(pm.current);
      if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'info');
      toast('已恢复为内置模板内容');
      switchPage('prompts');
    };
    $('pm-del').onclick = async () => {
      if (!pm.current) return;
      const res = await W().delete_prompt(pm.current);
      if (!res || !res.ok) return alertMsg('无法删除', esc(res ? res.msg : ''), 'warning');
      pm.current = null;
      switchPage('prompts');
    };
    document.querySelectorAll('.list-item[data-id]').forEach((b) => {
      b.onclick = async () => {
        const row = pm.rows.find((r) => r.id === Number(b.dataset.id));
        if (row) { await loadPromptDraft(row); render(); }
      };
    });
  },
};

function newPromptDraft() {
  return {
    id: null, name: '新建模板', scene: 'generate', enabled: 1, system: '',
    template: '【产品名称】{product}\n【创作需求】{requirement}\n\n请输出 {count} 条口播文案，每条之间用单独一行 --- 分隔。',
  };
}
async function loadPromptDraft(row) {
  S.pm.current = row.id;
  S.pm.draft = {
    id: row.id,
    name: row.name || '',
    scene: row.scene || 'generate',
    enabled: row.enabled ? 1 : 0,
    system: row.system || '',
    template: row.template || '',
  };
}
function updateVarsHint() {
  const el = $('pm-template'); const hint = $('pm-vars');
  if (!el || !hint) return;
  const names = [];
  for (const m of el.value.matchAll(/\{(\w+)\}/g)) {
    if (!names.includes(m[1])) names.push(m[1]);
  }
  hint.innerHTML = '<span>检测到的变量：</span>' + (names.length
    ? names.map((n) => `<code>{${esc(n)}}</code>`).join('')
    : '<span>无</span>');
}

/* ================= 页面 5：产品资料 ================= */
const PD_FIELDS = [
  ['name', '产品名（写成标准名，生成页的下拉就从这儿来）', false],
  ['aliases', '也可以叫（简称、别名，顿号分隔，几个都行）', false],
  ['brand', '品牌', false],
  ['pack_form', '包装形态（写清到底是什么。例：盒装，每盒 256g，盒内独立小条）', true],
  ['spec', '规格（净含量 / 内装数量）', false],
  ['ingredients', '配料（有几样写几样。说不准就留空 —— 留空它就不会报配料）', true],
  ['selling_points', '卖点（一条一行）', true],
  ['audience', '目标人群', false],
  ['last_deal', '上期机制（只用来一键带出，不会自动进 Prompt）', true],
  ['forbid', '本品禁止出现的写法（一条一行。例：严禁写成罐装）', true],
];

const Pages_products = {
  async load() {
    S.pd.rows = (await W().list_products()) || [];
    if (S.pd.current) {
      const hit = S.pd.rows.find((r) => r.id === S.pd.current);
      if (!hit) S.pd.current = null;
    }
    if (S.pd.current) {
      const hit = S.pd.rows.find((r) => r.id === S.pd.current);
      if (hit) S.pd.draft = { ...hit };
    } else if (!S.pd.draft || !S.pd.draft.name) {
      if (S.pd.rows.length) {
        const first = S.pd.rows[0];
        S.pd.current = first.id;
        S.pd.draft = { ...first };
      } else {
        S.pd.draft = {};
      }
    }
  },
  html() {
    const pd = S.pd, d = pd.draft || {};
    return `
    <div class="page">
      <div class="pg-head">
        <h1>产品资料</h1>
        <div class="pg-actions">
          <button type="button" id="pd-refresh">刷新</button>
          <button type="button" id="pd-new" class="primary">新建</button>
        </div>
      </div>
      <div class="hint" style="line-height:1.7">这一页只写长期不变的事实（品名、包装、克重、配料、卖点）。每期变动的价格与赠品在「AI 创作 → 本期机制」里填。</div>
      <div class="split">
        <div class="side-card" role="listbox" aria-label="产品列表">
          ${pd.rows.length ? pd.rows.map((r) => {
            const act = r.id === pd.current;
            return `<button type="button" class="list-item ${act ? 'active' : ''}" aria-current="${act ? 'true' : 'false'}" data-id="${r.id}"><span class="li-txt">${esc(r.name + (r.enabled ? '' : '（停用）'))}</span></button>`;
          }).join('')
            : '<div class="empty">还没有产品资料</div>'}
        </div>
        <div class="edit-card">
          ${PD_FIELDS.map(([key, label, tall]) => {
            const isReq = key === 'name';
            if (tall) return `<label for="pd-${key}">${esc(label)}</label><textarea id="pd-${key}" rows="2">${esc(d[key] || '')}</textarea>`;
            return `<label for="pd-${key}">${esc(label)}${isReq ? '<span aria-hidden="true"> *</span>' : ''}</label><input type="text" id="pd-${key}" value="${esc(d[key] || '')}" ${isReq ? 'required aria-describedby="pd-name-err"' : ''}>${isReq ? '<div id="pd-name-err" class="field-err hidden" role="alert"></div>' : ''}`;
          }).join('')}
          <label class="check" style="margin-top:6px"><input type="checkbox" id="pd-enabled" ${d.enabled === undefined || d.enabled ? 'checked' : ''}><span>启用（会出现在生成页的产品下拉里）</span></label>
          <div class="bar-row">
            <button type="button" id="pd-save" class="primary">保存</button>
            <span class="grow"></span>
            <button type="button" id="pd-del" class="ghost ghost-danger">删除</button>
          </div>
        </div>
      </div>
    </div>`;
  },
  bind() {
    const pd = S.pd;
    const sync = () => {
      if (!pd.draft) pd.draft = {};
      for (const [key] of PD_FIELDS) {
        const el = $('pd-' + key);
        if (el) pd.draft[key] = el.value;
      }
      pd.draft.enabled = $('pd-enabled').checked ? 1 : 0;
    };
    PD_FIELDS.forEach(([key]) => {
      const el = $('pd-' + key);
      if (el) el.addEventListener('input', sync);
    });
    const pdNameEl = $('pd-name');
    const pdNameErr = $('pd-name-err');
    if (pdNameEl) {
      pdNameEl.addEventListener('input', () => {
        if (pdNameEl.value.trim()) {
          pdNameEl.removeAttribute('aria-invalid');
          if (pdNameErr) { pdNameErr.textContent = ''; pdNameErr.classList.add('hidden'); }
        }
      });
    }
    $('pd-enabled').addEventListener('change', sync);
    $('pd-refresh').onclick = () => switchPage('products');
    $('pd-new').onclick = () => { pd.current = null; pd.draft = {}; render(); };
    $('pd-save').onclick = async () => {
      sync();
      if (!(pd.draft.name || '').trim()) {
        if (pdNameEl) { pdNameEl.setAttribute('aria-invalid', 'true'); pdNameEl.focus(); }
        if (pdNameErr) { pdNameErr.textContent = '请输入产品名称后再保存'; pdNameErr.classList.remove('hidden'); }
        return;
      }
      const res = await W().save_product({ ...pd.draft, id: pd.current || null });
      if (!res || !res.ok) return alertMsg('保存失败', esc(res ? res.msg : ''), 'warning');
      pd.current = res.id;
      S.generateOptions = (await W().generate_options()) || S.generateOptions;
      toast(`产品「${pd.draft.name}」已保存`);
      switchPage('products');
    };
    $('pd-del').onclick = async () => {
      if (!pd.current) return;
      const yes = await confirmAsync('删除', '删掉这份产品资料？文案库不受影响。', '删除', true);
      if (!yes) return;
      await W().delete_product(pd.current);
      pd.current = null; pd.draft = {};
      S.generateOptions = (await W().generate_options()) || S.generateOptions;
      switchPage('products');
    };
    document.querySelectorAll('.list-item[data-id]').forEach((b) => {
      b.onclick = () => {
        const row = pd.rows.find((r) => r.id === Number(b.dataset.id));
        if (row) { pd.current = row.id; pd.draft = { ...row }; render(); }
      };
    });
  },
};

/* ================= 页面 6：合规词库 ================= */
const Pages_compliance = {
  async load() {
    S.cmp = (await W().get_compliance()) || null;
  },
  html() {
    const c = S.cmp;
    if (!c) return '<div class="page"><div class="empty">加载中…</div></div>';
    const st = c.stat || {};
    const statText =
      `内置词库 ${st.builtin_total} 条 —— ${(st.builtin_cats || []).join('、')}\n` +
      `当前生效：高危 ${st.high} 条、中危 ${st.medium} 条；自定义高危 ${st.custom_high}、中危 ${st.custom_medium}、白名单 ${st.custom_allow}\n` +
      `替换对照：内置 ${st.repl_builtin} 条、自定义 ${st.repl_custom} 条`;
    const custom = c.custom || {};
    return `
    <div class="page">
      <div class="pg-head">
        <h1>合规词库</h1>
        <div class="pg-actions">
          <button type="button" id="cmp-reset" class="ghost ghost-danger">清空自定义</button>
          <button type="button" id="cmp-save" class="primary">保存</button>
        </div>
      </div>
      <div class="cmp-stat">${esc(statText)}</div>
      <div class="cmp-grid3">
        <div class="cmp-card">
          <h3><label for="cmp-high">自定义高危词</label></h3>
          <div class="sub-hint">生成前强制禁用，生成后标红。每行一个或逗号分隔</div>
          <textarea id="cmp-high">${esc((custom.high || []).join('\n'))}</textarea>
        </div>
        <div class="cmp-card">
          <h3><label for="cmp-medium">自定义中危词</label></h3>
          <div class="sub-hint">生成前一并禁用，生成后提示。适合行业特有敏感词</div>
          <textarea id="cmp-medium">${esc((custom.medium || []).join('\n'))}</textarea>
        </div>
        <div class="cmp-card">
          <h3><label for="cmp-allow">白名单</label></h3>
          <div class="sub-hint">内置词库里命中、但你确实要用的词，写这里即可豁免</div>
          <textarea id="cmp-allow">${esc((custom.allow || []).join('\n'))}</textarea>
        </div>
      </div>
      <div class="cmp-grid2">
        <div class="cmp-card">
          <h3><label for="cmp-repl">自定义替换</label></h3>
          <div class="sub-hint">每行一条「禁用词-&gt;替代1/替代2」，替代词会注入生成 Prompt、并在复检时提示。例：减肥-&gt;体重管理/掉秤</div>
          <textarea id="cmp-repl">${esc(c.custom_repl || '')}</textarea>
        </div>
        <div class="cmp-card">
          <h3><label for="cmp-view">内置对照表（合并自定义后生效）</label></h3>
          <div class="sub-hint">生成时 AI 会优先用右边的说法改写；只读预览，改不了的话在左边加同名词条覆盖</div>
          <textarea id="cmp-view" readonly>${esc(c.builtin_repl || '')}</textarea>
        </div>
      </div>
    </div>`;
  },
  bind() {
    if (!S.cmp) return;
    $('cmp-save').onclick = async () => {
      const res = await W().save_compliance({
        high: $('cmp-high').value, medium: $('cmp-medium').value,
        allow: $('cmp-allow').value, custom_repl: $('cmp-repl').value,
      });
      if (!res || !res.ok) return alertMsg('保存失败', esc(res ? res.msg : ''), 'warning');
      S.complianceTip = res.compliance_tip || S.complianceTip;
      toast('合规词库已更新，下一次生成生效');
      switchPage('compliance');
    };
    $('cmp-reset').onclick = async () => {
      const yes = await confirmAsync('确认', '清空全部自定义词、白名单和自定义替换？', '清空', true);
      if (!yes) return;
      const res = await W().reset_compliance();
      if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
      S.complianceTip = res.compliance_tip || S.complianceTip;
      switchPage('compliance');
    };
  },
};

/* ================= 页面 7：金句库 ================= */
const Pages_golden = {
  async load() {
    const d = (await W().list_golden()) || { rows: [], total: 0, enabled: 0 };
    S.golden.rows = d.rows || [];
    S.golden.total = d.total || 0;
    S.golden.enabled = d.enabled || 0;
    const ids = new Set(S.golden.rows.map((r) => r.id));
    S.ui.goldenSel = (S.ui.goldenSel || []).filter((id) => ids.has(id));
  },
  html() {
    const g = S.golden;
    const sel = S.ui.goldenSel || [];
    const allSel = g.rows.length > 0 && sel.length === g.rows.length;
    return `
    <div class="page">
      <div class="pg-head">
        <h1>金句库</h1>
        <span class="sub">从文案库里找出反复出现的表达，创作时可注入给 AI</span>
        <div class="pg-actions">
          <button type="button" id="gd-clear" class="ghost ghost-danger">清空</button>
          <button type="button" id="gd-scan" class="primary" ${g.scanning ? 'disabled' : ''}>${g.scanning ? '扫描中…' : '开始扫描'}</button>
        </div>
      </div>
      <div class="golden-bar">
        <div class="row">
          <label for="gd-min-copy">最少出现在几条文案里</label>
          <select id="gd-min-copy">${numOpts([2, 3, 4, 5, 8], g.min_copy)}</select>
          <label for="gd-min-len">最短长度</label>
          <select id="gd-min-len">${numOpts([4, 5, 6, 8, 10], g.min_len)}</select>
          <label for="gd-limit">最多保留</label>
          <select id="gd-limit">${numOpts([50, 100, 200, 300], g.limit)}</select>
        </div>
        <div class="row">
          <input type="text" id="gd-new" aria-label="手动添加金句" placeholder="手动添加金句，回车即可加入">
          <button type="button" id="gd-add">添加</button>
          <span class="grow"></span>
          <span class="hint" id="gd-stat">共 ${g.total} 条，启用 ${g.enabled} 条</span>
        </div>
      </div>
      ${g.rows.length ? `<div class="golden-batch">
        <label class="check"><input type="checkbox" id="gd-sel-all" ${allSel ? 'checked' : ''}><span>全选</span></label>
        <span class="sel-count" id="gd-sel-count">已选 ${sel.length} / ${g.rows.length} 条</span>
        <span class="grow"></span>
        <button type="button" class="small" id="gd-batch-on" ${sel.length ? '' : 'disabled'}>批量启用</button>
        <button type="button" class="small" id="gd-batch-off" ${sel.length ? '' : 'disabled'}>批量停用</button>
        <button type="button" class="small danger" id="gd-batch-del" ${sel.length ? '' : 'disabled'}>批量删除</button>
      </div>` : ''}
      <div class="golden-grid" id="gd-list">
        ${g.rows.length ? g.rows.map(goldenCardHtml).join('')
          : '<div class="empty-state" style="grid-column:1/-1"><b>还没有金句</b>点右上角「开始扫描」，程序会从文案库里找出反复出现的表达；也可以直接在上面手动添加。</div>'}
      </div>
    </div>`;
  },
  bind() {
    const g = S.golden;
    $('gd-min-copy').onchange = (e) => { g.min_copy = e.target.value; };
    $('gd-min-len').onchange = (e) => { g.min_len = e.target.value; };
    $('gd-limit').onchange = (e) => { g.limit = e.target.value; };
    $('gd-scan').onclick = async () => {
      if (g.scanning) return;
      const res = await W().scan_golden(g.min_copy, g.min_len, g.limit);
      if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'info');
      g.scanning = true;
      if (S.page === 'golden') render();
    };
    $('gd-clear').onclick = async () => {
      const yes = await confirmAsync('确认', '清空全部金句？手动添加的也会一起清掉。', '清空', true);
      if (!yes) return;
      const res = await W().clear_golden();
      if (res && res.golden_tip) S.goldenTip = res.golden_tip;
      S.ui.goldenSel = [];
      switchPage('golden');
    };
    $('gd-add').onclick = addGolden;
    $('gd-new').onkeydown = (e) => { if (e.key === 'Enter' && !e.isComposing) addGolden(); };

    if ($('gd-sel-all')) $('gd-sel-all').onchange = (e) => {
      S.ui.goldenSel = e.target.checked ? g.rows.map((r) => r.id) : [];
      render();
    };
    if ($('gd-batch-on')) $('gd-batch-on').onclick = () => goldenBatch('on');
    if ($('gd-batch-off')) $('gd-batch-off').onclick = () => goldenBatch('off');
    if ($('gd-batch-del')) $('gd-batch-del').onclick = () => goldenBatch('del');

    $('gd-list').onchange = (e) => {
      const cb = e.target.closest('.gd-pick');
      if (!cb) return;
      const gid = Number(cb.dataset.id);
      const cur = new Set(S.ui.goldenSel || []);
      if (cb.checked) cur.add(gid); else cur.delete(gid);
      S.ui.goldenSel = [...cur];
      render();
    };
    $('gd-list').onclick = async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const gid = Number(btn.dataset.id);
      const act = btn.dataset.act;
      if (act === 'toggle') {
        const res = await W().toggle_golden(gid);
        if (res && res.golden_tip) S.goldenTip = res.golden_tip;
        switchPage('golden');
      } else if (act === 'del') {
        const res = await W().delete_golden(gid);
        if (res && res.golden_tip) S.goldenTip = res.golden_tip;
        S.ui.goldenSel = (S.ui.goldenSel || []).filter((x) => x !== gid);
        switchPage('golden');
      } else if (act === 'copy') {
        const r = await W().copy_text(btn.dataset.phrase || '');
        if (r && r.ok) toast('金句已复制到剪贴板');
        else alertMsg('复制失败', esc(r ? r.msg : ''), 'error');
      }
    };
  },
};

async function goldenBatch(kind) {
  const ids = (S.ui.goldenSel || []).slice();
  if (!ids.length) return;
  if (kind === 'del') {
    const yes = await confirmAsync('确认删除', `删除选中的 ${ids.length} 条金句？手动添加的也会一起删掉。`, '删除', true);
    if (!yes) return;
    for (const id of ids) {
      const res = await W().delete_golden(id);
      if (res && res.golden_tip) S.goldenTip = res.golden_tip;
    }
    toast(`已删除 ${ids.length} 条金句`);
  } else {
    const want = kind === 'on';
    let n = 0;
    for (const id of ids) {
      const row = (S.golden.rows || []).find((r) => r.id === id);
      if (!row || !!row.enabled === want) continue;
      const res = await W().toggle_golden(id);
      if (res && res.golden_tip) S.goldenTip = res.golden_tip;
      n += 1;
    }
    toast(n ? `已${want ? '启用' : '停用'} ${n} 条金句` : '选中的金句状态已是目标状态');
  }
  S.ui.goldenSel = [];
  switchPage('golden');
}

function goldenCardHtml(row) {
  const enabled = !!row.enabled;
  const picked = (S.ui.goldenSel || []).includes(row.id);
  let meta = `${row.copy_count || 0} 条文案 · 共 ${row.total_hits || 0} 次`;
  if (row.source_type === 'manual') meta += ' · 手动添加';
  return `<div class="golden-card ${enabled ? '' : 'disabled'}">
    <div class="top">
      <label class="check gcheck"><input type="checkbox" class="gd-pick" aria-label="选择金句：${esc(short(row.phrase || '', 20))}" data-id="${row.id}" ${picked ? 'checked' : ''}></label>
      <span class="phrase">${esc(row.phrase || '')}</span>
      <span class="meta">${esc(meta)}</span>
    </div>
    <div class="ops">
      <button type="button" class="small" data-act="toggle" data-id="${row.id}">${enabled ? '停用' : '启用'}</button>
      <button type="button" class="small" data-act="copy" data-phrase="${esc(row.phrase || '')}">复制</button>
      <button type="button" class="small ghost ghost-danger right" data-act="del" data-id="${row.id}">删除</button>
    </div>
  </div>`;
}

async function addGolden() {
  const el = $('gd-new');
  const phrase = (el ? el.value : '').trim();
  if (!phrase) return;
  const res = await W().add_golden(phrase);
  if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
  if (res.golden_tip) S.goldenTip = res.golden_tip;
  switchPage('golden');
}

function handleGoldenDone(d) {
  S.golden.scanning = false;
  if (!d || !d.ok) {
    if (S.page === 'golden') render();
    return alertMsg('扫描失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
  }
  if (d.golden_tip) S.goldenTip = d.golden_tip;
  refreshStats();
  if (S.page === 'golden') switchPage('golden');
  alertMsg('扫描完成',
    `扫描了 ${d.scanned} 条文案，得到 ${d.golden} 条金句。<br>停用不想用的，创作时勾选「附带金句」即可注入。`);
}

/* ================= 页面 8：生成记录 ================= */
const Pages_history = {
  async load() {
    S.his.rows = (await W().list_generations()) || [];
    if (S.his.selected) {
      const hit = S.his.rows.find((r) => r.id === S.his.selected);
      if (!hit) { S.his.selected = null; S.his.detail = null; }
    }
    if (!S.his.selected && S.his.rows.length) {
      await loadGenerationDetail(S.his.rows[0].id);
    }
  },
  html() {
    const h = S.his;
    const d = h.detail;
    return `
    <div class="page">
      <div class="pg-head">
        <h1>生成记录</h1>
        <div class="pg-actions">
          <button type="button" id="his-refresh">刷新</button>
          <button type="button" id="his-clear" class="ghost ghost-danger">清空记录</button>
        </div>
      </div>
      <div class="split">
        <div class="side-card" role="listbox" aria-label="生成记录列表">
          ${h.rows.length ? h.rows.map((r) => {
            const tag = r.ok ? '成功' : '失败';
            const act = r.id === h.selected;
            const label = `${(r.created_at || '').slice(5, 16)}  ${tag}  ${short(r.requirement || '', 16)}`;
            return `<button type="button" class="his-row ${act ? 'active' : ''} ${r.ok ? '' : 'fail'}" aria-current="${act ? 'true' : 'false'}" data-id="${r.id}">${esc(label)}</button>`;
          }).join('') : '<div class="empty">暂无生成记录</div>'}
        </div>
        <div class="edit-card" id="his-detail">
          ${d && d.id ? genDetailHtml(d)
            : '<div class="empty-state" style="width:100%"><b>还没选中记录</b>点左侧任一条记录，查看这次生成的完整信息。</div>'}
        </div>
      </div>
    </div>`;
  },
  bind() {
    const h = S.his;
    $('his-refresh').onclick = () => switchPage('history');
    $('his-clear').onclick = async () => {
      const yes = await confirmAsync('确认', '清空全部生成记录？文案库不受影响。', '清空', true);
      if (!yes) return;
      await W().clear_generations();
      h.selected = null; h.detail = null;
      switchPage('history');
    };
    const bindCopy = (id, text, okMsg) => {
      const el = $(id); if (!el) return;
      el.onclick = async () => {
        const r = await W().copy_text(text || '');
        if (r && r.ok) toast(okMsg); else alertMsg('复制失败', esc(r ? r.msg : ''), 'error');
      };
    };
    if (h.detail && h.detail.id) {
      bindCopy('his-copy-result', h.detail.result || '', '生成结果已复制到剪贴板');
      bindCopy('his-copy-req', h.detail.requirement || '', '需求已复制到剪贴板');
    }
    document.querySelectorAll('.his-row[data-id]').forEach((b) => {
      b.onclick = async () => {
        await loadGenerationDetail(Number(b.dataset.id));
        if (S.page === 'history') render();
      };
    });
  },
};

async function loadGenerationDetail(gid) {
  S.his.selected = gid;
  S.his.detail = (await W().get_generation(gid)) || null;
}

function genDetailHtml(row) {
  const filters = row.filters_obj || {};
  const fparts = Object.entries(filters).filter(([, v]) => v).map(([k, v]) => `${k}=${v}`);
  const refIds = row.ref_ids_list || [];
  return `
    <div class="gd-sec">
      <div class="gd-sec-head"><h3>生成概览</h3><span class="grow"></span><span class="hint">#${row.id || ''}</span></div>
      <div class="gd-kv">
        <span>时间：<b>${esc(row.created_at || '—')}</b></span>
        <span>模型：<b>${esc(row.model || '—')}</b></span>
        <span>状态：<b class="${row.ok ? 'st-ok' : 'st-fail'}">${row.ok ? '成功' : '失败'}</b></span>
        <span>耗时：<b>${row.elapsed_ms || 0} ms</b></span>
        <span>tokens：<b>${row.tokens_in || 0} in / ${row.tokens_out || 0} out</b></span>
      </div>
    </div>
    <div class="gd-sec">
      <div class="gd-sec-head"><h3>创作要求</h3><span class="grow"></span><button type="button" class="small" id="his-copy-req">复制需求</button></div>
      <pre class="gd-text">${esc(row.requirement || '（没填需求）')}</pre>
      ${(fparts.length || refIds.length) ? `<div class="gd-kv" style="margin-top:6px">
        ${fparts.length ? `<span>筛选条件：<b>${esc(fparts.join('  '))}</b></span>` : ''}
        ${refIds.length ? `<span>参考文案 ID：<b>${esc(JSON.stringify(refIds))}</b></span>` : ''}
      </div>` : ''}
    </div>
    <div class="gd-sec">
      <div class="gd-sec-head"><h3>生成结果</h3><span class="grow"></span><button type="button" class="small" id="his-copy-result">复制结果</button></div>
      <pre class="gd-text ${row.result ? '' : 'muted'}">${esc(row.result || '(无结果)')}</pre>
      ${row.error ? `<div class="gd-sec-head" style="margin-top:10px"><h3>错误信息</h3></div><pre class="gd-text err">${esc(row.error)}</pre>` : ''}
    </div>`;
}

/* ================= 页面 9：AI 设置 ================= */
const Pages_settings = {
  async load() {
    S.set = (await W().get_settings()) || null;
  },
  html() {
    const s = S.set;
    if (!s) return '<div class="page"><div class="empty">加载中…</div></div>';
    return `
    <div class="page">
      <div class="pg-head"><h1>AI 设置</h1></div>
      <div class="card set-card">
        <label for="set-base" data-tip="大模型接口地址。DeepSeek 填 https://api.deepseek.com，其它兼容 OpenAI 接口的服务填各自的地址">Base URL</label>
        <input type="text" id="set-base" value="${esc(s.base_url || '')}" placeholder="https://api.deepseek.com" spellcheck="false" autocomplete="off">
        <label for="set-model" data-tip="模型名。DeepSeek 用 deepseek-chat；火山方舟要填 Endpoint ID">模型名称</label>
        <input type="text" id="set-model" value="${esc(s.model || '')}" placeholder="deepseek-chat" spellcheck="false" autocomplete="off">
        <label for="set-key" data-tip="接口密钥。保存后用 Windows 账户加密存在本地，输入框不会再显示原文；留空表示不改">API Key</label>
        <input type="password" id="set-key" placeholder="留空则不修改" value="" autocomplete="new-password" aria-describedby="set-key-tip">
        <div class="sub-hint" id="set-key-tip">${esc(s.key_tip || '')}</div>
        <div class="set-nums">
          <div><label for="set-temp" data-tip="0 最稳定、最保守；拆解建议 0.3，创作建议 0.7-0.9。越高越发散，也越容易胡说">Temperature</label><input type="text" id="set-temp" inputmode="decimal" value="${esc(s.temperature || '')}"></div>
          <div><label for="set-max" data-tip="单次回答最多输出多少 token。写长了被截断就把它调大，比如 4000 / 8000">最大输出</label><input type="text" id="set-max" inputmode="numeric" value="${esc(s.max_tokens || '')}"></div>
          <div><label for="set-timeout" data-tip="一次请求最多等多久（秒）。网络慢或一次生成很多条时调大，比如 90 / 180">超时（秒）</label><input type="text" id="set-timeout" inputmode="numeric" value="${esc(s.timeout || '')}"></div>
        </div>
        <div class="bar-row">
          <button type="button" id="set-save" class="primary" data-tip="保存并立即生效，不用关窗口">保存设置</button>
          <button type="button" id="set-test" data-tip="用当前填的地址 / Key / 模型发一个很小的请求，确认能不能正常调通">测试连接</button>
          <span class="grow"></span>
          <span class="hint" id="set-status" aria-live="polite"></span>
          <button type="button" id="set-clear" class="ghost ghost-danger" data-tip="删掉本地保存的 Key，之后要重新填才能调用 AI">清除 Key</button>
        </div>
      </div>
      <div class="set-tip">说明

· API Key 用 Windows DPAPI 加密后存在本地数据库，绑定当前 Windows 账户，
  换电脑或换账户需要重新填写，不会写入 config.json（避免被主程序覆盖）。

· 任何兼容 OpenAI 接口的服务都能接：DeepSeek / 豆包火山方舟 / 通义 DashScope
  / 智谱 / OpenAI / 本地 Ollama。

· DeepSeek 填 https://api.deepseek.com，模型 deepseek-chat 即可。
  火山方舟需要在模型名里填 Endpoint ID。

· 温度越低越稳定（拆解建议 0.3），越高越发散（创作建议 0.7-0.9）。</div>
    </div>`;
  },
  bind() {
    if (!S.set) return;
    const collect = () => ({
      base_url: $('set-base').value.trim(),
      model: $('set-model').value.trim(),
      api_key: $('set-key').value.trim(),
      temperature: $('set-temp').value.trim(),
      max_tokens: $('set-max').value.trim(),
      timeout: $('set-timeout').value.trim(),
    });
    $('set-save').onclick = async () => {
      const res = await W().save_settings(collect());
      if (!res || !res.ok) return alertMsg('保存失败', esc(res ? res.msg : ''), 'warning');
      S.set = res.settings || S.set;
      toast('配置已保存并生效');
      switchPage('settings');
    };
    $('set-clear').onclick = async () => {
      const yes = await confirmAsync('确认', '清除已保存的 API Key？', '清除', true);
      if (!yes) return;
      const res = await W().clear_key();
      if (!res || !res.ok) return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
      S.set = res.settings || S.set;
      switchPage('settings');
    };
    $('set-test').onclick = async () => {
      $('set-status').textContent = '测试中…';
      const res = await W().test_connection(collect());
      if (!res || !res.ok) {
        $('set-status').textContent = '';
        return alertMsg('提示', esc(res ? res.msg : ''), 'warning');
      }
    };
  },
};

function handleTestDone(d) {
  const st = $('set-status');
  if (!d || !d.ok) {
    if (st) st.textContent = '连接失败';
    return alertMsg('连接失败', esc(d ? (d.error || d.msg || '') : ''), 'error');
  }
  if (d.conn_ok) {
    if (st) st.textContent = '连接成功';
    alertMsg('连接成功', esc(d.msg || ''));
  } else {
    if (st) st.textContent = '连接失败';
    alertMsg('连接失败', esc(d.msg || ''), 'error');
  }
}

/* ================= 页面注册表 ================= */
const PAGES = {
  library: Pages_library,
  generate: Pages_generate,
  analyze: Pages_analyze,
  prompts: Pages_prompts,
  products: Pages_products,
  compliance: Pages_compliance,
  golden: Pages_golden,
  history: Pages_history,
  settings: Pages_settings,
};
