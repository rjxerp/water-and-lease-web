/* 水电费管理系统 Web 版 - 公共工具 */
const $ = s => document.querySelector(s);

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
  })[c]);
}

function fmtMoney(v) {
  return Number(v || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

let toastTimer = null;
function toast(msg, type = 'ok') {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast show' + (type === 'error' ? ' error' : type === 'warn' ? ' warn' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.className = 'toast', 3000);
}

async function api(url, opts = {}) {
  const o = { method: opts.method || 'GET', headers: {}, credentials: 'same-origin' };
  if (opts.body instanceof FormData) {
    o.body = opts.body;
  } else if (opts.body) {
    o.headers['Content-Type'] = 'application/json';
    o.body = opts.body;
  }
  try {
    const res = await fetch(url, o);
    // E5：401/403 补齐默认提示，避免调用方 toast(r.msg) 显示 undefined
    if (res.status === 401) { toast('登录已失效，请重新登录', 'warn'); window.location = '/login'; return { ok: false, msg: '请重新登录' }; }
    if (res.status === 403) { toast('需要管理员权限', 'error'); return { ok: false, msg: '需要管理员权限' }; }
    const data = await res.json();
    return data;
  } catch (e) {
    toast('网络错误: ' + e.message, 'error');
    return { ok: false };
  }
}

function showModal() {
  const m = $('#modal');
  if (m) m.style.display = 'flex';
}
function closeModal() {
  const m = $('#modal');
  if (m) m.style.display = 'none';
}
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });

// ============ 表格列排序（点击表头，前端行排序） ============
function initSortable() {
  document.querySelectorAll('table.sortable').forEach(tb => {
    tb.querySelectorAll('thead th').forEach((th, idx) => {
      const label = th.textContent.trim();
      if (!label || label === '操作' || th.dataset.sort === 'no') return;
      th.style.cursor = 'pointer';
      th.title = '点击排序';
      th.addEventListener('click', () => sortTable(tb, idx, th));
    });
  });
}
function sortTable(tb, idx, th) {
  const tbody = tb.querySelector('tbody');
  if (!tbody) return;
  const rows = Array.from(tbody.querySelectorAll('tr')).filter(r => !r.classList.contains('row-total'));
  const asc = th.dataset.dir !== 'asc';
  tb.querySelectorAll('thead th').forEach(h => { if (h !== th) delete h.dataset.dir; });
  th.dataset.dir = asc ? 'asc' : 'desc';
  rows.sort((a, b) => {
    const av = a.children[idx] ? a.children[idx].textContent.trim() : '';
    const bv = b.children[idx] ? b.children[idx].textContent.trim() : '';
    const an = parseFloat(av.replace(/[,\s元%]/g, ''));
    const bn = parseFloat(bv.replace(/[,\s元%]/g, ''));
    const numA = !isNaN(an) && av !== '';
    const numB = !isNaN(bn) && bv !== '';
    let r;
    if (numA && numB) r = an - bn;
    else r = av.localeCompare(bv, 'zh-CN', { numeric: true });
    return asc ? r : -r;
  });
  rows.forEach(r => tbody.appendChild(r));
  th.textContent = th.textContent.replace(/[▲▼]$/, '') + (asc ? ' ▲' : ' ▼');
}
initSortable();

// ============ 分页控件（P4） ============
// cfg: { target, page, pages, total, size, onGo(page), onSize(size) }
function makePager(cfg) {
  const el = $(cfg.target);
  if (!el) return;
  el.innerHTML = '';
  const page = cfg.page || 1;
  const pages = cfg.pages || 0;
  const total = cfg.total || 0;
  if (pages <= 1) return;  // 单页/无数据时不显示分页条

  const wrap = document.createElement('div');
  wrap.className = 'pager';

  const info = document.createElement('span');
  info.className = 'pager-info';
  info.textContent = `共 ${total} 条，第 ${page}/${pages} 页`;
  wrap.appendChild(info);

  const sizeSel = document.createElement('select');
  sizeSel.className = 'input pager-size';
  [10, 20, 50, 100].forEach(s => {
    const o = document.createElement('option');
    o.value = s; o.textContent = `每页 ${s} 条`;
    if (s === (cfg.size || 20)) o.selected = true;
    sizeSel.appendChild(o);
  });
  sizeSel.onchange = () => cfg.onSize && cfg.onSize(parseInt(sizeSel.value, 10));
  wrap.appendChild(sizeSel);

  const nav = document.createElement('div');
  nav.className = 'pager-nav';
  const mkBtn = (txt, disabled, fn, cls) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn btn-sm' + (cls ? ' ' + cls : '');
    b.textContent = txt; b.disabled = !!disabled;
    if (fn) b.onclick = fn;
    return b;
  };
  nav.appendChild(mkBtn('首页', page <= 1, () => cfg.onGo && cfg.onGo(1)));
  nav.appendChild(mkBtn('上一页', page <= 1, () => cfg.onGo && cfg.onGo(page - 1)));
  pageNums(page, pages).forEach(n => {
    if (n === '...') {
      const s = document.createElement('span');
      s.className = 'pager-ellipsis'; s.textContent = '…';
      nav.appendChild(s);
    } else {
      nav.appendChild(mkBtn(String(n), false, () => cfg.onGo && cfg.onGo(n), n === page ? 'btn-primary' : ''));
    }
  });
  nav.appendChild(mkBtn('下一页', page >= pages, () => cfg.onGo && cfg.onGo(page + 1)));
  nav.appendChild(mkBtn('末页', page >= pages, () => cfg.onGo && cfg.onGo(pages)));
  wrap.appendChild(nav);
  el.appendChild(wrap);
}

