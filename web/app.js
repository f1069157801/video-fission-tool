/* ============================================================
   V13.3 主界面逻辑：与 core.py / webui.py 对接
   新增：本次拼接预览（片段带）、每行生成状态、亮/暗皮肤、轻提示
   ============================================================ */
const $ = (id) => document.getElementById(id);
const W = () => window.pywebview.api;

let APP = null;
let DIRS = [];
let DIRSINFO = {};
let RUNNING = false;
let ANALYZE = null;        // 最近一次扫描结果
let CUSTOM = [];           // 自定义公式：英文类型数组
let PREVIEW = null;        // 最近一次拼接预览 {total, wanted, combos:[{i,dur,name,segs:[{k,t,n,d}]}], stats, ...}
let PREVIEW_PENDING = false;
let PV_TOKEN = 0;
let _pvKey = '';           // 影响拼接预览的配置快照（仅拼接方式 + 数量）
let _pvDirty = false;      // 配置变了、新预览还没回来
const PV_KEYS = ['count', 'mode', 'min', 'max', 'seg', 'formula_type', 'type_limit', 'opener_only',
  'dedup_by_project', 'profile_id'];
function previewKey(cfg) {
  // profile_id 只在「去重只算同一项目」打开时才影响排布，平时切换档案下拉不该触发重排
  return JSON.stringify(PV_KEYS.map((k) => (k === 'profile_id'
    ? (cfg.dedup_by_project ? (cfg.profile_id || '') : '')
    : cfg[k])).concat([cfg.custom_formula || []]));
}
let ITEM_STATE = {};       // 行号 → pending|run|ok|fail|stop
let DONE_N = 0;
let THEME = 'dark';
let LOG_OPEN = false;
let MISSING_OPEN = false;
let ARCHIVES = { projects: [], last_active: '' };   // 项目档案列表（data/projects.json）
let ARCH_SEL = '';         // 当前选中的档案 id
let PRECHECK = null;       // 最近一次生成前检查结果 {date_fix, sources, warnings, out}
let _dlgCancel = null;     // 弹窗被关掉（X / 遮罩）时调用的回调，让等待中的 Promise 结束

/* 类型 → 颜色（克制和谐的剪辑轨道色系） */
const TYPE_COLOR = {
  opener: '#e5a93c',
  gift: '#9b87f5',
  promo: '#ef6b82',
  speech_promo: '#e8799b',
  speech_mechanism: '#38bdf8',
  speech_gift: '#a78bfa',
  seed: '#4cc38a',
  mechanism: '#2dd4bf',
  nostalgia: '#d4a74a',
  celebrity: '#f0945a',
  normal: '#7b8aa0',
};

const ICON_SUN = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const ICON_MOON = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';

/* ---------------- 工具 ---------------- */
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function typeColor(k) { return TYPE_COLOR[k] || '#7f93ab'; }

function hexA(hex, a) {
  const n = parseInt(String(hex).slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

function typeCn(k) {
  return (APP && APP.type_cn && APP.type_cn[k]) || k;
}

function typeColorByLabel(label) {
  if (TYPE_COLOR[label]) return TYPE_COLOR[label];
  const map = (APP && APP.type_cn) || {};
  for (const [k, v] of Object.entries(map)) {
    if (v === label) return typeColor(k);
  }
  const fallback = {
    '开头': 'opener', '赠品': 'gift', '促销': 'promo',
    '口播促销': 'speech_promo', '口播机制': 'speech_mechanism', '口播赠品': 'speech_gift',
    '种草': 'seed', '机制': 'mechanism', '怀旧': 'nostalgia', '明星背书': 'celebrity',
  };
  return fallback[label] ? typeColor(fallback[label]) : '#7b8aa0';
}

function fmtSize(bytes) {
  if (!bytes) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(1)) + ' ' + u[i];
}

function splitPath(p) { return String(p).replace(/\\/g, '/').split('/').filter(Boolean); }
function baseName(p) { const a = splitPath(p); return a.length ? a[a.length - 1] : String(p); }
function parentShort(p) { const a = splitPath(p); return a.length >= 2 ? a[a.length - 2] : ''; }
function shortTailPath(p, keep = 3) {
  const parts = splitPath(p);
  if (parts.length <= keep) return String(p || '');
  return '…\\' + parts.slice(-keep).join('\\');
}

function setRadio(name, value) {
  const el = document.querySelector(`input[name="${name}"][value="${value}"]`);
  if (el) el.checked = true;
}
function getRadio(name) {
  const el = document.querySelector(`input[name="${name}"]:checked`);
  return el ? el.value : '';
}

function setSelect(sel, val) {
  val = String(val);
  if (![...sel.options].some((o) => o.value === val)) {
    const o = document.createElement('option');
    o.value = val; o.textContent = val;
    sel.appendChild(o);
  }
  sel.value = val;
}

/* ---------------- 轻提示 ---------------- */
function toast(msg, kind = 'ok') {
  const box = $('toast-box');
  if (!box) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind === 'warn' ? ' warn' : kind === 'err' ? ' err' : '');
  el.textContent = String(msg ?? '');
  box.appendChild(el);
  while (box.childElementCount > 4) box.removeChild(box.firstChild);
  setTimeout(() => {
    el.style.transition = 'opacity .25s';
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 280);
  }, 2400);
}

/* ---------------- 皮肤 ---------------- */
function applyTheme(t) {
  THEME = (t === 'light') ? 'light' : 'dark';
  document.documentElement.dataset.theme = THEME;
  try { localStorage.setItem('xf_theme', THEME); } catch (e) {}
  const icon = $('theme-icon');
  const btn = $('btn-theme');
  if (icon) icon.innerHTML = THEME === 'dark' ? ICON_SUN : ICON_MOON;
  if (btn) btn.setAttribute('data-tip', THEME === 'dark' ? '切换到亮色皮肤' : '切换到暗色皮肤');
}

async function toggleTheme() {
  applyTheme(THEME === 'dark' ? 'light' : 'dark');
  try { await W().save_state(collectCfg(), DIRS, THEME); } catch (e) {}
  toast(THEME === 'light' ? '已切换为亮色皮肤' : '已切换为暗色皮肤');
}

// 两个窗口共用 config.json：切回窗口焦点时立即同步，后台低频兜底（后端按 mtime 缓存，不反复读盘）
function startThemeSync() {
  const sync = async () => {
    try {
      const t = await W().get_theme();
      if (t && t !== THEME) applyTheme(t);
    } catch (e) {}
  };
  window.addEventListener('focus', sync);
  setInterval(sync, 4000);
}

/* ---------------- 悬浮说明 ---------------- */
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

/* ---------------- 事件（Python 推过来） ---------------- */
window.__onEvents = function (events) {
  for (const ev of events) {
    const h = handlers[ev.kind];
    if (h) { try { h(ev.data); } catch (e) { console.error(e); } }
  }
};

const handlers = {
  status: (t) => { $('status-text').textContent = t || ''; },
  progress: (v) => setProgress(v),
  update_available: (d) => showUpdateAvailable(d),
  progress_detail: (d) => {
    if (!d) { $('status-detail').textContent = ''; return; }
    const parts = [`第 ${d.cur}/${d.total} 条`];
    if (d.remain) parts.push('剩余 ' + d.remain);
    $('status-detail').textContent = parts.join(' · ');
  },
  log: (msg) => appendLog(String(msg ?? '')),
  tool_progress: (d) => renderToolsProgress(d),
  tools_ready: (d) => { finishTools(d && d.encoder); },
  update_progress: (d) => renderUpdateProgress(d),
  update_ready: (d) => {
    const el = $('upd-status');
    if (el) el.textContent = `更新包已就绪${d && d.version ? '（' + d.version + '）' : ''}，程序即将退出并自动重启完成更新…`;
  },
  preview_rows: (d) => {
    // 只改了文件名相关设置，后端不重排组合，这里同步刷新预览里的文件名
    if (!PREVIEW || !d || !Array.isArray(d.combos)) return;
    PREVIEW.combos = d.combos;
    renderStrip();
  },
  dialog: (d) => openDialog(d.title, `<div style="white-space:pre-wrap">${esc(d.msg)}</div>`, d.level),
  analyze_start: () => {
    $('btn-scan').disabled = true;
    $('est-line').textContent = '扫描中…';
  },
  analyze_done: (d) => {
    $('btn-scan').disabled = false;
    ANALYZE = (d && !d.error) ? d : null;
    renderAnalyze(d || {});
    if (ANALYZE && !ANALYZE.empty) requestPreview();
    else _pvDirty = false;
    refreshPrecheckQuiet();
  },
  item: (d) => handleItem(d),
  done: () => {
    RUNNING = false;
    setRunning(false);
    document.querySelectorAll('.prow[data-state="run"]').forEach((row) => {
      const i = Number(row.dataset.i);
      if (ITEM_STATE[i] === 'run') { ITEM_STATE[i] = 'stop'; updateRowState(i); }
    });
    if (!DIRS.length) return;
    // 历史变了，等一会儿按新历史重新排下一批预览（先让人看到本次结果）
    clearTimeout(handlers._pv_t);
    handlers._pv_t = setTimeout(() => { if (!RUNNING) scan(true); }, 1800);
  },
};

/* ---------------- 初始化 ---------------- */
let _initStarted = false;
function _bootInit() {
  if (_initStarted) return;
  _initStarted = true;
  init();
}
if (window.pywebview && window.pywebview.api) {
  _bootInit();
} else {
  window.addEventListener('pywebviewready', _bootInit);
}

async function init() {
  try {
    let t0 = 'dark';
    try { t0 = localStorage.getItem('xf_theme') || 'dark'; } catch (e) {}
    applyTheme(t0);

    const data = await W().get_init();
    APP = data;
    DIRS = Array.isArray(data.dirs) ? data.dirs.slice() : [];
    CUSTOM = Array.isArray(data.custom_formula) ? data.custom_formula.slice() : [];

    applyTheme(data.theme || t0);
    $('app-title').textContent = data.app.name;
    $('app-version').textContent = data.app.version;
    document.title = `${data.app.name} ${data.app.version}`;

    initTooltip();
    applyCfg(data.cfg || {});
    setArchives(data.projects || { projects: [], last_active: '' });
    renderCustom();
    _pvKey = previewKey(collectCfg());
    renderDirs();
    refreshDirs();
    renderEncoder(data.encoder);
    bind();
    syncModePanels();
    syncFormulaDesc();
    syncHeaders();
    resetStats();

    await W().frontend_ready();
    window.__inited = true;
    startThemeSync();
    // 启动后静默检查新版本：有新版就弹「发现新版本（立即更新 / 暂不更新）」；不阻塞界面
    setTimeout(() => { try { W().check_update_silent(); } catch (e) {} }, 1500);
    const toolsReady = await checkToolsGate();
    if (toolsReady && DIRS.length) scan(true);
  } catch (e) {
    console.error(e);
    appendLog('初始化失败: ' + e);
  }
}

function applyCfg(c) {
  $('out-dir').value = c.output || '';
  $('project').value = c.project || '项目';
  $('count').value = c.count ?? 4;

  setRadio('mode', c.mode || 'time');
  $('min-dur').value = c.min ?? 120;
  $('max-dur').value = c.max ?? 200;
  $('seg-count').value = c.seg ?? 4;
  $('type-limit').checked = !!c.type_limit;
  $('opener-only').checked = !!c.opener_only;

  setRadio('format', c.format || 'smart');
  setSelect($('res'), c.res || '1920x1080');
  setSelect($('fps'), c.fps || '30');
  $('formula-type').value = c.formula_type || 'A';

  $('enable-speed').checked = !!c.enable_speed;
  $('enable-crop').checked = !!c.enable_crop;
  $('enable-bgm').checked = !!c.enable_bgm;

  setRadio('naming', c.naming_mode || 'default');
  $('name-with-type').checked = !!c.name_with_type;
  $('dedup-by-project').checked = !!c.dedup_by_project;
  syncNaming();
}

function renderEncoder(enc) {
  const map = {
    nvenc: '编码器：NVIDIA GPU (NVENC)',
    qsv: '编码器：Intel GPU (QSV)',
    amf: '编码器：AMD GPU (AMF)',
    cpu: '编码器：CPU (libx264)',
  };
  $('encoder-info').textContent = map[enc] || ('编码器：' + (enc || '未知'));
}

/* ---------------- 表单 ---------------- */
function collectCfg() {
  return {
    output: $('out-dir').value.trim(),
    project: $('project').value.trim(),
    count: Number($('count').value) || 1,
    mode: getRadio('mode') || 'time',
    min: Number($('min-dur').value) || 120,
    max: Number($('max-dur').value) || 200,
    seg: Number($('seg-count').value) || 4,
    format: getRadio('format') || 'smart',
    res: $('res').value,
    fps: $('fps').value,
    formula_type: $('formula-type').value,
    custom_formula: CUSTOM.slice(),
    enable_speed: $('enable-speed').checked,
    enable_crop: $('enable-crop').checked,
    enable_bgm: $('enable-bgm').checked,
    type_limit: $('type-limit').checked,
    opener_only: $('opener-only').checked,
    naming_mode: getRadio('naming') || 'default',
    name_with_type: $('name-with-type').checked,
    dedup_by_project: $('dedup-by-project').checked,
    profile_id: currentArchiveId(),
  };
}

