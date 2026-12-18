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
const PV_KEYS = ['count', 'mode', 'min', 'max', 'seg', 'formula_type', 'type_limit', 'opener_only'];
function previewKey(cfg) {
  return JSON.stringify(PV_KEYS.map((k) => cfg[k]).concat([cfg.custom_formula || []]));
}
let ITEM_STATE = {};       // 行号 → pending|run|ok|fail|stop
let DONE_N = 0;
let THEME = 'dark';
let LOG_OPEN = true;

/* 类型 → 颜色（片段色块） */
const TYPE_COLOR = {
  opener: '#f0b357',
  gift: '#a08cff',
  promo: '#f2728c',
  speech_promo: '#f08fb0',
  speech_mechanism: '#4fd6c4',
  speech_gift: '#b9a6ff',
  seed: '#86d26b',
  mechanism: '#2dd4bf',
  nostalgia: '#c9a227',
  celebrity: '#f2a65a',
  normal: '#7f93ab',
};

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
  if (icon) icon.textContent = THEME === 'dark' ? '☀' : '☾';
  if (btn) btn.setAttribute('data-tip', THEME === 'dark' ? '切换到亮色皮肤' : '切换到暗色皮肤');
}

async function toggleTheme() {
  applyTheme(THEME === 'dark' ? 'light' : 'dark');
  try { await W().save_state(collectCfg(), DIRS, THEME); } catch (e) {}
  toast(THEME === 'light' ? '已切换为亮色皮肤' : '已切换为暗色皮肤');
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
window.addEventListener('pywebviewready', init);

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
    return;
  }
  box.textContent = formulaHelpText($('formula-type').value);
  box.classList.remove('hidden');
  btn.textContent = '收起公式说明';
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
  $('stat-files').textContent = '0';
  $('stat-size').textContent = '0 B';
  $('est-line').textContent = '添加素材目录后自动统计';
  $('type-tags').innerHTML = '';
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
  $('stat-missing').textContent = d.missing.length;
  $('stat-files').textContent = d.total_files;
  $('stat-size').textContent = fmtSize(d.size);

  $('est-line').innerHTML =
    `预估可生成 <strong>${d.est}</strong> 条 · 单素材复用上限 <strong>${d.max_use}</strong>` +
    ` · ${esc(d.health || '')}（${esc(d.health_desc || '')}）`;

  const tc = d.type_count || {};
  const tags = Object.entries(tc).map(([k, v]) =>
    `<span class="type-tag"><b>${esc(k)}</b> ${v}</span>`).join('');
  const miss = (d.missing || []).map((m) =>
    `<span class="type-tag zero">缺 ${esc(m)}</span>`).join('');
  $('type-tags').innerHTML = tags + miss;
  $('btn-mat-detail').disabled = false;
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
  let html = '<div class="mat-detail"><table><tr><th>素材名称</th><th>类型</th><th>时长</th><th>权重</th></tr>';
  for (const r of rows) {
    html += `<tr>
      <td class="nm" title="${esc(r.path || '')}">${esc(r.name)}</td>
      <td class="tp">${esc(r.type)}</td>
      <td>${esc(r.dur)}s</td>
      <td>${esc(r.weight)}</td>
    </tr>`;
  }
  html += '</table></div>';
  html += `<div class="dlg-actions"><button id="md-close">关闭</button></div>`;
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
  renderStrip();
}

function previewReason(p) {
  const st = (p && p.stats) || {};
  if (st.opener) return '勾了「仅限开头素材在开头」，但没有可用的「开头」类型素材，或开头素材已经用满复用上限';
  if (st.duration) return '时长凑不进设置的区间（素材太长或太短）';
  if (st.history) return '和以前生成过的组合重复了（可在「历史记录」里清空历史）';
  if (st.hist_similar || st.similar) return '组合相似度过高，素材种类还不够多';
  if (st.overuse) return '素材复用次数到上限了，补充同类素材';
  if (st.exposure) return '单个素材曝光率过高，增加素材总量';
  if (st.invalid) return '素材不足，凑不满每条段数';
  if (st.duplicate) return '可选的组合重复了，补充素材';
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
    return `<div class="seg" style="--c:${col};--ca:${hexA(col, .15)};--cb:${hexA(col, .42)};flex:${flex}" title="${esc(s.t)} · ${esc(s.n)} · ${esc(s.d)}s">
      <span class="ty">${esc(s.t)}</span><span class="nm">${esc(s.n)}</span></div>`;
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
}

function appendLog(msg) {
  const box = $('log-box');
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  const div = document.createElement('div');
  div.textContent = msg;
  if (/❌|错误|失败|Error|Traceback/.test(msg)) div.className = 'line-err';
  else if (/✅/.test(msg)) div.className = 'line-ok';
  box.appendChild(div);
  while (box.childElementCount > 600) box.removeChild(box.firstChild);
  if (atBottom) box.scrollTop = box.scrollHeight;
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
      lines.push(`    ${k}: ${tc[k]} 个`);
    });
  }
  return lines.join('\n');
}