function pageNums(page, pages) {
  const win = 2;
  const start = Math.max(1, page - win);
  const end = Math.min(pages, page + win);
  const out = [];
  if (start > 1) out.push(1);
  if (start > 2) out.push('...');
  for (let i = start; i <= end; i++) out.push(i);
  if (end < pages - 1) out.push('...');
  if (end < pages) out.push(pages);
  return out;
}

/* ============ 侧边栏折叠 / 展开 ============ */
function toggleSidebar(force) {
  const layout = document.querySelector('.layout');
  const btn = document.getElementById('sb-toggle');
  const ico = document.getElementById('sb-toggle-ico');
  if (!layout) return;

  const next = (typeof force === 'boolean')
    ? force
    : !layout.classList.contains('sb-collapsed');

  layout.classList.toggle('sb-collapsed', next);
  // 收起后按钮图标指向右侧（展开），展开时指向左侧（收起）
  if (ico) ico.innerHTML = next ? '&#8250;' : '&#8249;';
  if (btn) {
    const label = next ? '展开侧边栏' : '收起侧边栏';
    btn.setAttribute('title', label);
    btn.setAttribute('aria-label', label);
    btn.setAttribute('aria-expanded', String(!next));
  }
  try { localStorage.setItem('sbCollapsed', next ? '1' : '0'); } catch (e) {}
}

/* 首屏按上次状态还原（默认展开） */
(function initSidebarState() {
  let saved = null;
  try { saved = localStorage.getItem('sbCollapsed'); } catch (e) {}
  if (saved === '1') toggleSidebar(true);
})();

/* ============ 修改密码弹窗（全站通用，2026-10-01 新增） ============ */
// 背景：系统原本只有「管理员重置他人密码」，普通用户没有自助改密入口。
// 这里用动态 DOM 构造弹窗，任意页面（含弱口令警告条）都能直接调用。
function openPwdModal() {
  let m = $('#pwd-modal');
  if (!m) {
    m = document.createElement('div');
    m.id = 'pwd-modal';
    m.className = 'pwd-modal';
    m.innerHTML = `
      <div class="pwd-modal-box" role="dialog" aria-modal="true" aria-label="修改密码">
        <div class="pwd-modal-title">修改密码</div>
        <div class="field"><label for="pwd-old">当前密码</label>
          <input id="pwd-old" class="input" type="password" autocomplete="current-password"></div>
        <div class="field"><label for="pwd-new">新密码（至少 8 位，含字母和数字）</label>
          <input id="pwd-new" class="input" type="password" autocomplete="new-password"></div>
        <div class="field"><label for="pwd-confirm">确认新密码</label>
          <input id="pwd-confirm" class="input" type="password" autocomplete="new-password"></div>
        <div id="pwd-msg" class="pwd-msg"></div>
        <div class="pwd-modal-actions">
          <button type="button" class="btn" onclick="closePwdModal()">取消</button>
          <button type="button" class="btn btn-primary" id="pwd-submit" onclick="submitPwd()">确认修改</button>
        </div>
      </div>`;
    document.body.appendChild(m);
    // 点击遮罩关闭
    m.addEventListener('click', e => { if (e.target === m) closePwdModal(); });
    // 回车提交
    m.addEventListener('keydown', e => { if (e.key === 'Enter') submitPwd(); });
  }
  m.style.display = 'flex';
  const el = $('#pwd-old');
  if (el) el.focus();
}

function closePwdModal() {
  const m = $('#pwd-modal');
  if (m) m.style.display = 'none';
  ['pwd-old', 'pwd-new', 'pwd-confirm'].forEach(id => { const e = $('#' + id); if (e) e.value = ''; });
  const msg = $('#pwd-msg');
  if (msg) { msg.textContent = ''; msg.className = 'pwd-msg'; }
}

async function submitPwd() {
  const oldP = $('#pwd-old').value;
  const newP = $('#pwd-new').value;
  const cfm = $('#pwd-confirm').value;
  const msg = $('#pwd-msg');
  const show = (t, bad) => { msg.textContent = t; msg.className = 'pwd-msg' + (bad ? ' err' : ' ok'); };
  if (!oldP) return show('请输入当前密码', true);
  // 与后端 core/web_data.py 的 check_password 同口径：≥8 位 + 含字母 + 含数字 + UTF-8 ≤72 字节
  // （此前这里写「至少 4 位」，后端已是 8 位，导致 4~7 位密码在前端放行、提交后才被服务端打回。）
  if (!newP || newP.length < 8) return show('新密码至少 8 位', true);
  if (!/\p{L}/u.test(newP) || !/\p{Nd}/u.test(newP)) return show('新密码必须同时包含字母和数字', true);
  if (new TextEncoder().encode(newP).length > 72) return show('新密码过长（UTF-8 编码后不得超过 72 字节）', true);
  if (newP !== cfm) return show('两次输入的新密码不一致', true);
  const btn = $('#pwd-submit');
  btn.disabled = true;
  const r = await api('/api/profile/password', {
    method: 'POST',
    body: JSON.stringify({ old_password: oldP, new_password: newP, confirm_password: cfm })
  });
  btn.disabled = false;
  if (!r.ok) return show(r.msg || '修改失败', true);
  closePwdModal();
  const banner = $('#weak-pwd-banner');
  if (banner) banner.remove();   // 弱口令警告条：改密成功后立即移除
  // 2026-11-20：改密后服务端已清空当前会话（口令指纹随密码一起变了，
  // 旧会话留着等于给了别人一把"不用输密码"的钥匙）→ 必须重新登录。
  if (r.relogin) {
    toast('密码修改成功，请重新登录');
    setTimeout(() => { window.location = '/login'; }, 800);
    return;
  }
  toast('密码修改成功');
}