function syncHeaders() {
  const c = collectCfg();
  const modeTxt = c.mode === 'seg' ? `段数模式 · 每条 ${c.seg} 段`
    : c.mode === 'time' ? `时长模式 · ${c.min}~${c.max} 秒`
    : ('公式 · ' + ({ A: '公式 A', B: '公式 B', CUSTOM: '自定义' }[c.formula_type] || ''));
  $('mode-meta').textContent = modeTxt;
  $('naming-meta').textContent = ({ default: '默认命名', full: '完整命名', smart: '智能命名' }[c.naming_mode] || '') + ` · ${c.count} 条`;
  $('out-meta').textContent = `${c.res} · ${c.fps}fps`;
  if (!PREVIEW) $('foot-total').textContent = c.count;
}

function syncModePanels() {
  const mode = getRadio('mode') || 'time';
  document.querySelectorAll('.mode-panel').forEach((p) => {
    p.classList.toggle('hidden', p.dataset.mode !== mode);
  });
  // 「仅限开头素材在开头」只管时长 / 段数模式，公式化里用不到，置灰
  const op = $('opener-only');
  if (op) {
    const off = mode === 'formula';
    op.disabled = off;
    const row = $('opener-only-row');
    if (row) row.classList.toggle('muted', off);
  }
}

function syncNaming() {
  const isSmart = getRadio('naming') === 'smart';
  $('name-with-type').disabled = !isSmart;
}

/* ---------------- 自定义公式 ---------------- */
function renderCustom() {
  const box = $('cf-list');
  if (!box) return;
  $('cf-count').textContent = `共 ${CUSTOM.length} 段`;
  const opts = (APP && APP.formula_options) || [];
  box.innerHTML = CUSTOM.map((t, i) => `
    <div class="cf-row">
      <span class="no">第${i + 1}段</span>
      <select data-i="${i}">
        ${opts.map(([cn, en]) => `<option value="${en}" ${en === t ? 'selected' : ''}>${esc(cn)}</option>`).join('')}
      </select>
      <button class="cf-del" data-i="${i}" data-tip="从公式里删掉这一段">×</button>
    </div>`).join('');
  box.querySelectorAll('select').forEach((s) => {
    s.onchange = () => { CUSTOM[Number(s.dataset.i)] = s.value; afterCustomChange(); };
  });
  box.querySelectorAll('.cf-del').forEach((b) => {
    b.onclick = () => { CUSTOM.splice(Number(b.dataset.i), 1); renderCustom(); afterCustomChange(); };
  });
}

function afterCustomChange() {
  syncFormulaDesc();
  onCfgChanged();
}

function syncFormulaDesc() {
  const fd = $('formula-desc');
  if (!fd || !APP) return;
  const ft = $('formula-type').value;
  const isCustom = ft === 'CUSTOM';
  $('cf-editor').classList.toggle('hidden', !isCustom);
  $('btn-formula-help').classList.toggle('hidden', isCustom);
  if (!isCustom) $('formula-help').classList.add('hidden');

  let names = [];
  if (ft === 'A') names = APP.formula_a || [];
  else if (ft === 'B') names = APP.formula_b || [];
  else names = CUSTOM.map((en) => (APP.type_cn && APP.type_cn[en]) || en);

  fd.textContent = names.length
    ? ('结构：' + names.join(' → '))
    : '（还没有自定义公式，请在下面添加结构段）';
}

function formulaHelpText(ft) {
  if (ft === 'B') {
    return '推荐公式结构：\n\n开头 → 赠品 → 促销 →\n口播促销 → 口播机制 → 口播赠品 →\n种草 → 明星背书 → 机制\n\n说明：\n• 三段口播会强制连续出现\n• 每个结构位仅允许对应类型素材\n• 新增明星背书结构位\n• 自动进行组合去重与相似度限制\n\n素材命名关键词：\n开头 / 赠品 / 促销 / 口播促销 / 口播机制 / 口播赠品 / 种草 / 明星背书 / 机制\nnormal 仅普通模式使用';
  }
  return '推荐公式结构：\n\n开头 → 赠品 → 促销 →\n口播促销 → 口播机制 → 口播赠品 →\n种草 → 机制\n\n说明：\n• 三段口播会强制连续出现\n• 每个结构位仅允许对应类型素材\n• 自动进行组合去重与相似度限制\n\n素材命名关键词：\n开头 / 赠品 / 促销 / 口播促销 / 口播机制 / 口播赠品 / 种草 / 机制\nnormal 仅普通模式使用';
}

function toggleFormulaHelp() {
  const box = $('formula-help');
  const btn = $('btn-formula-help');
  if (!box.classList.contains('hidden')) {
    box.classList.add('hidden');
    btn.textContent = '查看公式说明';
    btn.setAttribute('aria-expanded', 'false');
    return;
  }
  box.textContent = formulaHelpText($('formula-type').value);
  box.classList.remove('hidden');
  btn.textContent = '收起公式说明';
  btn.setAttribute('aria-expanded', 'true');
}

/* ---------------- 素材目录 ---------------- */
function renderDirs() {
  const box = $('dir-list');
  $('dir-count').textContent = DIRS.length + ' 个';

  if (!DIRS.length) {
    box.innerHTML = '<div class="dir-empty">还没有添加素材目录（点下面的按钮添加）</div>';
    guardNothing();
    return;
  }
  box.innerHTML = DIRS.map((p, i) => {
    const inf = DIRSINFO[p] || { exists: true, is_file: false };
    const exists = inf.exists !== false;
    const isFile = !!inf.is_file;
    const name = baseName(p);
    const parent = parentShort(p);
    let meta = '';
    if (!exists) meta = '路径不存在';
    else if (isFile) meta = '单文件';
    else {
      const cnt = (typeof inf.count === 'number') ? `${inf.count} 个文件` : '';
      meta = [cnt, parent].filter(Boolean).join(' · ');
    }
    return `
    <div class="dir-item ${exists ? '' : 'missing'}" title="${esc(p)}">
      <span class="path">${esc(name)}</span>
      ${meta ? `<span class="meta">${esc(meta)}</span>` : ''}
      <button class="del" data-i="${i}" data-tip="从列表里移除（不删文件）">×</button>
    </div>`;
  }).join('');

  box.querySelectorAll('.del').forEach((b) => {
    b.onclick = () => {
      DIRS.splice(Number(b.dataset.i), 1);
      renderDirs();
      refreshDirs();
      scheduleSave();
      if (DIRS.length) scan(true);
      else resetStats();
    };
  });
  guardNothing();
}

function guardNothing() {
  const missing = DIRS.filter((p) => DIRSINFO[p] && DIRSINFO[p].exists === false);
  const btn = $('btn-clean-missing');
  if (!btn) return;
  if (missing.length) {
    btn.classList.remove('hidden');
    btn.disabled = false;
    btn.textContent = `清理失效路径 (${missing.length})`;
  } else {
    btn.classList.add('hidden');
  }
}

async function refreshDirs() {
  if (!DIRS.length) { DIRSINFO = {}; renderDirs(); return; }
  try {
    const info = await W().check_dirs(DIRS) || [];
    DIRSINFO = {};
    info.forEach((i) => { DIRSINFO[i.path] = i; });
  } catch (e) { DIRSINFO = {}; }
  renderDirs();
}

async function cleanMissing() {
  const missing = DIRS.filter((p) => DIRSINFO[p] && DIRSINFO[p].exists === false);
  if (!missing.length) return;
  const tip = missing.slice(0, 8).map((m) => baseName(m)).join('\n');
  const more = missing.length > 8 ? `\n… 等共 ${missing.length} 项` : '';
  const html = `<div>以下路径当前访问不到，会从素材列表里移除（磁盘上的文件不会动）：</div>
    <pre>${esc(tip + more)}</pre>
    <div class="hint" style="margin-top:8px">提示：移动硬盘 / 网络盘拔掉时也会被判定为失效，清理后重新插上需要再添加一次。</div>
    <div class="dlg-actions">
      <button id="cm-cancel">取消</button>
      <button id="cm-ok" class="primary">清理</button>
    </div>`;
  openDialog('清理失效路径', html, 'warning');
  $('cm-cancel').onclick = closeDialog;
  $('cm-ok').onclick = () => {
    DIRS = DIRS.filter((p) => !(DIRSINFO[p] && DIRSINFO[p].exists === false));
    closeDialog();
    renderDirs();
    refreshDirs();
    scheduleSave();
    if (DIRS.length) scan(true);
    else resetStats();
  };
}

async function addDirs() {
  const got = await W().pick_dirs();
  if (!got || !got.length) return;
  for (const p of got) if (!DIRS.includes(p)) DIRS.push(p);
  renderDirs();
  refreshDirs();
  scheduleSave();
  scan();
}

async function addFiles() {
  const got = await W().pick_files();
  if (!got || !got.length) return;
  for (const p of got) if (!DIRS.includes(p)) DIRS.push(p);
  renderDirs();
  refreshDirs();
  scheduleSave();
  scan();
}

/* ---------------- 拖拽添加素材 ---------------- */
async function addPaths(paths) {
  if (!paths || !paths.length) return 0;
  let added = 0;
  for (const p of paths) {
    if (!DIRS.includes(p)) { DIRS.push(p); added++; }
  }
  if (!added) {
    toast('拖进来的路径已经在素材列表里了', 'warn');
    return 0;
  }
  renderDirs();
  refreshDirs();
  scheduleSave();
  scan();
  return added;
}

function initDropZone() {
  const overlay = $('drop-overlay');
  if (!overlay) return;
  let depth = 0;
  const hasFiles = (e) => {
    const dt = e.dataTransfer;
    if (!dt) return false;
    const types = dt.types ? Array.from(dt.types) : [];
    return types.includes('Files');
  };
  const hide = () => { depth = 0; overlay.classList.add('hidden'); };

  window.addEventListener('dragenter', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth += 1;
    overlay.classList.remove('hidden');
  });
  window.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = 'copy'; } catch (_) {}
  });
  window.addEventListener('dragleave', (e) => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (!depth) hide();
  });
  window.addEventListener('drop', async (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    hide();
    const files = e.dataTransfer.files;
    let sent = false;
    try {
      const wv = window.chrome && window.chrome.webview;
      if (wv && wv.postMessageWithAdditionalObjects) {
        // 把 File 对象本体交给 WebView2，Python 侧才能拿到完整路径
        wv.postMessageWithAdditionalObjects('FilesDropped', files);
        sent = true;
      }
    } catch (err) {
      console.error('postMessageWithAdditionalObjects failed', err);
    }
    if (!sent) {
      toast('当前环境拿不到拖进来文件的完整路径，请用「添加文件夹 / 添加文件」按钮', 'warn');
      return;
    }
    let paths = [];
    try { paths = (await W().add_dropped()) || []; } catch (err) { paths = []; }
    if (!paths.length) {
      toast('没拿到拖进来的文件路径（可能不是本地文件），请用按钮添加', 'warn');
      return;
    }
    const n = await addPaths(paths);
    if (n > 0) {
      appendLog(`拖入添加了 ${n} 个素材来源`);
      toast(`已添加 ${n} 个素材来源：${paths.slice(0, 2).map(baseName).join('、')}${paths.length > 2 ? ' 等' : ''}`);
    }
  });
}

/* ---------------- 扫描 / 统计 ---------------- */
async function scan(quiet) {
  if (!DIRS.length) {
    resetStats();
    if (!quiet) toast('还没有素材目录，先添加素材', 'warn');
    return;
  }
  $('btn-scan').disabled = true;
  await W().analyze(collectCfg(), DIRS);
}

/* 素材统计归零（清空素材目录 / 扫描为空时用） */
function resetStats(keepText) {
  ANALYZE = null;
  PREVIEW = null;
  PREVIEW_PENDING = false;
  _pvDirty = false;
  ITEM_STATE = {};
  DONE_N = 0;
  $('stat-valid').textContent = '0';
  $('stat-missing').textContent = '0';
  $('stat-missing').classList.remove('is-warn');
  $('stat-files').textContent = '0';
  $('stat-size').textContent = '0 B';
  $('est-line').textContent = '添加素材目录后自动统计';
  $('type-tags').innerHTML = '';
  MISSING_OPEN = false;
  $('btn-mat-detail').disabled = true;
  $('pg-done').textContent = '0';
  $('pg-total').textContent = '0';
  $('foot-done').textContent = '0';
  if (keepText) $('est-line').textContent = '添加素材目录后自动统计';
  renderStrip();
}

function renderAnalyze(d) {
  if (d.error) {
    $('est-line').textContent = '扫描出错，详情看日志';
    appendLog(d.error);
    return;
  }
  if (d.empty) {
    resetStats();
    if (DIRS.length) {
      $('est-line').textContent = '没有扫到视频文件';
      PREVIEW = { empty: true, combos: [], total: 0, hint: '素材目录里没有扫到视频文件' };
      renderStrip();
    }
    return;
  }

  $('stat-valid').textContent = d.valid;
  const missCount = (d.missing || []).length;
  const missEl = $('stat-missing');
  missEl.textContent = missCount;
  missEl.classList.toggle('is-warn', missCount > 0);
  $('stat-files').textContent = d.total_files;
  $('stat-size').textContent = fmtSize(d.size);

  const hText = String(d.health || '');
  const hCls = /危险|极低|不足/.test(hText) ? 'health-bad' : (/一般|警告|偏低|注意/.test(hText) ? 'health-warn' : 'health-ok');
  $('est-line').innerHTML =
    `预估可生成 <strong>${d.est}</strong> 条 · 单素材复用上限 <strong>${d.max_use}</strong>` +
    (hText ? ` · <span class="health-pill ${hCls}">${esc(hText)}</span><span class="health-desc">${esc(d.health_desc || '')}</span>` : '');

  renderTypeTags(d.type_count || {}, d.missing || []);
  $('btn-mat-detail').disabled = false;
}