function showConfirm(cfg) {
  const d = ANALYZE;
  let html = `<div class="confirm-rules">${buildRulePreview(cfg)}</div>`;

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

  html += `<div class="dlg-actions">
    <button id="cf-cancel">取消</button>
    <button id="cf-go" class="primary">确认生成</button>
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
  const cfg = collectCfg();
  if (!DIRS.length) { toast('请先添加素材目录', 'warn'); return; }
  if (!cfg.output) { toast('请先选择输出目录', 'warn'); return; }
  if (cfg.mode === 'formula' && cfg.formula_type === 'CUSTOM' && !CUSTOM.length) {
    toast('自定义公式还没有结构段，请先添加至少一段', 'warn');
    return;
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

/* ---------------- 弹窗 ---------------- */
function openDialog(title, html, level = 'info', wide = false) {
  $('dialog-title').textContent = title || '提示';
  $('dialog-body').innerHTML = html;
  $('overlay').classList.remove('hidden');
  $('dialog').classList.remove('hidden');
  $('dialog').classList.toggle('wide', !!wide);
  $('dialog').dataset.level = level;
}

function closeDialog() {
  $('overlay').classList.add('hidden');
  $('dialog').classList.add('hidden');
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

async function openHistory() {
  const data = (await W().get_history()) || { total: 0, summary: null, rows: [] };
  window.__his = data;
  HIS_TAB = 'summary';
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
      out.push(`<div class="his-row"><span class="seq">第${seq}条</span><span class="ts">${esc(ts.slice(0, 19))}</span><span class="proj">「${esc(r.project || '—')}」</span><span class="mut">${esc(r.stitch || '—')}/${esc(r.fmt || '—')}</span><span class="segs">${esc(r.segs ?? '')} 段</span>${segT}</div>`);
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
  const data = window.__his || { total: 0, summary: null, rows: [] };
  const body = HIS_TAB === 'summary'
    ? hisSummaryHtml(data.summary)
    : hisDetailHtml(data.rows || [], data.total);
  const html = `
    <div class="his-top">
      <span class="hint">历史记录 共 ${data.total} 条</span>
      <button id="btn-clear-history" class="small" data-tip="清空全部历史记录（会影响组合去重）" ${data.total ? '' : 'disabled'}>清空历史</button>
    </div>
    <div class="his-tabs">
      <button class="his-tab ${HIS_TAB === 'summary' ? 'active' : ''}" data-tab="summary">📊 汇总</button>
      <button class="his-tab ${HIS_TAB === 'detail' ? 'active' : ''}" data-tab="detail">📋 单条记录</button>
    </div>
    <div class="his-body">${body}</div>`;
  openDialog('历史记录', html, 'info', true);
  document.querySelectorAll('.his-tab').forEach((b) => {
    b.onclick = () => { HIS_TAB = b.dataset.tab; renderHistoryDialog(); };
  });
  const btn = $('btn-clear-history');
  if (btn && data.total) btn.onclick = confirmClearHistory;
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
    if (b) { b.disabled = false; b.textContent = '下载并更新'; }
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
    $('tools-hint').textContent = `保存位置：${st.dir}。也可以手动下载后把 ffmpeg.exe、ffprobe.exe 放到该目录，再点「重新检测」。`;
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

/* ---------------- 绑定 ---------------- */
function bind() {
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
  $('btn-log-toggle').onclick = () => {
    const box = $('log-box');
    box.classList.toggle('collapsed');
    LOG_OPEN = !box.classList.contains('collapsed');
    $('btn-log-toggle').textContent = LOG_OPEN ? '收起日志' : '展开日志';
  };

  $('btn-formula-help').onclick = toggleFormulaHelp;
  $('btn-cf-add').onclick = () => {
    CUSTOM.push('opener');
    renderCustom();
    afterCustomChange();
  };

  $('btn-changelog').onclick = openChangelog;
  $('btn-history').onclick = openHistory;
  $('btn-about').onclick = openAbout;
  $('btn-cw').onclick = openCopywriting;
  $('btn-theme').onclick = toggleTheme;

  $('btn-tools-download').onclick = startToolsDownload;
  $('btn-tools-recheck').onclick = recheckTools;
  $('btn-tools-dir').onclick = () => W().open_tools_dir();

  initDropZone();

  $('dialog-close').onclick = closeDialog;
  $('overlay').onclick = closeDialog;

  document.querySelectorAll('input[name="mode"]').forEach((r) => {
    r.onchange = () => { syncModePanels(); onCfgChanged(); };
  });
  document.querySelectorAll('input[name="naming"]').forEach((r) => {
    r.onchange = () => { syncNaming(); onCfgChanged(); };
  });
  $('formula-type').onchange = () => { syncFormulaDesc(); onCfgChanged(); };

  // 改完任意输入框：保存配置 + 延迟重算
  document.querySelectorAll('input, select').forEach((el) => {
    el.addEventListener('change', onCfgChanged);
  });
  $('count').addEventListener('input', () => {
    if (!PREVIEW) $('foot-total').textContent = $('count').value || '0';
  });

  // 关闭窗口前保存
  window.addEventListener('beforeunload', () => {
    try { W().save_state(collectCfg(), DIRS, THEME); } catch (e) {}
  });

  syncFormulaDesc();
}