function renderTypeTags(tc, missing) {
  const box = $('type-tags');
  if (!box) return;
  const tags = Object.entries(tc).map(([k, v]) => {
    const col = typeColorByLabel(k);
    return `<span class="type-tag"><i class="t-dot" style="background:${col}"></i>${esc(k)}<b>${v}</b></span>`;
  }).join('');

  let missHtml = '';
  if (missing && missing.length) {
    const tipList = missing.join('、');
    const toggleBtn = `<button type="button" class="type-tag miss-toggle ${MISSING_OPEN ? 'open' : ''}" id="btn-miss-toggle" aria-expanded="${MISSING_OPEN}" title="缺失类型：${esc(tipList)}">缺 ${missing.length} 类 <span class="chev" aria-hidden="true">${MISSING_OPEN ? '▴' : '▾'}</span></button>`;
    const detail = MISSING_OPEN
      ? missing.map((m) => `<span class="type-tag zero">缺 ${esc(m)}</span>`).join('')
      : '';
    missHtml = toggleBtn + detail;
  }

  box.innerHTML = tags + missHtml;
  const btn = $('btn-miss-toggle');
  if (btn) {
    btn.onclick = () => {
      MISSING_OPEN = !MISSING_OPEN;
      renderTypeTags(tc, missing);
    };
  }
}

/* ---------------- 素材明细（弹窗） ---------------- */
async function openMatDetail() {
  let rows = [];
  try { rows = (await W().get_material_detail()) || []; } catch (e) { rows = []; }
  if (!rows.length) { toast('还没有扫描结果', 'warn'); return; }
  const order = (APP && APP.formula_types) ? APP.formula_types : [];
  rows = rows.slice().sort((a, b) => {
    const ia = order.indexOf(a.type), ib = order.indexOf(b.type);
    if (ia !== ib) return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    return String(a.name).localeCompare(String(b.name));
  });
  const LIMIT = 500;
  const shown = rows.slice(0, LIMIT);
  const note = rows.length > LIMIT ? `<div class="hint" style="margin-bottom:6px">共 ${rows.length} 条素材，仅展示前 ${LIMIT} 条以保持流畅</div>` : '';
  let html = note + '<div class="mat-detail" tabindex="0" role="region" aria-label="素材明细表"><table><caption class="visually-hidden">素材明细表</caption><thead><tr><th scope="col">素材名称</th><th scope="col">类型</th><th scope="col" class="num">时长</th><th scope="col" class="num">权重</th></tr></thead><tbody>';
  for (const r of shown) {
    html += `<tr>
      <td class="nm" title="${esc(r.path || '')}">${esc(r.name)}</td>
      <td><span class="tp-pill">${esc(r.type)}</span></td>
      <td class="num">${esc(r.dur)}s</td>
      <td class="num">${esc(r.weight)}</td>
    </tr>`;
  }
  html += '</tbody></table></div>';
  html += `<div class="dlg-actions"><button type="button" id="md-close" autofocus>关闭</button></div>`;
  openDialog(`素材明细（${rows.length} 条）`, html, 'info', true);
  $('md-close').onclick = closeDialog;
}

/* ---------------- 本次拼接预览 ---------------- */
async function requestPreview() {
  if (!DIRS.length) { PREVIEW = null; _pvDirty = false; renderStrip(); return; }
  if (RUNNING) return;
  const my = ++PV_TOKEN;
  PREVIEW_PENDING = true;
  renderStrip();
  let res = null;
  try {
    res = await W().preview(collectCfg(), DIRS);
  } catch (e) {
    res = { error: String(e), combos: [], total: 0 };
  }
  if (my !== PV_TOKEN) return;      // 期间又发起了新的预览，丢弃过期结果
  PREVIEW_PENDING = false;
  PREVIEW = res || { error: '没有返回结果', combos: [], total: 0 };
  _pvDirty = false;
  DONE_N = 0;
  ITEM_STATE = {};
  $('pg-done').textContent = '0';
  $('foot-done').textContent = '0';
  // 同步最新的预估与复用上限到统计栏，避免与确认框/预览脱节
  if (PREVIEW && !PREVIEW.error && !PREVIEW.empty && typeof PREVIEW.est === 'number') {
    if (ANALYZE) {
      ANALYZE.est = PREVIEW.est;
      ANALYZE.max_use = PREVIEW.max_use;
      ANALYZE.health = PREVIEW.health;
      ANALYZE.health_desc = PREVIEW.health_desc;
    }
    const hText = String(PREVIEW.health || '');
    const hCls = /危险|极低|不足/.test(hText) ? 'health-bad' : (/一般|警告|偏低|注意/.test(hText) ? 'health-warn' : 'health-ok');
    $('est-line').innerHTML =
      `预估可生成 <strong>${PREVIEW.est}</strong> 条 · 单素材复用上限 <strong>${PREVIEW.max_use}</strong>` +
      (hText ? ` · <span class="health-pill ${hCls}">${esc(hText)}</span><span class="health-desc">${esc(PREVIEW.health_desc || '')}</span>` : '');
  }
  renderStrip();
}

function previewReason(p) {
  const st = (p && p.stats) || {};
  const entries = [
    ['opener', Number(st.opener || 0), '勾了「仅限开头素材在开头」，但没有可用的「开头」类型素材，或开头素材已经用满复用上限'],
    ['duration', Number(st.duration || 0), '时长凑不进设置的区间（素材太长或太短）'],
    ['history', Number(st.history || 0), '和以前生成过的组合重复了（可在「历史记录」里清空历史）'],
    ['similar', Number(st.hist_similar || 0) + Number(st.similar || 0), '组合相似度过高，素材种类还不够多'],
    ['overuse', Number(st.overuse || 0), '素材复用次数到上限了，补充同类素材'],
    ['exposure', Number(st.exposure || 0), '单个素材曝光率过高，增加素材总量'],
    ['invalid', Number(st.invalid || 0), '素材不足，凑不满每条段数或公式分类'],
    ['duplicate', Number(st.duplicate || 0), '可选的组合重复了，补充素材'],
  ].filter((x) => x[1] > 0).sort((a, b) => b[1] - a[1]);
  if (entries.length) return entries[0][2];
  return '按当前设置排不出组合，试试增加素材或放宽条件';
}

function previewSubtitle(cfg, p) {
  const parts = [];
  if (cfg.mode === 'seg') parts.push(`每条 ${cfg.seg} 段`);
  else if (cfg.mode === 'time') parts.push(`每条 ${cfg.min}~${cfg.max} 秒`);
  else parts.push('按公式结构位');
  if (cfg.mode !== 'formula') {
    parts.push(cfg.opener_only ? '首段必须是开头素材' : '首段优先用开头素材');
  }
  if (p.wanted && p.total < p.wanted) parts.push(`目标 ${p.wanted} 条，只能排出 ${p.total} 条`);
  return parts.join(' · ');
}

function showStripEmpty(html) {
  const empty = $('strip-empty');
  empty.innerHTML = html;
  empty.classList.remove('hidden');
  $('strip').classList.add('hidden');
}

function rowHtml(c) {
  const segs = c.segs || [];
  const maxD = Math.max(1, ...segs.map((s) => Number(s.d) || 1));
  const segHtml = segs.map((s) => {
    const col = typeColor(s.k);
    const flex = (0.6 + 0.9 * ((Number(s.d) || 1) / maxD)).toFixed(2);
    const durTxt = (s.d !== undefined && s.d !== null && s.d !== '') ? `${s.d}s` : '';
    return `<div class="seg" style="--c:${col};--ca:${hexA(col, .10)};flex:${flex}" title="${esc(s.t)} · ${esc(s.n)}${durTxt ? ' · ' + esc(durTxt) : ''}">
      <div class="seg-top"><span class="ty">${esc(s.t)}</span>${durTxt ? `<span class="sd">${esc(durTxt)}</span>` : ''}</div>
      <span class="nm">${esc(s.n)}</span>
    </div>`;
  }).join('');
  const idx = String(c.i).padStart(2, '0');
  return `<div class="prow" data-i="${c.i}" data-state="pending" title="${esc(c.name ? ('输出：' + c.name) : '')}">
    <span class="idx">${idx}</span>
    <div class="segs">${segHtml}</div>
    <div class="meta"><span class="tm">${esc(c.dur)}s</span><span class="st">排队</span></div>
  </div>`;
}

function renderStrip() {
  const strip = $('strip');
  const empty = $('strip-empty');
  const sub = $('strip-sub');
  const legend = $('legend');
  const cfg = collectCfg();

  strip.classList.remove('hidden');
  empty.classList.add('hidden');

  if (!DIRS.length) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    $('pg-total').textContent = '0';
    showStripEmpty('<b>还没有素材</b><span class="se-sub">在左边添加素材目录（或直接把文件夹拖进窗口），这里会按当前设置排出每条成片的拼接方案</span>');
    return;
  }
  if (!PREVIEW && PREVIEW_PENDING) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    showStripEmpty('正在排拼接方案…');
    return;
  }
  if (!PREVIEW) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    showStripEmpty('正在等待扫描结果…');
    return;
  }
  if (PREVIEW.error) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    showStripEmpty('排方案出错，详情看日志');
    return;
  }
  if (PREVIEW.empty) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    showStripEmpty(`<b>${esc(PREVIEW.hint || '没有可用素材')}</b>`);
    return;
  }
  if (!PREVIEW.combos || !PREVIEW.combos.length) {
    strip.innerHTML = '';
    legend.innerHTML = '';
    sub.textContent = '';
    $('pg-total').textContent = '0';
    showStripEmpty(`<b>按当前设置排不出组合</b><span class="se-sub">${esc(previewReason(PREVIEW))}</span>`);
    return;
  }

  strip.innerHTML = PREVIEW.combos.map(rowHtml).join('');
  sub.textContent = previewSubtitle(cfg, PREVIEW);

  const seen = [];
  PREVIEW.combos.forEach((c) => (c.segs || []).forEach((s) => {
    if (!seen.includes(s.k)) seen.push(s.k);
  }));
  legend.innerHTML = seen.map((k) =>
    `<span class="lg"><i style="background:${typeColor(k)}"></i>${esc(typeCn(k))}</span>`).join('');

  $('pg-total').textContent = PREVIEW.total;
  $('foot-total').textContent = PREVIEW.total;

  Object.keys(ITEM_STATE).forEach((k) => updateRowState(Number(k)));
}

function handleItem(d) {
  const i = Number(d.i);
  if (!i) return;
  const st = d.state === 'start' ? 'run'
    : d.state === 'ok' ? 'ok'
    : d.state === 'fail' ? 'fail' : 'stop';
  ITEM_STATE[i] = st;
  if (st === 'ok') {
    DONE_N += 1;
    $('pg-done').textContent = DONE_N;
    $('foot-done').textContent = DONE_N;
  }
  updateRowState(i, d.extra);
}

function updateRowState(i, extra) {
  const row = document.querySelector(`.prow[data-i="${i}"]`);
  if (!row) return;
  const st = ITEM_STATE[i] || 'pending';
  const visual = { run: 'run', ok: 'ok', fail: 'fail', stop: 'stop', pending: 'pending' }[st] || 'pending';
  row.dataset.state = visual;
  const el = row.querySelector('.st');
  if (el) el.textContent = { run: '生成中', ok: '✓ 完成', fail: '✗ 失败', stop: '已停止', pending: '排队' }[st] || '排队';
  if (st === 'ok' && extra) row.title = '输出：' + extra;
  if (st === 'fail' && extra) row.title = String(extra);
  if (st === 'run') { try { row.scrollIntoView({ block: 'nearest' }); } catch (e) {} }
}

/* ---------------- 生成 ---------------- */
function setProgress(v) {
  let p = Number(v) || 0;
  p = Math.max(0, Math.min(100, p));
  $('progress-bar').style.width = p + '%';
}

function setRunning(on) {
  $('btn-start').disabled = on;
  $('btn-stop').disabled = !on;
  $('btn-preview').disabled = on;
  $('btn-scan').disabled = on;
  // 生成期间锁定左栏配置，避免边生成边改配置引起竞态
  const sidebar = document.querySelector('.sidebar');
  if (sidebar) {
    sidebar.querySelectorAll('input, select, button').forEach((el) => {
      if (el.id === 'btn-start' || el.id === 'btn-stop') return;
      el.disabled = on;
    });
  }
}

function setLogOpen(open) {
  const box = $('log-box');
  const btn = $('btn-log-toggle');
  if (!box) return;
  LOG_OPEN = !!open;
  box.classList.toggle('collapsed', !LOG_OPEN);
  if (btn) {
    btn.textContent = LOG_OPEN ? '收起日志' : '展开日志';
    btn.setAttribute('aria-expanded', String(LOG_OPEN));
  }
  if (LOG_OPEN) box.scrollTop = box.scrollHeight;
}

function appendLog(msg) {
  const box = $('log-box');
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  const div = document.createElement('div');
  div.textContent = msg;
  const isErr = /❌|错误|失败|Error|Traceback/.test(msg);
  const isOk = /✅/.test(msg);
  if (isErr) div.className = 'line-err';
  else if (isOk) div.className = 'line-ok';
  box.appendChild(div);
  while (box.childElementCount > 600) box.removeChild(box.firstChild);
  if (atBottom) box.scrollTop = box.scrollHeight;
  const prev = $('log-preview');
  if (prev) {
    const oneLine = String(msg).replace(/\s+/g, ' ').trim();
    prev.textContent = oneLine || '空闲';
    prev.classList.toggle('is-err', isErr);
    prev.classList.toggle('is-ok', !isErr && isOk);
  }
}

function buildRulePreview(cfg) {
  const lines = [];
  const ok = (s) => lines.push(`<span class="ok">${esc(s)}</span>`);
  lines.push('当前规则：');

  if (cfg.mode === 'formula') {
    const names = cfg.formula_type === 'A' ? (APP.formula_a || [])
      : cfg.formula_type === 'B' ? (APP.formula_b || [])
      : CUSTOM.map((en) => (APP.type_cn && APP.type_cn[en]) || en);
    ok(`  每条固定 ${names.length} 段结构：${names.join(' → ')}`);
    lines.push(`  ✓ 每个结构位仅允许对应类型素材`);
  } else if (cfg.mode === 'seg') {
    ok(`  每条固定 ${cfg.seg} 段`);
    if (cfg.type_limit) {
      lines.push('  ✓ 类型限制：每种素材类型在一条里最多出现 1 次');
    } else {
      lines.push('  ✓ 随机模式：素材类型可以重复出现');
    }
    if (cfg.opener_only) {
      lines.push('  ✓ 仅限开头素材在开头：首段必须是「开头」素材，没有就不生成');
    } else {
      lines.push('  ✓ 随机排序，按权重点选；首段优先用开头素材');
    }
  } else {
    ok(`  时长模式：${cfg.min}s ~ ${cfg.max}s`);
    lines.push('  ✓ 按目标时长累积选材，凑不进区间的组合跳过');
    if (cfg.opener_only) {
      lines.push('  ✓ 仅限开头素材在开头：首段必须是「开头」素材，没有就不生成');
    }
  }

  if (ANALYZE && ANALYZE.type_count) {
    lines.push('', '素材库类型分布：');
    const tc = ANALYZE.type_count;
    Object.keys(tc).sort((a, b) => tc[b] - tc[a]).forEach((k) => {
      lines.push(`    ${esc(k)}: ${tc[k]} 个`);
    });
  }
  return lines.join('\n');
}

function preWarnHtml() {
  if (!PRECHECK || !PRECHECK.warnings || !PRECHECK.warnings.length) return '';
  const items = PRECHECK.warnings.map((w) => `<div class="pre-warn-item">${esc(w.text)}</div>`).join('');
  return `<div class="pre-warn"><div class="pre-warn-title">⚠ 生成前检查提醒（${PRECHECK.warnings.length} 条，请先看一眼再生成）</div>${items}</div>`;
}

function preSourcesHtml() {
  if (!PRECHECK) return '';
  const src = PRECHECK.sources || [];
  if (!src.length) return '';
  const rows = src.map((s) => {
    const tags = (s.tags || []).map((a) => `<span class="src-tag">${esc(a[0])} <i>${a[1]}</i></span>`).join('') || '<span class="mut">文件名/文件夹里没出现项目词</span>';
    return `<div class="pre-src-row"><span class="pre-src-path" title="${esc(s.path)}">${esc(s.path)}</span><span class="pre-src-cnt">${s.exists ? s.count + ' 个文件' : '路径不存在'}</span><span class="pre-src-tags">${tags}</span></div>`;
  }).join('');
  return `<div class="pre-src"><div class="pre-sec-title">素材来源</div>${rows}</div>`;
}

function showConfirm(cfg) {
  const d = ANALYZE;
  const pre = PRECHECK;
  const outDir = (pre && pre.out && pre.out.dir) || cfg.output || '';
  const autoDir = !!(pre && pre.out && pre.out.auto_dir);
  const arch = pre && pre.archive ? pre.archive : null;
  const first = (PREVIEW && PREVIEW.combos && PREVIEW.combos[0] && PREVIEW.combos[0].name) || '';
  let html = preWarnHtml();
  html += `<div class="confirm-out">
      <div><span class="k">输出目录</span><b title="${esc(outDir)}">${esc(outDir || '（未设置）')}</b>${autoDir ? '<span class="tag">档案自动生成</span>' : ''}</div>
      <div><span class="k">项目名称</span><b>${esc(cfg.project || '（空）')}</b>${arch ? `<span class="tag">档案：${esc(arch.name)}</span>` : '<span class="tag warn">未建档</span>'}</div>
      <div><span class="k">生成条数</span><b>${cfg.count}</b> 条${first ? `<span class="k" style="margin-left:14px">示例文件名</span><b>${esc(first)}</b>` : ''}</div>
    </div>`;
  html += preSourcesHtml();
  html += `<div class="confirm-rules">${buildRulePreview(cfg)}</div>`;

  if (d && !d.empty && !d.error) {
    const good = d.est >= cfg.count;
    html += `<div class="confirm-stats">
      <div class="cs"><div class="k">目标</div><div class="v">${cfg.count}</div></div>
      <div class="cs"><div class="k">预计</div><div class="v ${good ? 'good' : 'warn'}">${d.est}</div></div>
      <div class="cs"><div class="k">复用上限</div><div class="v">${d.max_use}</div></div>
      <div class="cs"><div class="k">素材数</div><div class="v">${d.valid}</div></div>
    </div>
    <div class="hint" style="margin-top:8px">素材库健康度：${esc(d.health || '')}（${esc(d.health_desc || '')}）</div>`;
    if (!good) html += `<div class="hint" style="margin-top:6px;color:var(--warn)">素材不足，预计只能出 ${d.est} 条（目标 ${cfg.count} 条）。</div>`;
  } else {
    html += `<div class="hint" style="margin-top:10px">还没扫描素材，看不到预估。可以先取消，点「重新扫描」看预估再生成。</div>`;
  }

  if (PREVIEW && PREVIEW.combos && PREVIEW.combos.length) {
    html += `<div class="hint" style="margin-top:8px">将按右侧「本次拼接预览」里排好的 ${PREVIEW.total} 条方案出片。</div>`;
  }

  const hasWarn = !!(pre && pre.warnings && pre.warnings.length);
  html += `<div class="dlg-actions">
    <button id="cf-cancel">取消</button>
    <button id="cf-go" class="primary">${hasWarn ? '已知晓提醒，确认生成' : '确认生成'}</button>
  </div>`;
  openDialog('生成确认', html, 'info', true);
  $('cf-cancel').onclick = closeDialog;
  $('cf-go').onclick = async () => {
    closeDialog();
    await doStart();
  };
}

async function startGen() {
  if (RUNNING) return;
  let cfg = collectCfg();
  if (!DIRS.length) { toast('请先添加素材目录', 'warn'); return; }
  if (!cfg.output) { toast('请先选择输出目录', 'warn'); return; }
  if (cfg.mode === 'formula' && cfg.formula_type === 'CUSTOM' && !CUSTOM.length) {
    toast('自定义公式还没有结构段，请先添加至少一段', 'warn');
    return;
  }
  // 生成前检查（日期 / 素材来源 / 输出目录）
  const pre = await runPrecheck(cfg);
  PRECHECK = (pre && pre.ok && !pre.error) ? pre : null;
  renderPrecheckLine();
  if (PRECHECK && PRECHECK.date_fix) {
    const choice = await askDateFix(PRECHECK.date_fix);
    if (!choice) return;
    if (choice === 'fix') {
      $('project').value = PRECHECK.date_fix.fixed;
      cfg = collectCfg();
      PRECHECK.project = cfg.project;
      PRECHECK.date_fix = null;
      scheduleSave();
      refreshPrecheckQuiet();
    }
  }
  showConfirm(cfg);
}

async function doStart() {
  if (RUNNING) return;
  if (_pvDirty || PREVIEW_PENDING) {
    toast('拼接预览还在更新，请稍候再点开始生成', 'warn');
    return;
  }
  // 直接使用当前预览里排好的组合，不在开始时重排或刷新预览
  const ok = await W().start(collectCfg(), DIRS);
  if (ok) {
    RUNNING = true;
    setRunning(true);
    $('log-box').innerHTML = '';
    setLogOpen(true);
    setProgress(0);
    $('status-detail').textContent = '';
    $('status-text').textContent = '准备中…';
    DONE_N = 0;
    ITEM_STATE = {};
    $('pg-done').textContent = '0';
    $('foot-done').textContent = '0';
    document.querySelectorAll('.prow').forEach((r) => {
      r.dataset.state = 'pending';
      const s = r.querySelector('.st');
      if (s) s.textContent = '排队';
    });
    toast('开始生成，共 ' + (PREVIEW && PREVIEW.total ? PREVIEW.total : collectCfg().count) + ' 条');
  } else {
    toast('没能开始，请看弹窗或日志', 'warn');
  }
}

async function stopGen() {
  $('status-text').textContent = '正在停止…';
  await W().stop();
}

/* ---------------- 原生模态弹窗 ---------------- */
function initNativeDialog(dlg) {
  if (!dlg || dlg.__inited) return;
  dlg.__inited = true;
  dlg.addEventListener('close', () => {
    if (_dlgCancel) { const f = _dlgCancel; _dlgCancel = null; try { f(); } catch (e) {} }
  });
  // 为不支持 closedby="any" 的旧浏览器提供点遮罩关闭回退（按下与松开都在框外才关闭，避免选字误关）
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
  dlg.classList.toggle('wide', !!wide);
  dlg.dataset.level = level;
  body.innerHTML = html;
  body.scrollTop = 0;
  body.scrollLeft = 0;
  if (!dlg.open) {
    if (typeof dlg.showModal === 'function') dlg.showModal();
    else dlg.setAttribute('open', '');
  }
  requestAnimationFrame(() => {
    body.scrollTop = 0;
    body.scrollLeft = 0;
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

/* 通用确认弹窗：破坏性操作默认把初始焦点放在安全动作「取消」上 */
function askDialog(title, text, okLabel = '确定', level = 'warning') {
  return new Promise((resolve) => {
    openDialog(title, `<div style="white-space:pre-wrap">${esc(text)}</div>
      <div class="dlg-actions"><button type="button" id="ask-cancel" autofocus>取消</button><button type="button" id="ask-ok" class="${level === 'warning' ? 'danger' : 'primary'}">${esc(okLabel)}</button></div>`, level);
    $('ask-cancel').onclick = () => { _dlgCancel = null; closeDialog(); resolve(null); };
    $('ask-ok').onclick = () => { _dlgCancel = null; closeDialog(); resolve(true); };
    _dlgCancel = () => resolve(null);
  });
}

async function openChangelog() {
  const list = (APP && APP.changelog) || [];
  if (!list.length) { openDialog('更新日志', '<div>暂无记录</div>'); return; }
  let html = '';
  for (const [ver, day, items] of list) {
    html += `<div class="ver-line">${esc(ver)} · ${esc(day)}</div><ul>` +
      items.map((i) => `<li>${esc(i)}</li>`).join('') + '</ul>';
  }
  openDialog('更新日志', html, 'info', true);
}

let HIS_TAB = 'summary';
let HIS_FILTER = '';    // 历史按项目筛选：空=全部，否则是档案 id

async function openHistory(pid) {
  if (typeof pid === 'string') HIS_FILTER = pid;
  else HIS_TAB = 'summary';
  let data = null;
  try { data = await W().get_history(HIS_FILTER || ''); } catch (e) { data = null; }
  data = data || { total: 0, total_all: 0, summary: null, rows: [], projects: [], filter: HIS_FILTER };
  window.__his = data;
  renderHistoryDialog();
}

function hisSummaryHtml(s) {
  if (!s || !s.total) return '<div class="his-empty">还没有生成记录</div>';
  const out = [];
  out.push('<div class="his-sec">总览</div>');
  out.push(`<div class="his-kv"><span>总生成</span><b class="accent">${s.total}</b><span> 条</span></div>`);
  if (s.rich) {
    out.push(`<div class="his-kv"><span>时间跨度</span><b class="accent">${esc(s.date_from || '—')}</b><span> → </span><b class="accent">${esc(s.date_to || '—')}</b></div>`);
  }
  if (s.old) out.push(`<div class="his-kv warn">旧格式记录 ${s.old} 条（只有段数，没有其他元数据）</div>`);

  if (s.segs && s.segs.length) {
    const max = Math.max(...s.segs.map((x) => x[1]), 1);
    out.push('<div class="his-sec">段数分布</div>');
    for (const [seg, cnt] of s.segs) {
      const w = Math.max(2, Math.round((cnt / max) * 100));
      out.push(`<div class="his-bar-row"><span class="hk">${esc(seg)} 段</span><span class="hbar"><i style="width:${w}%"></i></span><span class="hv">${cnt} 条</span></div>`);
    }
  }
  if (s.projects && s.projects.length) {
    out.push('<div class="his-sec">项目分布（Top 8）</div>');
    for (const [name, cnt] of s.projects) {
      out.push(`<div class="his-bar-row"><span class="hk wide" title="${esc(name)}">${esc(name)}</span><span class="hv">${cnt} 条</span></div>`);
    }
  }
  if (s.stitch && s.stitch.length) {
    out.push('<div class="his-sec">拼接模式</div>');
    for (const [mode, cnt] of s.stitch) {
      out.push(`<div class="his-bar-row"><span class="hk">${esc(mode)}</span><span class="hv">${cnt} 条</span></div>`);
    }
  }
  if (s.fmt && s.fmt.length) {
    out.push('<div class="his-sec">编码模式</div>');
    for (const [fmt, cnt] of s.fmt) {
      out.push(`<div class="his-bar-row"><span class="hk">${esc(fmt)}</span><span class="hv">${cnt} 条</span></div>`);
    }
  }
  return out.join('');
}

function hisDetailHtml(rows, total) {
  if (!rows || !rows.length) return '<div class="his-empty">还没有生成记录</div>';
  const out = [];
  rows.forEach((r, idx) => {
    const seq = (total || rows.length) - idx;
    const ts = r.ts || '';
    if (ts) {
      const segT = r.seg_types ? ` <span class="mut">${esc(r.seg_types)}</span>` : '';
      const rg = (typeof r.rid === 'number' && (r.ids || []).length)
        ? ` <button class="his-regen small ghost" data-rid="${r.rid}" data-tip="把这条记录的素材组合原样放回「本次拼接预览」，确认后点开始生成就照这一组出片（新成片照常记入历史）">按这条再生成</button>`
        : '';
      out.push(`<div class="his-row"><span class="seq">第${seq}条</span><span class="ts">${esc(ts.slice(0, 19))}</span><span class="proj">「${esc(r.project || '—')}」</span><span class="mut">${esc(r.stitch || '—')}/${esc(r.fmt || '—')}</span><span class="segs">${esc(r.segs ?? '')} 段</span>${segT}${rg}</div>`);
    } else {
      out.push(`<div class="his-row"><span class="seq">第${seq}条</span><span class="segs">${esc(r.segs ?? '')} 段</span><span class="mut">（旧记录）</span></div>`);
    }
  });
  if (total > rows.length) {
    out.push(`<div class="his-more">只显示最近 ${rows.length} 条（共 ${total} 条）</div>`);
  }
  return out.join('');
}

function renderHistoryDialog() {
  const data = window.__his || { total: 0, total_all: 0, summary: null, rows: [], projects: [], filter: '' };
  const body = HIS_TAB === 'summary'
    ? hisSummaryHtml(data.summary)
    : hisDetailHtml(data.rows || [], data.total);
  const opts = ['<option value="">全部项目</option>'].concat((data.projects || []).map((p) =>
    `<option value="${esc(p.id)}" ${p.id === data.filter ? 'selected' : ''}>${esc(p.name)}</option>`)).join('');
  const cntTxt = data.filter
    ? `筛选后 ${data.total} 条（全部 ${data.total_all} 条）${data.filter_name ? ' · 项目「' + esc(data.filter_name) + '」' : ''}`
    : `共 ${data.total} 条`;
  const html = `
    <div class="his-top">
      <span class="hint">历史记录 ${cntTxt}</span>
      <span class="his-filter"><span class="hint">按项目看：</span><select id="his-filter" data-tip="只统计某个项目的生成记录。旧记录按项目名称对上档案；新记录套用档案生成时会记下档案编号">${opts}</select></span>
      <button id="btn-clear-history" class="small" data-tip="清空全部历史记录（会影响组合去重）" ${data.total_all ? '' : 'disabled'}>清空历史</button>
    </div>
    <div class="his-tabs" role="tablist" aria-label="历史视图切换">
      <button type="button" role="tab" aria-selected="${HIS_TAB === 'summary'}" class="his-tab ${HIS_TAB === 'summary' ? 'active' : ''}" data-tab="summary">汇总</button>
      <button type="button" role="tab" aria-selected="${HIS_TAB === 'detail'}" class="his-tab ${HIS_TAB === 'detail' ? 'active' : ''}" data-tab="detail">单条记录</button>
    </div>
    <div class="his-body">${body}</div>`;
  openDialog('历史记录', html, 'info', true);
  const hisTabs = [...document.querySelectorAll('.his-tab')];
  hisTabs.forEach((b, idx) => {
    b.onclick = () => { HIS_TAB = b.dataset.tab; renderHistoryDialog(); };
    b.onkeydown = (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      const next = hisTabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + hisTabs.length) % hisTabs.length];
      if (next) { HIS_TAB = next.dataset.tab; renderHistoryDialog(); const el = document.querySelector(`.his-tab[data-tab="${HIS_TAB}"]`); if (el) el.focus(); }
    };
  });
  const fsel = $('his-filter');
  if (fsel) fsel.onchange = () => openHistory(fsel.value);
  const btn = $('btn-clear-history');
  if (btn && data.total_all) btn.onclick = confirmClearHistory;
  document.querySelectorAll('.his-regen').forEach((b) => {
    b.onclick = () => regenerateFromHistory(Number(b.dataset.rid));
  });
}

async function regenerateFromHistory(rid) {
  let r = null;
  try { r = await W().regenerate_from_history(rid, collectCfg()); } catch (e) { r = { ok: false, error: String(e) }; }
  if (!r || !r.ok) {
    openDialog('按这条记录再生成', `<div style="white-space:pre-wrap">${esc((r && r.error) || '操作失败')}</div>
      <div class="dlg-actions"><button id="rg-close">关闭</button></div>`, 'warning');
    $('rg-close').onclick = closeDialog;
    return;
  }
  closeDialog();
  PV_TOKEN++;
  PREVIEW_PENDING = false;
  PREVIEW = r;
  _pvDirty = false;
  _pvKey = previewKey(collectCfg());
  DONE_N = 0; ITEM_STATE = {};
  $('pg-done').textContent = '0';
  $('foot-done').textContent = '0';
  renderStrip();
  const rec = r.record || {};
  toast(`已把 ${rec.ts || '这条'}「${rec.project || '—'}」的 ${r.total} 条组合放回预览，点「开始生成」就照这一组出片`);
  try { $('strip-wrap').scrollIntoView({ block: 'start' }); } catch (e) {}
}

function confirmClearHistory() {
  openDialog('清空历史', `<div>清空后，之前生成过的组合不再参与去重，可能会重复出片。确定清空全部历史记录吗？</div>
    <div class="dlg-actions">
      <button id="ch-cancel">取消</button>
      <button id="ch-ok" class="danger">确认清空</button>
    </div>`, 'warning');
  $('ch-cancel').onclick = closeDialog;
  $('ch-ok').onclick = async () => {
    await W().clear_history();
    closeDialog();
    toast('历史记录已清空');
    openHistory();
  };
}

function openAbout() {
  const a = APP && APP.app ? APP.app : { name: '', version: '' };
  const repo = (a.repo || '').trim();
  const html = `<div class="kv">
    <div class="k">软件名称</div><div>${esc(a.name)}</div>
    <div class="k">当前版本</div><div>${esc(a.version)}</div>
    <div class="k">作者</div><div>旭阳</div>
    <div class="k">开源协议</div><div>MIT License</div>
    <div class="k">更新仓库</div><div>${repo ? esc(repo) : '未配置'}</div>
  </div>
  <div class="upd-box">
    <div class="upd-row">
      <button id="btn-check-update" class="small">检查更新</button>
      <span id="upd-status" class="upd-status">从 GitHub Releases 检查新版本并自动更新</span>
    </div>
    <div id="upd-notes" class="upd-notes hidden"></div>
    <div id="upd-progress" class="upd-progress hidden">
      <div class="tools-bar"><i id="upd-bar-fill"></i></div>
      <div class="tools-meta">
        <span id="upd-percent">0%</span>
        <span id="upd-detail" class="upd-status"></span>
      </div>
    </div>
    <div id="upd-actions" class="upd-row" style="margin-top:10px"></div>
  </div>`;
  openDialog('关于软件', html);
  $('btn-check-update').onclick = checkUpdate;
}

/* ---------------- 检查更新（GitHub Releases） ---------------- */
let UPD_RUNNING = false;

async function checkUpdate() {
  const btn = $('btn-check-update');
  if (!btn) return;
  btn.disabled = true;
  $('upd-status').textContent = '正在检查更新…';
  $('upd-notes').classList.add('hidden');
  $('upd-actions').innerHTML = '';
  $('upd-progress').classList.add('hidden');
  let r = null;
  try { r = await W().check_update(); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!$('upd-status')) return;   // 弹窗已被关闭
  btn.disabled = false;
  if (!r || !r.ok) {
    $('upd-status').textContent = (r && r.message) || '检查更新失败';
    if (r && r.html_url) addUpdateReleaseBtn(r.html_url);
    return;
  }
  if (!r.has_update) {
    $('upd-status').textContent = `已是最新版本（${r.current}）`;
    return;
  }
  $('upd-status').textContent = `发现新版本 ${r.latest}（当前 ${r.current}）`;
  if (r.notes) {
    $('upd-notes').textContent = r.notes;
    $('upd-notes').classList.remove('hidden');
  }
  const acts = $('upd-actions');
  acts.innerHTML = '';
  if (r.asset) {
    const b = document.createElement('button');
    b.id = 'btn-do-update';
    b.className = 'small primary';
    b.textContent = '下载并更新';
    b.onclick = startUpdateDownload;
    acts.appendChild(b);
  } else {
    $('upd-status').textContent += '（该版本没有可用的 zip 附件，请到发布页面手动下载）';
  }
  if (r.html_url) addUpdateReleaseBtn(r.html_url);
}

function addUpdateReleaseBtn(url) {
  const acts = $('upd-actions');
  if (!acts) return;
  if (acts.querySelector('[data-act="open-release"]')) return;
  const b = document.createElement('button');
  b.className = 'small ghost';
  b.dataset.act = 'open-release';
  b.textContent = '打开发布页面';
  b.onclick = () => W().open_external(url);
  acts.appendChild(b);
}

async function startUpdateDownload() {
  if (UPD_RUNNING) return;
  UPD_RUNNING = true;
  const b = $('btn-do-update');
  const origLabel = b ? b.textContent : '下载并更新';
  if (b) { b.disabled = true; b.textContent = '正在更新…'; }
  $('upd-progress').classList.remove('hidden');
  $('upd-bar-fill').style.width = '0%';
  $('upd-percent').textContent = '0%';
  $('upd-detail').textContent = '正在下载更新包…';
  $('upd-status').textContent = '更新进行中，请不要关闭窗口…';
  let r = null;
  try { r = await W().start_update(); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r || !r.ok) {
    UPD_RUNNING = false;
    if (b) { b.disabled = false; b.textContent = origLabel; }
    if ($('upd-status')) $('upd-status').textContent = (r && r.message) || '更新没有启动';
  }
}

function renderUpdateProgress(st) {
  if (!st) return;
  const wrap = $('upd-progress');
  if (!wrap) return;
  wrap.classList.remove('hidden');
  if (st.phase === 'error') {
    UPD_RUNNING = false;
    $('upd-status').textContent = '更新失败：' + (st.error || st.message || '');
    $('upd-detail').textContent = '';
    const b = $('btn-do-update');
    if (b) { b.disabled = false; b.textContent = '重试下载'; }
    return;
  }
  let pct = Number(st.percent || 0);
  if (st.phase === 'extracting' || st.phase === 'applying') pct = 100;
  $('upd-bar-fill').style.width = pct + '%';
  $('upd-percent').textContent = pct.toFixed(1) + '%';
  if (st.phase === 'downloading' && st.total > 0) {
    $('upd-detail').textContent = `${fmtSize(st.downloaded)} / ${fmtSize(st.total)}` + (st.speed ? ` · ${fmtSpeed(st.speed)}` : '');
  } else {
    $('upd-detail').textContent = st.message || '';
  }
}

/* ---------------- 启动后自动检查：发现新版本弹窗（立即更新 / 暂不更新） ---------------- */
function showUpdateAvailable(r) {
  if (!r || !r.has_update) return;
  const toolsOv = $('tools-overlay');
  if (toolsOv && !toolsOv.classList.contains('hidden')) return; // 正在下载组件，先不打扰
  const dlg = $('dialog');
  if (dlg && dlg.open) return;        // 用户正看着别的弹窗，不盖掉
  if (UPD_RUNNING) return;
  const canUpd = r.can_self_update !== false && !!r.asset;
  const notes = r.notes ? `<pre class="upd-pop-notes">${esc(r.notes)}</pre>` : '';
  const status = canUpd
    ? '点「立即更新」会自动下载更新包、替换程序目录并重启（ffmpeg 组件、历史记录和项目档案都保留）。'
    : (r.can_self_update === false
      ? '当前是源码方式运行，不能自动更新；可以到发布页面下载新版本。'
      : '这个版本没有可用的 zip 更新包，请到发布页面下载。');
  const html = `
    <div class="upd-pop">
      <div class="upd-pop-title">发现新版本 <b>${esc(r.latest || '')}</b><span class="hint">（当前 ${esc(r.current || '')}）</span></div>
      ${notes}
      <div class="upd-row"><span id="upd-status" class="upd-status">${esc(status)}</span></div>
      <div id="upd-progress" class="upd-progress hidden">
        <div class="tools-bar"><i id="upd-bar-fill"></i></div>
        <div class="tools-meta">
          <span id="upd-percent">0%</span>
          <span id="upd-detail" class="upd-status"></span>
        </div>
      </div>
      <div id="upd-actions" class="dlg-actions">
        ${r.html_url ? '<button id="upd-open-release" class="ghost">打开发布页面</button>' : ''}
        <button id="upd-skip" class="ghost">跳过此版本</button>
        <button id="upd-later" class="ghost">暂不更新</button>
        ${canUpd ? '<button id="btn-do-update" class="primary">立即更新</button>' : ''}
      </div>
    </div>`;
  openDialog(`发现新版本 ${r.latest || ''}`, html, 'info');
  $('upd-later').onclick = () => { closeDialog(); toast('已暂不更新，下次启动还会提醒'); };
  if ($('upd-skip')) $('upd-skip').onclick = async () => {
    try { await W().ignore_update(r.latest || ''); } catch (e) {}
    closeDialog();
    toast(`已跳过 ${r.latest || '该版本'}，后续新版本仍会提醒`);
  };
  if ($('upd-open-release')) $('upd-open-release').onclick = () => W().open_external(r.html_url);
  if ($('btn-do-update')) $('btn-do-update').onclick = startUpdateDownload;
}

/* ---------------- 首次启动：缺少 ffmpeg / ffprobe 的下载门禁 ---------------- */
let TOOLS_OK = false;
let TOOLS_BUSY = false;

function fmtSpeed(bps) {
  if (!bps) return '';
  const mb = bps / (1024 * 1024);
  return mb >= 1 ? mb.toFixed(1) + ' MB/s' : Math.round(bps / 1024) + ' KB/s';
}

async function checkToolsGate() {
  let st = null;
  try { st = await W().get_tools_status(); } catch (e) { st = null; }
  if (st && st.ok) {
    TOOLS_OK = true;
    $('tools-overlay').classList.add('hidden');
    return true;
  }
  TOOLS_OK = false;
  showToolsOverlay(st || {});
  return false;
}

function showToolsOverlay(st) {
  const ov = $('tools-overlay');
  if (!ov) return;
  ov.classList.remove('hidden');
  $('tools-title').textContent = '缺少视频处理组件';
  $('btn-tools-download').disabled = false;
  $('btn-tools-download').textContent = '下载 FFmpeg 组件';
  $('tools-error').classList.add('hidden');
  $('tools-progress').classList.add('hidden');
  if (st && st.dir) {
    $('tools-hint').textContent = `保存位置：${st.dir}。电脑里有旧版程序目录（如 V13 文件夹）就点「用本机已有的 FFmpeg」选它，里面自带的 ffmpeg.exe / ffprobe.exe 会先试编再复用，不用下载；也可以手动下载后把两个文件放到该目录，再点「重新检测」。`;
  }
  if (st && st.state && st.state.phase && st.state.phase !== 'idle' && st.state.phase !== 'error') {
    renderToolsProgress(st.state);
  }
}

function renderToolsProgress(st) {
  if (!st) return;
  const box = $('tools-progress');
  const errBox = $('tools-error');
  const btn = $('btn-tools-download');
  if (!box || !errBox || !btn) return;
  if (st.phase === 'error') {
    TOOLS_BUSY = false;
    btn.disabled = false;
    btn.textContent = '重试下载';
    $('tools-title').textContent = '组件下载失败';
    errBox.textContent = st.error || st.message || '下载失败';
    errBox.classList.remove('hidden');
    box.classList.add('hidden');
    return;
  }
  if (st.phase === 'done') return;
  if (st.phase === 'probing') {
    errBox.classList.add('hidden');
    box.classList.remove('hidden');
    TOOLS_BUSY = true;
    btn.disabled = true;
    btn.textContent = '正在测速…';
    $('tools-bar-fill').style.width = '0%';
    $('tools-percent').textContent = '测速中';
    $('tools-detail').textContent = st.message || '正在检测最快的下载线路…';
    $('tools-title').textContent = '正在检测最快的下载线路';
    return;
  }
  errBox.classList.add('hidden');
  box.classList.remove('hidden');
  TOOLS_BUSY = true;
  btn.disabled = true;
  btn.textContent = (st.phase === 'extracting' || st.phase === 'verifying') ? '正在安装…' : '正在下载…';
  let pct = Number(st.percent || 0);
  if (st.phase === 'extracting' || st.phase === 'verifying') pct = 100;
  $('tools-bar-fill').style.width = pct + '%';
  $('tools-percent').textContent = pct.toFixed(1) + '%';
  let detail = st.message || '';
  const src = st.source ? st.source + ' · ' : '';
  if (st.phase === 'downloading' && st.total > 0) {
    detail = src + `${fmtSize(st.downloaded)} / ${fmtSize(st.total)}` + (st.speed ? ` · ${fmtSpeed(st.speed)}` : '');
  } else if (st.phase === 'downloading' && st.downloaded > 0) {
    detail = src + '已下载 ' + fmtSize(st.downloaded);
  }
  $('tools-detail').textContent = detail;
  $('tools-title').textContent = st.phase === 'downloading' ? '正在下载视频处理组件' : '正在安装视频处理组件';
}

async function finishTools(encoder) {
  TOOLS_OK = true;
  TOOLS_BUSY = false;
  $('tools-overlay').classList.add('hidden');
  toast('视频处理组件已就绪');
  try {
    const data = await W().get_init();
    if (data) { APP = data; renderEncoder(encoder || data.encoder); }
  } catch (e) {}
  if (DIRS.length) scan(true);
}

async function startToolsDownload() {
  if (TOOLS_BUSY) return;
  TOOLS_BUSY = true;
  const btn = $('btn-tools-download');
  btn.disabled = true;
  btn.textContent = '正在准备…';
  $('tools-error').classList.add('hidden');
  $('tools-title').textContent = '正在下载视频处理组件';
  let r = null;
  try { r = await W().download_tools(); } catch (e) { r = { ok: false }; }
  if (!r || !r.ok) {
    TOOLS_BUSY = false;
    btn.disabled = false;
    btn.textContent = '下载 FFmpeg 组件';
    toast('下载任务没有启动', 'warn');
  }
}

async function recheckTools() {
  if (TOOLS_BUSY) return;
  let r = null;
  try { r = await W().recheck_tools(); } catch (e) { r = { ok: false, message: String(e) }; }
  if (r && r.ok) {
    await finishTools(r.encoder);
    return;
  }
  $('tools-title').textContent = '还是缺少组件';
  $('tools-progress').classList.add('hidden');
  const errBox = $('tools-error');
  errBox.textContent = (r && (r.message || ('缺少：' + (r.missing || []).join('、')))) || '没有检测到 ffmpeg.exe / ffprobe.exe';
  errBox.classList.remove('hidden');
}

// 用本机已有的 FFmpeg（选旧版本程序目录）：后端先试编 nvenc，能用再复制覆盖
async function importLocalTools() {
  if (TOOLS_BUSY) return false;
  TOOLS_BUSY = true;
  toast('正在检测本机 FFmpeg，请稍候…');
  let r = null;
  try { r = await W().import_local_tools(); } catch (e) { r = { ok: false, message: String(e) }; }
  finally { TOOLS_BUSY = false; }
  if (!r || r.canceled) return false;
  if (r.ok) {
    const enc = r.encoder || 'cpu';
    const msg = '已换用本机 FFmpeg' + (r.version ? '：' + r.version : '') + '（当前编码器：' + enc + '）';
    if (!TOOLS_OK || !$('tools-overlay').classList.contains('hidden')) {
      await finishTools(enc);
      toast(msg);
    } else {
      try { renderEncoder(enc); } catch (e) {}
      toast(msg);
    }
    return true;
  }
  const msg = r.message || '导入失败';
  const ov = $('tools-overlay');
  if (ov && !ov.classList.contains('hidden')) {
    $('tools-title').textContent = '没有换用这份 FFmpeg';
    const box = $('tools-error');
    box.textContent = msg;
    box.classList.remove('hidden');
  } else {
    toast(msg, 'warn');
  }
  return false;
}

/* ---------------- 保存（防抖） ---------------- */
let _saveTimer = null;
let _saveWarned = false;
function scheduleSave() {
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(async () => {
    let ok = false;
    try { ok = await W().save_state(collectCfg(), DIRS, THEME); } catch (e) {}
    if (ok === false && !_saveWarned) {
      _saveWarned = true;
      toast('配置没存上，请检查磁盘空间或权限', 'warn');
    } else if (ok !== false) {
      _saveWarned = false;
    }
  }, 600);
}

let _cfgTimer = null;
function onCfgChanged() {
  syncHeaders();
  scheduleSave();
  // 只有拼接方式（模式及其参数）和数量会影响组合排布，才刷新拼接预览；
  // 命名、项目名、输出目录、编码/分辨率/去重等设置只保存，不动预览。
  const key = previewKey(collectCfg());
  if (key === _pvKey) return;
  _pvKey = key;
  _pvDirty = true;
  clearTimeout(_cfgTimer);
  _cfgTimer = setTimeout(() => {
    syncHeaders();
    if (RUNNING) return;
    if (DIRS.length) scan(true);
    else { _pvDirty = false; renderStrip(); }
  }, 300);
}

/* ---------------- 文案中心 ---------------- */
async function openCopywriting() {
  let r = null;
  try { r = await W().open_copywriting(); } catch (e) { r = { ok: false, msg: String(e) }; }
  if (r && r.ok) {
    toast(r.msg || '已打开文案中心（单独窗口）');
  } else {
    openDialog('文案中心', `<div>打开失败：</div><pre>${esc(r ? r.msg : '')}</pre>`, 'error');
  }
}

/* ---------------- 项目档案 ---------------- */
function archiveById(id) {
  return (ARCHIVES.projects || []).find((a) => a.id === id) || null;
}
function currentArchiveId() {
  const a = archiveById(ARCH_SEL);
  return a ? a.id : '';
}
function setArchives(list) {
  if (list && Array.isArray(list.projects)) ARCHIVES = list;
  if (!ARCHIVES.projects) ARCHIVES.projects = [];
  if (ARCH_SEL && !archiveById(ARCH_SEL)) ARCH_SEL = '';
  if (!ARCH_SEL && ARCHIVES.last_active && archiveById(ARCHIVES.last_active)) ARCH_SEL = ARCHIVES.last_active;
  renderArchiveBar();
}
function renderArchiveBar() {
  const sel = $('arch-select');
  if (!sel) return;
  const list = ARCHIVES.projects || [];
  const cur = ARCH_SEL;
  sel.innerHTML = '<option value="">— 不使用档案 —</option>' + list.map((a) =>
    `<option value="${esc(a.id)}" ${a.id === cur ? 'selected' : ''}>${esc(a.name)}${a.kind ? ' · ' + esc(a.kind) : ''}</option>`).join('');
  sel.value = cur || '';
  const a = archiveById(cur);
  $('arch-meta').textContent = a ? `共 ${list.length} 个` : (list.length ? `${list.length} 个档案` : '');
  $('btn-arch-del').classList.toggle('hidden', !a);
  $('btn-arch-edit').disabled = !a;
  const info = $('arch-info');
  if (!a) {
    info.innerHTML = list.length
      ? '<span class="arch-line">选档案后点「套用」带回素材目录与设置</span>'
      : '<span class="arch-line">点「新建」将当前目录和设置存为档案</span>';
  } else {
    const rows = [];
    if (a.name_template) rows.push(`<div class="arch-kv"><span class="ak">模板</span><span class="av" title="${esc(a.name_template)}">${esc(a.name_template)}</span></div>`);
    const metaBits = [];
    if (a.aliases && a.aliases.length) metaBits.push('别名 ' + a.aliases.join('、'));
    metaBits.push(`${(a.input_dirs || []).length} 个目录`);
    rows.push(`<div class="arch-kv"><span class="ak">信息</span><span class="av" title="${esc(metaBits.join(' · '))}">${esc(metaBits.join(' · '))}</span></div>`);
    if (a.auto_dir && a.auto_output) {
      rows.push(`<div class="arch-kv"><span class="ak">输出</span><span class="av arch-path" title="${esc(a.auto_output)}">${esc(shortTailPath(a.auto_output, 3))}</span></div>`);
    } else if (a.auto_dir) {
      rows.push('<div class="arch-kv"><span class="ak">输出</span><span class="av arch-warn">自动建目录已开，缺根目录</span></div>');
    } else {
      rows.push('<div class="arch-kv"><span class="ak">输出</span><span class="av">固定输出目录</span></div>');
    }
    info.innerHTML = rows.join('');
  }
  const ad = $('auto-dir-info');
  if (ad) {
    ad.textContent = (a && a.auto_dir && a.auto_output)
      ? `当前档案开着自动建目录：套用 / 保存后输出目录会自动变成 ${a.auto_output}（之后仍可手动改）`
      : '';
  }
  refreshPrecheckQuiet();
}

async function applyArchive(id) {
  if (!id) { toast('先选一个档案', 'warn'); return false; }
  let r = null;
  try { r = await W().apply_archive(id); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r || !r.ok) { toast((r && r.message) || '套用档案失败', 'warn'); return false; }
  const res = r.result || {};
  const c = res.cfg || {};
  const cur = collectCfg();
  const pick = (k) => (c[k] === undefined || c[k] === null) ? cur[k] : c[k];
  DIRS = Array.isArray(r.dirs) ? r.dirs.slice() : [];
  DIRSINFO = {};
  applyCfg({
    output: (c.output !== undefined && c.output !== null) ? c.output : (res.output || cur.output),
    project: res.project || c.project || cur.project,
    count: pick('count'), mode: pick('mode'), min: pick('min'), max: pick('max'), seg: pick('seg'),
    format: pick('format'), res: pick('res'), fps: pick('fps'), formula_type: pick('formula_type'),
    enable_speed: pick('enable_speed'), enable_crop: pick('enable_crop'), enable_bgm: pick('enable_bgm'),
    type_limit: pick('type_limit'), opener_only: pick('opener_only'),
    naming_mode: pick('naming_mode'), name_with_type: pick('name_with_type'),
    dedup_by_project: cur.dedup_by_project,
  });
  ARCH_SEL = id;
  setArchives(r.list);
  renderDirs();
  refreshDirs();
  syncModePanels();
  syncNaming();
  syncFormulaDesc();
  syncHeaders();
  PREVIEW = null; PREVIEW_PENDING = false; _pvDirty = false; PV_TOKEN++;
  _pvKey = previewKey(collectCfg());
  scheduleSave();
  if (DIRS.length) scan(true);
  else { resetStats(); renderStrip(); }
  toast('已套用档案「' + ((archiveById(id) || {}).name || '') + '」：素材目录 ' + DIRS.length + ' 个，输出目录 ' + (c.output || res.output || '—'));
  return true;
}

async function saveCurrentToArchive() {
  if (!ARCH_SEL) { openArchiveEditor(null); return; }
  const a = archiveById(ARCH_SEL);
  const payload = {
    cfg: collectCfg(),
    input_dirs: DIRS.slice(),
    output_dir_saved: $('out-dir').value.trim(),
  };
  let r = null;
  try { r = await W().save_archive(payload, ARCH_SEL); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r || !r.ok) { toast((r && r.message) || '保存失败', 'warn'); return; }
  setArchives(r.list);
  toast(`已把当前设置和 ${DIRS.length} 个素材目录存进档案「${(a && a.name) || ''}」`);
  await applyArchive(ARCH_SEL);
}

function openArchiveEditor(pid) {
  const a = pid ? archiveById(pid) : null;
  const v = (k, d) => (a && a[k] !== undefined && a[k] !== null) ? a[k] : d;
  const DEFAULT_TPL = '{周期}\\{日期}\\{类型}';
  const html = `
    <div class="arch-form">
      <div class="field"><label for="af-name">档案名<span aria-hidden="true"> *</span></label>
        <input id="af-name" value="${esc(v('name', ''))}" placeholder="例：项目A / 项目B" spellcheck="false" required aria-describedby="af-name-err">
        <div id="af-name-err" class="field-err hidden" role="alert"></div></div>
      <div class="field"><label for="af-aliases">别名（同一个项目在素材原名里出现过的其他叫法，用逗号隔开）</label>
        <input id="af-aliases" value="${esc((v('aliases', []) || []).join('，'))}" placeholder="例：简称一，简称二（同一项目的其他叫法）" spellcheck="false"></div>
      <div class="field"><label for="af-tpl">项目名称模板（写进成片文件名的那段；{日期} 以后自动变成当天日期）</label>
        <input id="af-tpl" value="${esc(v('name_template', ''))}" placeholder="留空＝按当前「项目名称」自动生成，今天的日期写成 {日期}" spellcheck="false"></div>
      <div class="grid-2">
        <div class="field"><label for="af-kind">档案类型（填进自动目录的 {类型}）</label>
          <select id="af-kind"><option value="裂变" ${v('kind', '裂变') === '裂变' ? 'selected' : ''}>裂变</option><option value="种草" ${v('kind', '') === '种草' ? 'selected' : ''}>种草</option></select></div>
        <div class="field"><label for="af-period">周期占位符 {周期} 算到周几</label>
          <select id="af-period">
            <option value="sat" ${v('period_end', 'sat') !== 'fri' ? 'selected' : ''}>本周一 ~ 本周六（默认）</option>
            <option value="fri" ${v('period_end', 'sat') === 'fri' ? 'selected' : ''}>本周一 ~ 本周五</option>
          </select></div>
      </div>
      <div class="checks"><label class="check" data-tip="勾上：套用 / 保存档案时按下面规则自动算出输出目录。不勾：套用档案时用档案里存的固定输出目录（就是保存时界面上的输出目录）。"><input type="checkbox" id="af-auto" ${v('auto_dir', false) ? 'checked' : ''}><span>自动建目录</span></label></div>
      <div class="field"><label for="af-root">输出根目录（自动建目录的起点）</label>
        <div class="row-inline"><input id="af-root" value="${esc(v('output_root', ''))}" placeholder="例：D:\\成片\\素材库" spellcheck="false"><button type="button" id="af-pick-root" class="small">选择</button></div></div>
      <div class="field"><label for="af-folder">项目文件夹（可写多级；项目就放在根目录下时留空）</label>
        <input id="af-folder" value="${esc(v('output_folder', ''))}" placeholder="例：项目文件夹　或　活动名\\项目文件夹" spellcheck="false"></div>
      <div class="field"><label for="af-dirtpl">目录模板（占位：{周期}=本周一~本周五或本周六，已有本周文件夹会自动沿用；{日期}=今天；{类型}=上面的档案类型）</label>
        <input id="af-dirtpl" value="${esc(v('dir_template', DEFAULT_TPL))}" spellcheck="false"></div>
      <div class="hint">自动目录拼法：输出根目录 \\ 项目文件夹 \\ 按模板展开，例：输出根目录\\项目文件夹\\本周周期文件夹\\当天日期\\裂变。{周期} 默认本周一~本周六（上面可选本周五）；如果该目录下已经有本周的周期文件夹（无论用的周五还是周六写法），会自动沿用已有文件夹的名字，不另起新目录。</div>
      <div class="checks">
        <label class="check"><input type="checkbox" id="af-save-dirs" ${a ? '' : 'checked'}><span>把当前界面的 ${DIRS.length} 个素材目录记进档案</span></label>
        <label class="check"><input type="checkbox" id="af-save-cfg" ${a ? '' : 'checked'}><span>把当前界面设置（条数 / 拼接方式 / 命名 / 分辨率等）记进档案</span></label>
      </div>
      <div class="hint">${a ? '不勾上面的选项就只改档案的登记信息，不影响已经记下的素材目录和设置。' : '别名用来认素材：素材原名里的作者标签命中档案名或别名，就认为这条素材属于这个项目。'}</div>
    </div>
    <div class="dlg-actions">
      <button type="button" id="af-cancel">取消</button>
      <button type="button" id="af-save">${a ? '保存' : '保存档案'}</button>
      <button type="button" id="af-save-apply" class="primary">保存并套用</button>
    </div>`;
  openDialog(a ? ('编辑档案：' + (a.name || '')) : '新建项目档案', html, 'info', true);
  const nameIn = $('af-name');
  const nameErr = $('af-name-err');
  if (nameIn) {
    nameIn.addEventListener('input', () => {
      if (nameIn.value.trim()) {
        nameIn.removeAttribute('aria-invalid');
        if (nameErr) { nameErr.textContent = ''; nameErr.classList.add('hidden'); }
      }
    });
  }
  $('af-pick-root').onclick = async () => {
    const p = await W().pick_output();
    if (p) $('af-root').value = p;
  };
  $('af-cancel').onclick = closeDialog;
  const doSave = async (apply) => {
    const payload = {
      name: $('af-name').value.trim(),
      aliases: $('af-aliases').value,
      name_template: $('af-tpl').value.trim(),
      kind: $('af-kind').value,
      period_end: $('af-period') ? $('af-period').value : 'sat',
      auto_dir: $('af-auto').checked,
      output_root: $('af-root').value.trim(),
      output_folder: $('af-folder').value.trim(),
      dir_template: $('af-dirtpl').value.trim(),
    };
    if (!payload.name) {
      if (nameIn) { nameIn.setAttribute('aria-invalid', 'true'); nameIn.focus(); }
      if (nameErr) { nameErr.textContent = '请输入档案名称后再保存'; nameErr.classList.remove('hidden'); }
      return;
    }
    if ($('af-save-dirs').checked) payload.input_dirs = DIRS.slice();
    if ($('af-save-cfg').checked) {
      payload.cfg = collectCfg();
      payload.output_dir_saved = $('out-dir').value.trim();
    }
    let r = null;
    try { r = await W().save_archive(payload, pid || null); } catch (e) { r = { ok: false, message: String(e) }; }
    if (!r || !r.ok) { toast((r && r.message) || '保存失败', 'warn'); return; }
    const newId = (r.archive && r.archive.id) || ARCH_SEL;
    ARCH_SEL = newId;
    setArchives(r.list);
    closeDialog();
    toast('已保存档案「' + ((r.archive && r.archive.name) || payload.name) + '」');
    if (apply) await applyArchive(newId);
    else if (!pid) renderArchiveBar();
  };
  $('af-save').onclick = () => doSave(false);
  $('af-save-apply').onclick = () => doSave(true);
}

/* ---------------- 生成前检查（日期 / 素材来源） ---------------- */
let _preTimer = null;
async function runPrecheck(cfg) {
  try { return await W().precheck(cfg, DIRS, currentArchiveId()); }
  catch (e) { return { ok: false, warnings: [], sources: [], date_fix: null }; }
}
function refreshPrecheckQuiet() {
  clearTimeout(_preTimer);
  _preTimer = setTimeout(async () => {
    if (RUNNING) return;
    if (!DIRS.length) { PRECHECK = null; renderPrecheckLine(); return; }
    const p = await runPrecheck(collectCfg());
    PRECHECK = (p && p.ok && !p.error) ? p : null;
    renderPrecheckLine();
  }, 400);
}
function renderPrecheckLine() {
  const el = $('src-summary');
  if (!el) return;
  if (!PRECHECK || !DIRS.length) { el.classList.add('hidden'); el.innerHTML = ''; return; }
  el.classList.remove('hidden');
  const parts = [];
  const src = PRECHECK.sources || [];
  if (src.length) {
    parts.push('<span class="src-k">素材来源</span>' + src.map((s) => {
      const tags = (s.tags || []).slice(0, 3).map((a) => esc(a[0]) + ' ' + a[1]).join('、');
      return `<span class="src-item" title="${esc(s.path)}">${esc(baseName(s.path))} ${s.exists ? s.count + ' 个' : '路径不存在'}${tags ? '（' + tags + '）' : ''}</span>`;
    }).join(' '));
  }
  const bits = [];
  (PRECHECK.warnings || []).forEach((w) => {
    let t = '素材来源需要确认';
    if (w.kind === 'source_outside') t = '素材目录不在档案里';
    else if (w.kind === 'source_foreign') t = '发现别的项目的素材';
    else if (w.kind === 'source_unknown') t = '素材标签不在档案里';
    if (!bits.includes(t)) bits.push(t);
  });
  if (PRECHECK.date_fix) bits.unshift(`项目名称里的 ${PRECHECK.date_fix.found} 不是今天（${PRECHECK.date_fix.today}）`);
  if (bits.length) parts.push('<span class="src-warn">⚠ ' + esc(bits.join('；')) + '，点「开始生成」会列明细</span>');
  el.innerHTML = parts.join(' ');
}

async function askDateFix(df) {
  return new Promise((resolve) => {
    const html = `<div class="pre-warn">
        <div class="pre-warn-title">项目名称里的日期不是今天</div>
        <div class="pre-warn-item">名称里写的是「${esc(df.found)}」，今天是 ${esc(df.today)}。不改的话成片文件名会带着旧日期（就可能是上次贴错日期的那种情况）。</div>
        <div class="pre-warn-item ok">改成今天后：<b>${esc(df.fixed)}</b></div>
      </div>
      <div class="dlg-actions">
        <button id="df-cancel">取消</button>
        <button id="df-keep">不改，继续</button>
        <button id="df-fix" class="primary">改成 ${esc(df.today)} 并继续</button>
      </div>`;
    openDialog('生成前检查', html, 'warning');
    const done = (v) => { _dlgCancel = null; closeDialog(); resolve(v); };
    $('df-cancel').onclick = () => done(null);
    $('df-keep').onclick = () => done('keep');
    $('df-fix').onclick = () => done('fix');
    _dlgCancel = () => resolve(null);
  });
}

/* ---------------- GPU 诊断 ---------------- */
async function openGpuDiag() {
  openDialog('GPU 诊断', '<div class="hint">正在逐个用详细日志试编 nvenc / qsv / amf，并读取 ffmpeg 版本和显卡驱动，大约要几秒…</div>', 'info', true);
  let r = null;
  try { r = await W().diagnose_gpu(); } catch (e) { r = { ok: false, report: String(e), hints: [], file: '' }; }
  const body = $('dialog-body');
  if (!body || $('dialog-title').textContent !== 'GPU 诊断') return;
  const html = `
    <div class="gpu-hints">${((r && r.hints) || []).map((h) => `<div class="gpu-hint">${esc(h)}</div>`).join('') || '<div class="gpu-hint">没有给出判断提示，看下面的报告原文</div>'}</div>
    <pre class="gpu-report">${esc((r && r.report) || '')}</pre>
    <div class="hint">${r && r.file ? '完整报告已保存：' + esc(r.file) : '报告没有保存到文件'}${r && r.encoder ? ' · 当前编码器：' + esc(r.encoder) : ''}。把这份报告发给作者即可定位原因。</div>
    <div class="dlg-actions">
      <button id="gpu-redl" data-tip="重新下载并覆盖程序目录里的 ffmpeg.exe / ffprobe.exe（国内镜像 + GitHub Releases，下载前自动测速；下完自动试编 nvenc，驱动偏旧会自动按 ffmpeg 2026-01-26（与 V13 同款构建）→ 7.1 → 4.2.2 逐档换用兼容旧驱动的版本（每档先试编，通过才换）；进度就在界面上）">重新下载并覆盖 FFmpeg 组件</button>
      <button id="gpu-local" class="ghost" data-tip="电脑里有旧版（V13/V12 等）程序目录的话，选那个文件夹：里面自带的 ffmpeg.exe / ffprobe.exe 会先试编 nvenc，能用就复制过来，不用下载">用本机已有的 FFmpeg…</button>
      <button id="gpu-recheck" class="ghost" data-tip="不清缓存重新跑一次编码器试编，看现在能不能用 GPU">重新检测编码器</button>
      <button id="gpu-dir" class="ghost">打开数据目录</button>
      <button id="gpu-close">关闭</button>
    </div>`;
  body.innerHTML = html;
  $('gpu-close').onclick = closeDialog;
  $('gpu-dir').onclick = () => W().open_data_dir();
  $('gpu-local').onclick = async () => { if (await importLocalTools()) { closeDialog(); openGpuDiag(); } };
  $('gpu-recheck').onclick = async () => {
    let x = null;
    try { x = await W().recheck_tools(); } catch (e) { x = { ok: false, message: String(e) }; }
    if (x && x.ok) { renderEncoder(x.encoder); toast('重新检测完成，当前编码器：' + x.encoder); }
    else toast((x && (x.message || ('缺少组件：' + (x.missing || []).join('、')))) || '重新检测失败', 'warn');
  };
  $('gpu-redl').onclick = () => {
    closeDialog();
    TOOLS_BUSY = false;
    TOOLS_OK = false;
    $('tools-overlay').classList.remove('hidden');
    $('tools-title').textContent = '正在重新下载视频处理组件';
    $('tools-error').classList.add('hidden');
    $('tools-progress').classList.add('hidden');
    startToolsDownload();
  };
}

/* ---------------- 批量改名 ---------------- */
let _brArmed = null;
function openBatchRename() {
  const defFolder = ($('out-dir') && $('out-dir').value.trim()) || '';
  const today = (APP && APP.app && APP.app.today) || '今天';
  const html = `
    <div class="field"><label for="br-folder">要改名的文件夹（只处理这个文件夹第一层的视频文件，不进子文件夹）</label>
      <div class="row-inline"><input id="br-folder" value="${esc(defFolder)}" placeholder="例：D://成片//12.17" spellcheck="false"><button type="button" id="br-pick" class="small">选择</button></div></div>
    <div class="field"><span class="field-lbl" id="br-mode-lbl">改法</span>
      <div class="radios radios-col" role="radiogroup" aria-labelledby="br-mode-lbl">
        <label class="check"><input type="radio" name="br-mode" value="date" checked><span>把文件名里的日期改成今天（${esc(today)}；认得 12.17 / 12-17 / 12月17日 / 20261217 这些写法，保持原来的写法）</span></label>
        <label class="check br-text-opt"><input type="radio" name="br-mode" value="text"><span class="br-lbl">替换文字：</span>
          <span class="br-fields"><input id="br-find" class="br-in" aria-label="原名里的文字" placeholder="原名里的文字" spellcheck="false"><span class="br-arrow" aria-hidden="true">→</span><input id="br-replace" class="br-in" aria-label="替换后的文字" placeholder="换成什么" spellcheck="false"></span></label>
      </div></div>
    <div class="hint">新名字和文件夹里已有文件重名的，会自动跳过并标出原因，不会覆盖任何文件。先点「预览会怎么改」核对清单，再执行。</div>
    <div id="br-result" class="br-result" aria-live="polite"></div>
    <div class="dlg-actions">
      <button type="button" id="br-preview">预览会怎么改</button>
      <button type="button" id="br-apply" class="primary" disabled>执行改名</button>
      <button type="button" id="br-close">关闭</button>
    </div>`;
  openDialog('批量改名', html, 'info', true);
  const disarm = () => {
    if (_brArmed) { clearTimeout(_brArmed); _brArmed = null; }
    const b = $('br-apply');
    if (b) { b.classList.remove('danger'); b.classList.add('primary'); b.textContent = '执行改名'; }
  };
  $('br-close').onclick = () => { disarm(); closeDialog(); };
  $('br-pick').onclick = async () => {
    const p = await W().pick_output();
    if (p) { $('br-folder').value = p; disarm(); $('br-apply').disabled = true; $('br-result').innerHTML = ''; }
  };
  document.querySelectorAll('input[name="br-mode"]').forEach((r) => {
    r.onchange = () => { disarm(); $('br-apply').disabled = true; $('br-result').innerHTML = ''; };
  });
  ['br-find', 'br-replace'].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener('focus', () => {
      const r = document.querySelector('input[name="br-mode"][value="text"]');
      if (r && !r.checked) { r.checked = true; disarm(); $('br-apply').disabled = true; $('br-result').innerHTML = ''; }
    });
  });
  $('br-preview').onclick = async () => { disarm(); await batchRenameCall(true); };
  $('br-apply').onclick = async () => {
    if (!_brArmed) {
      const b = $('br-apply');
      b.classList.remove('primary'); b.classList.add('danger');
      b.textContent = '再点一次，确认改名';
      _brArmed = setTimeout(disarm, 5000);
      return;
    }
    disarm();
    await batchRenameCall(false);
  };
}

async function batchRenameCall(dry) {
  const folder = $('br-folder').value.trim();
  const mode = (document.querySelector('input[name="br-mode"]:checked') || {}).value || 'date';
  const find = ($('br-find') && $('br-find').value) || '';
  const replace = ($('br-replace') && $('br-replace').value) || '';
  const box = $('br-result');
  if (!folder) { box.innerHTML = '<div class="pre-warn"><div class="pre-warn-item">请先选要改名的文件夹</div></div>'; return; }
  if (mode === 'text' && !find) { box.innerHTML = '<div class="pre-warn"><div class="pre-warn-item">「替换文字」要先填原名里的文字</div></div>'; return; }
  let r = null;
  try { r = await W().batch_rename(folder, mode, find, replace, dry); } catch (e) { r = { ok: false, error: String(e) }; }
  if (!r || !r.ok) {
    box.innerHTML = `<div class="pre-warn"><div class="pre-warn-item">${esc((r && r.error) || '操作失败')}</div></div>`;
    $('br-apply').disabled = true;
    return;
  }
  const rows = r.rows || [];
  if (!rows.length) {
    box.innerHTML = `<div class="his-empty">这个文件夹第一层有 ${r.total} 个视频文件，没有需要改名的（日期已经是今天，或找不到要替换的文字）</div>`;
    $('br-apply').disabled = true;
    return;
  }
  const skipped = rows.length - r.will;
  let head = '';
  if (dry) {
    head = `共 ${r.total} 个视频文件，其中 <b>${r.will}</b> 个会改名${skipped ? `，${skipped} 个跳过` : ''}：`;
  } else {
    head = `共 ${r.total} 个视频文件：已改名 <b>${r.changed}</b> 个${r.errors ? `，失败 ${r.errors} 个` : ''}${skipped ? `，跳过 ${skipped} 个` : ''}：`;
  }
  const show = rows.slice(0, 300);
  const list = show.map((x) => `<div class="br-row ${x.ok ? '' : 'bad'}"><span class="br-old" title="${esc(x.old)}">${esc(x.old)}</span><span class="br-arrow">→</span><span class="br-new" title="${esc(x.new)}">${esc(x.new)}</span>${x.ok ? '' : `<span class="br-reason">${esc(x.reason)}</span>`}</div>`).join('');
  box.innerHTML = `<div class="hint">${head}</div><div class="br-list">${list}${rows.length > show.length ? `<div class="hint">只列出前 ${show.length} 条</div>` : ''}</div>`;
  $('br-apply').disabled = !(dry && r.will > 0);
  if (!dry) {
    toast(`批量改名完成：改了 ${r.changed} 个${skipped ? '，跳过 ' + skipped + ' 个' : ''}`);
  }
}

/* ---------------- 左栏宽度可拖动 ---------------- */
const RAIL_W_DEFAULT = 336;
const RAIL_W_MIN = 240;
const RAIL_W_MAX = 640;
let _railW = RAIL_W_DEFAULT;
let _railDrag = null;

function _railMax() {
  // 右边至少留 380px 放预览，窗口再小就按 60% 算
  return Math.max(RAIL_W_MIN, Math.min(RAIL_W_MAX, window.innerWidth - 380, Math.floor(window.innerWidth * 0.6)));
}

function setRailWidth(w, persist) {
  const v = Math.round(Math.max(RAIL_W_MIN, Math.min(_railMax(), Number(w) || RAIL_W_DEFAULT)));
  _railW = v;
  const lay = document.querySelector('.layout');
  if (lay) lay.style.setProperty('--rail-w', v + 'px');
  if (persist) { try { localStorage.setItem('xf_rail_w', String(v)); } catch (e) {} }
  return v;
}

function initRailSplitter() {
  const sp = $('rail-split');
  if (!sp) return;
  let saved = RAIL_W_DEFAULT;
  try { saved = Number(localStorage.getItem('xf_rail_w')) || RAIL_W_DEFAULT; } catch (e) {}
  setRailWidth(saved, false);
  window.addEventListener('resize', () => setRailWidth(_railW, false));
  sp.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    _railDrag = { x0: e.clientX, w0: _railW };
    sp.classList.add('dragging');
    document.body.classList.add('resizing');
    try { sp.setPointerCapture(e.pointerId); } catch (err) {}
  });
  sp.addEventListener('pointermove', (e) => {
    if (!_railDrag) return;
    setRailWidth(_railDrag.w0 + (e.clientX - _railDrag.x0), false);
  });
  const end = () => {
    if (!_railDrag) return;
    _railDrag = null;
    sp.classList.remove('dragging');
    document.body.classList.remove('resizing');
    setRailWidth(_railW, true);
  };
  sp.addEventListener('pointerup', end);
  sp.addEventListener('pointercancel', end);
  sp.addEventListener('dblclick', () => setRailWidth(RAIL_W_DEFAULT, true));
}

/* ---------------- 绑定 ---------------- */
function bind() {
  initRailSplitter();
  $('btn-add-dirs').onclick = addDirs;
  $('btn-add-files').onclick = addFiles;
  $('btn-clear-dirs').onclick = () => {
    DIRS = [];
    DIRSINFO = {};
    renderDirs();
    refreshDirs();
    scheduleSave();
    resetStats();
    toast('已清空素材目录（磁盘上的文件没有动）');
  };
  $('btn-clean-missing').onclick = cleanMissing;

  $('btn-pick-output').onclick = async () => {
    const p = await W().pick_output();
    if (p) { $('out-dir').value = p; onCfgChanged(); }
  };

  $('btn-scan').onclick = () => scan();
  $('btn-preview').onclick = () => {
    if (RUNNING) return;
    requestPreview();
    toast('已重新排一组拼接方案');
  };
  $('btn-start').onclick = startGen;
  $('btn-stop').onclick = stopGen;

  $('btn-mat-detail').onclick = openMatDetail;
  $('btn-log-toggle').onclick = () => setLogOpen(!LOG_OPEN);
  const logHead = $('log-head');
  if (logHead) {
    logHead.onclick = (e) => {
      if (e.target && e.target.closest && e.target.closest('button')) return;
      setLogOpen(!LOG_OPEN);
    };
  }

  $('btn-formula-help').onclick = toggleFormulaHelp;
  $('btn-cf-add').onclick = () => {
    CUSTOM.push('opener');
    renderCustom();
    afterCustomChange();
  };

  $('btn-changelog').onclick = openChangelog;
  $('btn-history').onclick = () => openHistory();
  $('btn-rename').onclick = openBatchRename;

  // 项目档案
  $('arch-select').onchange = () => {
    ARCH_SEL = $('arch-select').value || '';
    renderArchiveBar();
  };
  $('btn-arch-apply').onclick = () => applyArchive(ARCH_SEL);
  $('btn-arch-save').onclick = saveCurrentToArchive;
  $('btn-arch-edit').onclick = () => { if (ARCH_SEL) openArchiveEditor(ARCH_SEL); };
  $('btn-arch-new').onclick = () => openArchiveEditor(null);
  $('btn-arch-del').onclick = async () => {
    const a = archiveById(ARCH_SEL);
    if (!a) return;
    const ok = await askDialog('删除档案', `确定删除项目档案「${a.name}」吗？\n\n只删这份档案登记：已生成的成片、历史记录、磁盘上的素材文件都不会动。`, '确认删除');
    if (!ok) return;
    let r = null;
    try { r = await W().delete_archive(a.id); } catch (e) { r = { ok: false }; }
    if (r && r.ok) {
      const old = a.name;
      ARCH_SEL = '';
      setArchives(r.list);
      toast('已删除档案「' + old + '」');
    } else toast('删除失败', 'warn');
  };
  $('btn-gpu-diag').onclick = openGpuDiag;
  $('btn-about').onclick = openAbout;
  $('btn-cw').onclick = openCopywriting;
  $('btn-theme').onclick = toggleTheme;

  $('btn-tools-download').onclick = startToolsDownload;
  $('btn-tools-recheck').onclick = recheckTools;
  $('btn-tools-local').onclick = () => importLocalTools();
  $('btn-tools-dir').onclick = () => W().open_tools_dir();

  initDropZone();

  initNativeDialog($('dialog'));
  $('dialog-close').onclick = closeDialog;

  document.querySelectorAll('input[name="mode"]').forEach((r) => {
    r.onchange = () => { syncModePanels(); onCfgChanged(); };
  });
  document.querySelectorAll('input[name="naming"]').forEach((r) => {
    r.onchange = () => { syncNaming(); onCfgChanged(); };
  });
  $('formula-type').onchange = () => { syncFormulaDesc(); onCfgChanged(); };

  // 改完任意输入框：保存配置 + 延迟重算（排除档案下拉框，未点套用不触发保存）
  document.querySelectorAll('input, select').forEach((el) => {
    if (el.id === 'arch-select') return;
    el.addEventListener('change', onCfgChanged);
  });
  $('count').addEventListener('input', () => {
    if (!PREVIEW) $('foot-total').textContent = $('count').value || '0';
  });
  $('project').addEventListener('change', () => refreshPrecheckQuiet());
  $('dedup-by-project').addEventListener('change', () => scheduleSave());

  // 关闭窗口前保存
  window.addEventListener('beforeunload', () => {
    try { W().save_state(collectCfg(), DIRS, THEME); } catch (e) {}
  });

  syncFormulaDesc();
}
