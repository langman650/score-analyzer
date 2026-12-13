// WorkBuddy · 成绩分析 前端。所有接口走后端 /api/*，按登录用户隔离，数据只在本地。
const $ = (id) => document.getElementById(id);
const TOKEN_KEY = 'score_token';
let ME = null; // {id, phone, nickname}
let META = null; // /api/meta 返回的部署开关
let CUR_STUDENT_ID = null; // 当前选中的学生档案 id（null 表示尚未加载）

// 需要自动注入 student_id 的业务数据接口（按前缀匹配）。
// 这些接口都按「当前学生」隔离数据；auth/meta/students/settings/admin 等不需要。
const STUDENT_SCOPED_PATHS = [
  '/api/exams', '/api/curve', '/api/mistakes', '/api/weakpoints', '/api/review',
];

function _isStudentScoped(path) {
  return STUDENT_SCOPED_PATHS.some(p => path === p || path.startsWith(p + '/') || path.startsWith(p + '?'));
}

// 全局错误横幅：任何未捕获的 JS 错误直接显示在页面上，方便远程定位
window.addEventListener('error', (e) => {
  let el = document.getElementById('js-error-banner');
  if (!el) {
    el = document.createElement('div');
    el.id = 'js-error-banner';
    el.style.cssText = 'position:fixed;bottom:0;left:0;right:0;background:#dc2626;color:#fff;' +
      'padding:8px 14px;font:14px/1.4 sans-serif;z-index:99999;white-space:pre-wrap';
    document.body && document.body.appendChild(el);
  }
  el.textContent = '页面脚本错误：' + e.message + '（' + (e.filename || '').split('/').pop() + ':' + e.lineno + '）';
});

// ---------------- 请求封装（自动带 token，401 弹登录） ----------------
async function api(path, opts = {}) {
  // 多学生隔离：对业务数据接口自动注入当前 student_id（GET 走 query，POST 走 body）
  if (CUR_STUDENT_ID != null && _isStudentScoped(path)) {
    if (opts.method === 'POST' && opts.body) {
      try {
        const b = JSON.parse(opts.body);
        if (b && typeof b === 'object' && b.student_id == null) b.student_id = CUR_STUDENT_ID;
        opts = Object.assign({}, opts, { body: JSON.stringify(b) });
      } catch (_) { /* body 非 JSON 则跳过 */ }
    } else if (opts.method === 'POST') {
      opts = Object.assign({}, opts, { body: JSON.stringify({ student_id: CUR_STUDENT_ID }) });
    } else {
      const sep = path.includes('?') ? '&' : '?';
      path = path + sep + 'student_id=' + encodeURIComponent(CUR_STUDENT_ID);
    }
  }
  const headers = Object.assign({}, opts.headers || {});
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const ctrl = opts.timeout ? new AbortController() : null;
  let timer = null;
  if (ctrl) {
    timer = setTimeout(() => ctrl.abort(), opts.timeout);
  }
  let r;
  try {
    r = await fetch(path, Object.assign({}, opts, { headers, signal: ctrl ? ctrl.signal : undefined }));
  } catch (e) {
    if (ctrl && (e.name === 'AbortError' || (e.name === 'TimeoutError'))) {
      throw new Error('识别超时：服务响应太慢，请稍后重试');
    }
    // fetch 本身抛错（断网 / 服务器连不上 / 请求被拦截 / 超时），给可读提示而非一句 "Failed to fetch"
    throw new Error('网络请求失败：' + (navigator.onLine === false
      ? '当前处于离线状态，请检查网络连接'
      : '无法连接服务器（可能网络断开或服务未启动）'));
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (r.status === 401) {
    // 认证接口自身的 401 是「账号或密码不对」之类的正常业务错误，要原样吐给登录框显示，
    // 不能当成「登录已过期」把登录框关掉 —— 否则输错密码的人看不到「密码错误」提示，
    // 反而看到一句莫名其妙的「登录已过期」（登录框还被顺手藏起来）。
    if (/^\/api\/auth\//.test(path)) {
      const d = await r.json().catch(() => ({}));
      const err = new Error(d.detail || d.error || '请求失败');
      err.status = r.status;
      err.data = d;
      throw err;
    }
    localStorage.removeItem(TOKEN_KEY);   // token 已失效，立即清掉，避免下次又拿坏 token 请求
    // 不再冷不丁弹登录框：回到未登录首页，告诉用户原因，要登录自己点
    showGuest('登录已过期，请重新登录后再操作');
    throw new Error('未登录');
  }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    // 把状态码和原始响应挂到 Error 上：409「同名考试」这类需要前端分支处理的场景要用
    const err = new Error(d.detail || d.error || '请求失败');
    err.status = r.status;
    err.data = d;
    throw err;
  }
  return d;
}

async function postJSON(path, body) {
  return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

// ---------------- 账号：登录 / 注册 / 重置 ----------------
function authMsg(text, kind) {
  const el = $('auth-msg');
  el.textContent = text || '';
  el.className = 'auth-msg' + (kind ? ' ' + kind : '');
}

function showAuth(msg) {
  $('auth-gate').classList.remove('hidden');
  if (msg) authMsg(msg, 'err');
}

// 主动打开登录框（只有用户点了「登录」入口才会走到这里）
function openAuth(mode) {
  showAuth('');
  switchAuthMode(mode || 'login');
  const first = document.querySelector('#form-' + (mode || 'login') + ' input');
  if (first) setTimeout(() => first.focus(), 30);
}
window.openAuth = openAuth;

// 关闭登录框：留在当前页面（未登录就是空白首页），绝不强制登录
function closeAuth() {
  $('auth-gate').classList.add('hidden');
  authMsg('');
}

function hideAuth() {
  $('auth-gate').classList.add('hidden');
  authMsg('');
  enterApp();
}

// 进入已登录界面：恢复全部页签与操作入口
function enterApp() {
  document.body.classList.remove('guest');
  $('guest-area').classList.add('hidden');
  $('user-area').classList.remove('hidden');
  document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('hidden'));
  const active = document.querySelector('.tabs button.active')
    || document.querySelector('.tabs button[data-tab="curve"]');
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('active', b === active));
  document.querySelectorAll('main section').forEach(s => s.classList.add('hidden'));
  const sec = $('tab-' + active.dataset.tab);
  if (sec) sec.classList.remove('hidden');
  $('curve-empty').classList.add('hidden');
  // 移动端底部导航：登录后显示
  const mn = $('mobile-nav');
  if (mn) mn.classList.remove('hidden');
}

// 退出/未登录首页：不弹登录框，只留一个空白的成绩曲线页 + 登录入口
function showGuest(msg) {
  ME = null;
  CUR_STUDENT_ID = null;
  _students = [];
  const sw = $('student-switcher');
  if (sw) sw.classList.add('hidden');
  document.body.classList.add('guest');
  document.querySelectorAll('.auth-gate').forEach(m => m.classList.add('hidden'));
  $('user-area').classList.add('hidden');
  $('guest-area').classList.remove('hidden');
  closeUserMenu();
  if (_chart) { _chart.destroy(); _chart = null; }
  // 未登录只有成绩曲线这一页；错题、薄弱点都要登录才有数据
  document.querySelectorAll('.tabs button').forEach(b => {
    const onlyCurve = b.dataset.tab === 'curve';
    b.classList.toggle('hidden', !onlyCurve);
    b.classList.toggle('active', onlyCurve);
  });
  document.querySelectorAll('main section').forEach(s => s.classList.add('hidden'));
  $('tab-curve').classList.remove('hidden');
  // 未登录时隐藏移动端底部导航
  const mn0 = $('mobile-nav');
  if (mn0) mn0.classList.add('hidden');
  // 清掉上一段会话残留在 DOM 里的数据，避免下次登录前短暂看到别人的成绩
  ['exam-list', 'curve-alerts', 'weak-list'].forEach(id => {
    const el = $(id);
    if (el) el.innerHTML = '';
  });
  const mt = $('mistake-table');
  if (mt && mt.querySelector('tbody')) mt.querySelector('tbody').innerHTML = '';
  $('curve-subject').innerHTML = '<option value="">（登录后可选择科目）</option>';
  $('curve-title').textContent = '成绩曲线';
  const empty = $('curve-empty');
  empty.classList.remove('hidden');
  empty.innerHTML = '<div style="font-size:14px;margin-bottom:12px">'
    + esc(msg || '还没有登录。登录后可以查看孩子的成绩曲线、错题整理和薄弱点统计。')
    + '</div><button class="primary" onclick="openAuth(\'login\')">登录 / 注册</button>';
}

$('auth-close').addEventListener('click', closeAuth);
$('auth-cancel').addEventListener('click', closeAuth);
$('auth-gate').addEventListener('click', (e) => { if (e.target === $('auth-gate')) closeAuth(); });
$('btn-login-open').addEventListener('click', () => openAuth('login'));

// ---------------- 头像下拉菜单 ----------------
function closeUserMenu() {
  const menu = $('user-menu');
  if (menu) menu.classList.add('hidden');
  const btn = $('avatar-btn');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

$('avatar-btn').addEventListener('click', (e) => {
  e.stopPropagation();
  const menu = $('user-menu');
  const willOpen = menu.classList.contains('hidden');
  menu.classList.toggle('hidden', !willOpen);
  $('avatar-btn').setAttribute('aria-expanded', String(willOpen));
});
document.addEventListener('click', (e) => {
  const area = $('user-area');
  if (!area || !area.contains(e.target)) closeUserMenu();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { closeUserMenu(); closeAuth(); closeMistakeDetail(); closeWeakDetail(); }
});

function switchAuthMode(mode) {
  document.querySelectorAll('.auth-switch button').forEach(b =>
    b.classList.toggle('active', b.dataset.mode === mode));
  ['login', 'register', 'reset'].forEach(m =>
    $('form-' + m).classList.toggle('hidden', m !== mode));
  const titles = { login: '登录', register: '注册', reset: '重置密码' };
  $('auth-title').textContent = titles[mode];
  authMsg('');
}
document.querySelectorAll('.auth-switch button').forEach(b =>
  b.addEventListener('click', () => switchAuthMode(b.dataset.mode)));

// 验证码按钮：60 秒倒计时（后端也会拦，这里只是体验）
function bindSendCode(btn, phoneId, purpose) {
  let timer = null;
  btn.addEventListener('click', async () => {
    // 注册关闭时前端直接禁用入口（META 已拉取），不再让用户点了才收 403
    if (purpose === 'register' && META && META.register_enabled === false) {
      return authMsg('自助注册已关闭，请联系管理员开通账号', 'err');
    }
    const phone = $(phoneId).value.trim();
    if (!/^1\d{10}$/.test(phone)) return authMsg('请输入 11 位手机号', 'err');
    btn.disabled = true;
    try {
      const d = await postJSON('/api/auth/send-code', { phone, purpose });
      authMsg(d.dev_code ? `验证码已生成（自用模式）：${d.dev_code}` : '验证码已发送，5 分钟内有效', 'ok');
      let left = 60;
      btn.textContent = left + 's';
      timer = setInterval(() => {
        left -= 1;
        btn.textContent = left + 's';
        if (left <= 0) { clearInterval(timer); btn.disabled = false; btn.textContent = '获取验证码'; }
      }, 1000);
    } catch (e) {
      btn.disabled = false;
      authMsg(e.message, 'err');
    }
  });
}
bindSendCode($('reg-send'), 'reg-phone', 'register');
bindSendCode($('reset-send'), 'reset-phone', 'reset');

async function onAuthed(d) {
  localStorage.setItem(TOKEN_KEY, d.token);
  ME = d.user;
  hideAuth();    // 先恢复已登录的页签与操作入口
  applyUser();   // 再按身份填昵称/头像、显隐用户管理
  await loadStudents();  // 加载孩子档案，确定当前学生并渲染切换器（多孩账号必需）
  initData();
}

function applyUser() {
  if (!ME) return;
  const nick = ME.nickname || '我';
  $('user-nick').textContent = nick;
  $('avatar-initial').textContent = (nick.trim()[0] || '·').toUpperCase();
  $('menu-nick').textContent = nick;
  // 手机号中间四位打码：这是给孩子做成绩记录的工具，昵称/号码别在公共屏幕上全露
  $('menu-phone').textContent = ME.phone
    ? '手机号 ' + String(ME.phone).replace(/^(\d{3})\d{4}(\d{4})$/, '$1****$2')
    : '';
  $('curve-title').innerHTML = `${esc(ME.nickname)} 的成绩曲线 <span class="hint">（双轴：绝对分 + 得分率＝得分÷满分，两条红色警戒线）</span>`;
  $('mistake-title').textContent = `${ME.nickname} 的错题整理`;
  $('weak-title').innerHTML = `${esc(ME.nickname)} 的薄弱点统计 <span class="hint">（按知识点汇总已确认错题）</span>`;
  // 管理员显示「用户管理」入口；普通用户隐藏
  const isAdmin = !!ME.is_admin;
  const tabBtn = $('tab-admin-btn');
  if (tabBtn) tabBtn.classList.toggle('hidden', !isAdmin);
  if (!isAdmin) {
    $('tab-admin').classList.add('hidden');
    const tab = document.querySelector('.tabs button[data-tab="admin"]');
    if (tab) tab.classList.remove('active');
  }
}

$('form-login').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const d = await postJSON('/api/auth/login', {
      phone: $('login-phone').value.trim(), password: $('login-password').value,
    });
    onAuthed(d);
  } catch (err) { authMsg(err.message, 'err'); }
});

$('form-register').addEventListener('submit', async (e) => {
  e.preventDefault();
  const phone = $('reg-phone').value.trim();
  const password = $('reg-password').value;
  if (password.length < 8 || !/[A-Za-z]/.test(password) || !/\d/.test(password)) {
    return authMsg('密码至少 8 位，需包含字母和数字', 'err');
  }
  try {
    const d = await postJSON('/api/auth/register', {
      phone, password, nickname: $('reg-nickname').value.trim(), code: $('reg-code').value.trim(),
    });
    onAuthed(d);
    authMsg('注册成功', 'ok');
  } catch (err) { authMsg(err.message, 'err'); }
});

// 重置密码：手机号 + 短信验证码验证身份 + 自设新密码，旧密码立即作废。
$('form-reset').addEventListener('submit', async (e) => {
  e.preventDefault();
  const phone = $('reset-phone').value.trim();
  const code = $('reset-code').value.trim();
  const newPwd = $('reset-password').value;
  if (!code) return authMsg('请输入短信验证码', 'err');
  if (newPwd.length < 8 || !/[A-Za-z]/.test(newPwd) || !/\d/.test(newPwd)) {
    return authMsg('密码至少 8 位，需包含字母和数字', 'err');
  }
  try {
    await postJSON('/api/auth/reset', { phone, code, new_password: newPwd });
    switchAuthMode('login');
    $('login-phone').value = phone;
    authMsg('密码已重置，请用新密码登录', 'ok');
  } catch (err) { authMsg(err.message, 'err'); }
});

$('btn-logout').addEventListener('click', async () => {
  closeUserMenu();
  try { await postJSON('/api/auth/logout', {}); } catch (_) { /* token 可能已过期 */ }
  localStorage.removeItem(TOKEN_KEY);
  document.querySelectorAll('.tabs button, .mobile-nav button').forEach(b => b.classList.toggle('active', b.dataset.tab === 'curve'));
  // 退出就回首页，不再甩一个登录框逼人重登；想再登录自己点右上角
  showGuest('已退出登录。需要继续查看时，点上面的「登录 / 注册」就好。');
});

// ---------------- 改昵称 ----------------
$('btn-nickname').addEventListener('click', () => {
  closeUserMenu();
  $('nick-input').value = ME ? ME.nickname : '';
  $('nick-msg').textContent = '';
  $('nick-msg').className = 'auth-msg';
  $('nick-modal').classList.remove('hidden');
  setTimeout(() => $('nick-input').focus(), 30);
});
$('nick-cancel').addEventListener('click', () => $('nick-modal').classList.add('hidden'));
$('nick-close').addEventListener('click', () => $('nick-modal').classList.add('hidden'));
$('nick-save').addEventListener('click', async () => {
  const msg = (t, k) => { const el = $('nick-msg'); el.textContent = t; el.className = 'auth-msg ' + (k || ''); };
  const nickname = $('nick-input').value.trim();
  if (!nickname) return msg('昵称不能为空', 'err');
  try {
    const d = await postJSON('/api/auth/nickname', { nickname });
    ME = Object.assign({}, ME, { nickname: d.nickname || nickname });
    applyUser();
    msg('昵称已更新', 'ok');
    setTimeout(() => $('nick-modal').classList.add('hidden'), 700);
  } catch (e) { msg(e.message, 'err'); }
});

$('btn-change-pw').addEventListener('click', () => {
  closeUserMenu();
  $('pw-modal').classList.remove('hidden');
  $('pw-old').value = ''; $('pw-new').value = ''; $('pw-msg').textContent = '';
});
$('pw-cancel').addEventListener('click', () => $('pw-modal').classList.add('hidden'));
$('pw-save').addEventListener('click', async () => {
  const msg = (t, k) => { const el = $('pw-msg'); el.textContent = t; el.className = 'auth-msg ' + (k || ''); };
  try {
    await postJSON('/api/auth/change-passwd', {
      old_password: $('pw-old').value, new_password: $('pw-new').value,
    });
    msg('密码已修改', 'ok');
    setTimeout(() => $('pw-modal').classList.add('hidden'), 800);
  } catch (e) { msg(e.message, 'err'); }
});

// ---------------- Tab 切换 ----------------
// 统一的 tab 切换：顶部 .tabs 与移动端底部 .mobile-nav 共享同一份状态与行为
function switchTab(tab) {
  if (!ME) return;   // 未登录时只有空白首页，别去请求需要登录的接口
  // 同步顶部 + 底部两处导航的 active 态
  document.querySelectorAll('.tabs button, .mobile-nav button').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === tab);
  });
  document.querySelectorAll('main section').forEach((s) => s.classList.add('hidden'));
  const sec = $('tab-' + tab);
  if (sec) sec.classList.remove('hidden');
  if (tab === 'curve') { loadSubjects(); loadExamList(); }
  if (tab === 'weak') loadWeak();
  if (tab === 'mistake') loadMistakeList();
  if (tab === 'review') loadReview();
  if (tab === 'admin') { loadAdminUsers(); loadAdminSuggests(); }
}

document.querySelectorAll('.tabs button, .mobile-nav button').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

// ---------------- 图片上传（多图 + 删除，最多 5 张） ----------------
const MAX_UPLOAD = 5;   // 一次最多上传 5 张图片
const _objectUrls = {};   // 记录 blob URL，避免重复创建

// 每个上传框独立维护一份已选文件列表（File 对象，按加入顺序）
function bindDrop(dropId, fileId, previewsId, onFiles) {
  const drop = $(dropId), fileInput = $(fileId), previews = $(previewsId);
  let files = [];   // 已选 File 列表

  function render() {
    previews.innerHTML = files.map((f) => `
      <div class="preview-item">
        <img src="${_objectUrls[f._objKey] || ''}" alt="">
        <button type="button" class="rm" data-rm="${files.indexOf(f)}" title="删除这张">×</button>
      </div>`).join('');
    const cnt = document.createElement('div');
    cnt.className = 'preview-count';
    cnt.textContent = files.length ? `已选 ${files.length} / ${MAX_UPLOAD} 张` : '';
    previews.appendChild(cnt);
  }
  function refresh() {
    render();
    previews.querySelectorAll('.rm').forEach(b => b.addEventListener('click', (e) => {
      const i = parseInt(b.dataset.rm, 10);
      files.splice(i, 1);
      refresh();
      // 删除后：有剩余图片就重新识别，清空就清掉结果和状态
      if (files.length) {
        showDropStatus(drop, `正在识别 ${files.length} 张照片，请稍候…`, 'loading');
        onFiles(files.slice());
      } else {
        clearDropStatus(drop);
      }
    }));
  }

  function addFiles(list) {
    const arr = Array.from(list);
    // 先生成每张的 blob URL
    arr.forEach(f => {
      const k = f.name + '_' + Date.now() + '_' + Math.random();
      _objectUrls[k] = URL.createObjectURL(f);
      f._objKey = k;
    });
    if (files.length + arr.length > MAX_UPLOAD) {
      const room = MAX_UPLOAD - files.length;
      showDropStatus(drop, room > 0 ? `最多只能上传 ${MAX_UPLOAD} 张，已忽略超出部分` : `最多只能上传 ${MAX_UPLOAD} 张`, 'err');
      arr.splice(room);
      if (!arr.length) return;
    }
    files = files.concat(arr);
    refresh();
    if (META && !META.vision_ready) {
      showDropStatus(drop, META.vision_message || '照片识别暂未启用，请联系管理员', 'err');
      return;
    }
    showDropStatus(drop, `正在识别 ${files.length} 张照片，已等待 0 秒…`, 'loading');
    onFiles(files);
  }

  drop.addEventListener('click', () => fileInput.click());
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('dragover'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('dragover'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault(); drop.classList.remove('dragover');
    if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });
  fileInput.addEventListener('change', () => {
    if (fileInput.files.length) { addFiles(fileInput.files); fileInput.value = ''; }
  });
  // 暴露当前文件列表与清空方法，供删除/识别后清空
  drop._getFiles = () => files;
  drop._clearFiles = () => { files = []; refresh(); };
}

// 上传框内的状态提示（识别中 / 成功 / 失败），避免用 alert（会被部分浏览器拦截）
// kind: '' | 'loading' | 'ok' | 'err'；retry 传回调则在失败条上渲染「重试」按钮
function showDropStatus(drop, text, kind, retry) {
  let el = drop.querySelector('.drop-status');
  if (!el) {
    el = document.createElement('div');
    el.className = 'drop-status';
    drop.appendChild(el);
  }
  el.className = 'drop-status' + (kind ? ' ' + kind : '');
  el.textContent = '';
  const span = document.createElement('span');
  span.textContent = text || '';
  el.appendChild(span);
  if (kind === 'err' && retry) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'drop-retry';
    btn.textContent = '重试';
    btn.addEventListener('click', () => { el.remove(); retry(); });
    el.appendChild(btn);
  }
}
function clearDropStatus(drop) {
  const el = drop.querySelector('.drop-status');
  if (el) el.remove();
}

async function uploadFile(path, fileOrFiles, timeoutMs) {
  const fd = new FormData();
  const arr = Array.isArray(fileOrFiles) ? fileOrFiles : [fileOrFiles];
  arr.forEach(f => fd.append('files', f, f.name));
  return api(path, { method: 'POST', body: fd, timeout: timeoutMs });
}

// 识别请求统一封装：动态进度计时 + 超时保护。返回识别结果对象（失败抛错由调用方处理）。
// 视觉 API 慢，一张复杂试卷（10 题带解题过程）实测约 120 秒；多张并行。
// 这里超时取 210s，覆盖后端单张 180s 上限，避免请求还没回来前端就先放弃。
async function runVision(drop, files, path) {
  const total = files.length;
  const t0 = Date.now();
  let timer = setInterval(() => {
    const sec = Math.round((Date.now() - t0) / 1000);
    // 分段提示：让用户知道慢是正常的，别以为卡死了
    let hint = '';
    if (sec >= 60) hint = '（试卷题目多时需要 1~2 分钟，正在逐题识别，请勿关闭页面）';
    else if (sec >= 25) hint = '（图片较多/服务繁忙时会更慢，请耐心等待）';
    showDropStatus(drop, `正在识别 ${total} 张照片，已等待 ${sec} 秒…${hint}`, 'loading');
  }, 1000);
  try {
    return await uploadFile(path, files, 210000);
  } finally {
    clearInterval(timer);
  }
}

// ============ 成绩曲线 ============

bindDrop('score-drop', 'score-file', 'score-previews', async (files) => {
  const drop = $('score-drop');
  $('score-extract-result').classList.add('hidden');
  try {
    const d = await runVision(drop, files, '/api/extract/scores');
    if (!d.ok) {
      clearDropStatus(drop);
      showDropStatus(drop, '识别失败：' + (d.error || '未知错误'), 'err',
        () => doExtractScores(drop));
      return;
    }
    $('exam-name').value = d.exam_name || '';
    $('exam-date').value = d.exam_date || '';
    markDateMissing(!d.exam_date);   // 日期没识别到就高亮，提醒家长补填（F9）
    markNameMissing(!d.exam_name);   // 名称没抄到也高亮：空着让家长手抄，不许模型编
    renderScoreTable(d.scores);
    // 缩略图：识别成功返回 thumbnail 相对路径，展示预览；入库时带上写进考试
    _pendingThumb = d.thumbnail || '';
    showThumbPreview(_pendingThumb);
    clearDropStatus(drop);
    let okMsg = '识别成功，共 ' + (d.scores || []).length + ' 科，请核对后入库';
    if (d._partial_errors && d._partial_errors.length) {
      okMsg += '（其中 ' + d._partial_errors.length + ' 张未识别出成绩）';
    }
    showDropStatus(drop, okMsg, 'ok');
    $('score-extract-result').classList.remove('hidden');
    $('score-extract-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    clearDropStatus(drop);
    showDropStatus(drop, '识别失败：' + e.message, 'err', () => doExtractScores(drop));
  }
});

// 失败重试：用当前已选文件重新走一遍识别（不重新选图）
async function doExtractScores(drop) {
  const files = drop._getFiles();
  if (!files || !files.length) { clearDropStatus(drop); return; }
  $('score-extract-result').classList.add('hidden');
  showDropStatus(drop, `正在识别 ${files.length} 张照片，已等待 0 秒…`, 'loading');
  try {
    const d = await runVision(drop, files, '/api/extract/scores');
    if (!d.ok) {
      clearDropStatus(drop);
      showDropStatus(drop, '识别失败：' + (d.error || '未知错误'), 'err', () => doExtractScores(drop));
      return;
    }
    $('exam-name').value = d.exam_name || '';
    $('exam-date').value = d.exam_date || '';
    markDateMissing(!d.exam_date);
    markNameMissing(!d.exam_name);
    renderScoreTable(d.scores);
    _pendingThumb = d.thumbnail || '';
    showThumbPreview(_pendingThumb);
    clearDropStatus(drop);
    let okMsg = '识别成功，共 ' + (d.scores || []).length + ' 科，请核对后入库';
    if (d._partial_errors && d._partial_errors.length) okMsg += '（其中 ' + d._partial_errors.length + ' 张未识别出成绩）';
    showDropStatus(drop, okMsg, 'ok');
    $('score-extract-result').classList.remove('hidden');
    $('score-extract-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    clearDropStatus(drop);
    showDropStatus(drop, '识别失败：' + e.message, 'err', () => doExtractScores(drop));
  }
}

let _pendingThumb = '';   // 识别成功后暂存的缩略图相对路径，入库时随 payload 写进考试

// 用带 token 的 fetch 拉图转 blob URL（img 标签带不了 Authorization header，
// 也避免把 token 拼进 URL 泄露）。失败时静默，不打断主流程。
async function loadThumbImg(img, url) {
  try {
    const token = localStorage.getItem(TOKEN_KEY);
    const resp = await fetch(url, token ? { headers: { 'Authorization': 'Bearer ' + token } } : {});
    if (!resp.ok) return;
    const blob = await resp.blob();
    img.src = URL.createObjectURL(blob);
  } catch (_) { /* 图加载失败不影响页面 */ }
}

function showThumbPreview(thumb) {
  const wrap = $('score-thumb-wrap');
  const img = $('score-thumb');
  if (!wrap || !img) return;
  if (!thumb) { wrap.classList.add('hidden'); img.src = ''; return; }
  loadThumbImg(img, '/api/upload-thumb?path=' + encodeURIComponent(thumb));
  wrap.classList.remove('hidden');
}

function renderScoreTable(scores) {
  const tb = $('score-table').querySelector('tbody');
  tb.innerHTML = scores.map((s, i) => {
    const fullMissing = !s.full_score || s.full_score <= 0;
    return `
    <tr>
      <td><input value="${esc(s.subject)}" data-i="${i}" data-k="subject"></td>
      <td><input type="number" value="${s.score}" data-i="${i}" data-k="score"></td>
      <td><input type="number" value="${fullMissing ? '' : s.full_score}" data-i="${i}" data-k="full_score"
        class="${fullMissing ? 'need-fill' : ''}" placeholder="${fullMissing ? '满分没识别到，请补填' : ''}"></td>
      <td><input type="number" value="${s.rank ?? ''}" data-i="${i}" data-k="rank"></td>
      <td><input type="number" value="${s.rank_total ?? ''}" data-i="${i}" data-k="rank_total"></td>
    </tr>`;
  }).join('');
}
function readScoreTable() {
  const n = $('score-table').querySelectorAll('tbody tr').length;
  return Array.from({ length: n }, (_, i) => ({
    subject: $('score-table').querySelector(`input[data-i="${i}"][data-k="subject"]`).value,
    score: parseFloat($('score-table').querySelector(`input[data-i="${i}"][data-k="score"]`).value),
    full_score: parseFloat($('score-table').querySelector(`input[data-i="${i}"][data-k="full_score"]`).value),
    rank: valOrNull(i, 'rank'),
    rank_total: valOrNull(i, 'rank_total'),
  }));
}
function valOrNull(i, k) {
  const v = $('score-table').querySelector(`input[data-i="${i}"][data-k="${k}"]`).value;
  return v === '' ? null : parseFloat(v);
}

function markDateMissing(missing) {
  const el = $('exam-date');
  if (!el) return;
  el.classList.toggle('need-fill', !!missing);
  el.title = missing ? '照片里没有识别到日期，请手动补填' : '';
  const tip = $('exam-date-tip');
  if (tip) tip.classList.toggle('hidden', !missing);
}
$('exam-date').addEventListener('input', () => {
  if ($('exam-date').value) markDateMissing(false);
});

// 考试名缺失时的高亮：与「日期」「满分」同一套 need-fill 样式。
// 名称是业务主键，模型抄不到时宁可空着让家长手抄卷头，也不能让模型编一个——
// 编出来的名字看起来完全合法，靠肉眼逐字段核对根本看不出来。
function markNameMissing(missing) {
  const el = $('exam-name');
  if (!el) return;
  el.classList.toggle('need-fill', !!missing);
  el.title = missing ? '卷面上没有识别到考试名称，请照抄卷头标题' : '';
  const tip = $('exam-name-tip');
  if (tip) tip.classList.toggle('hidden', !missing);
}
$('exam-name').addEventListener('input', () => {
  if ($('exam-name').value.trim()) markNameMissing(false);
});

function makeRequestId() {
  try {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  } catch (_) { /* 老浏览器降级 */ }
  return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
}

$('score-save').addEventListener('click', async () => {
  const btn = $('score-save');
  if (btn.disabled) return;   // 请求还没回来时的第二次点击直接忽略，避免同一份数据写两遍
  const name = $('exam-name').value.trim();
  if (!name) {
    markNameMissing(true);
    $('exam-name').focus();
    return alert('请填考试名');
  }
  const payload = {
    name,
    exam_date: $('exam-date').value || '',   // 留空交后端默认当天（F11）
    scores: readScoreTable(),
    image: _pendingThumb || '',
    request_id: makeRequestId(),   // 幂等键：网络重试/连点不会重复入库
  };
  btn.disabled = true;
  try {
    let d;
    try {
      d = await postJSON('/api/exams', payload);
    } catch (e) {
      // 同名同日期已存在：问「覆盖还是新建」，取消则让用户改名字/日期再存（F6）
      if (e.status === 409 && e.data && e.data.duplicate) {
        const go = confirm(e.message + '\n\n覆盖 = 用本次成绩覆盖这次考试；\n取消 = 不覆盖，请改考试名或日期后再存。');
        if (!go) return;
        d = await postJSON('/api/exams', Object.assign({}, payload, { overwrite: true }));
      } else {
        throw e;
      }
    }
    alert((d.overwritten ? '已覆盖 ' : '已入库 ') + d.saved + ' 科');
    $('score-extract-result').classList.add('hidden');
    _pendingThumb = '';
    showThumbPreview('');
    loadSubjects();
    loadExamList();
  } catch (e) {
    alert(e.message);
  } finally {
    btn.disabled = false;
  }
});
$('score-cancel').addEventListener('click', () => {
  $('score-extract-result').classList.add('hidden');
  _pendingThumb = '';
  showThumbPreview('');
});

async function loadSubjects() {
  const sel = $('curve-subject');
  const empty = $('curve-empty');
  try {
    const d = await api('/api/curve?subject=');
    const subjects = d.subjects || [];
    sel.innerHTML = subjects.map(s => `<option>${esc(s)}</option>`).join('');
    if (subjects.length) {
      if (empty) empty.classList.add('hidden');
      drawCurve();
    } else {
      // 没有成绩时给明确空态，而不是留一块空白让人以为页面坏了
      sel.innerHTML = '<option value="">（暂无科目）</option>';
      if (_chart) { _chart.destroy(); _chart = null; }
      $('curve-alerts').innerHTML = '';
      $('curve-title').textContent = '成绩曲线';
      if (empty) {
        empty.classList.remove('hidden');
        empty.innerHTML = '还没有成绩数据。先到「录入成绩」上传一张成绩表照片，入库后这里会显示曲线。';
      }
    }
  } catch (_) { /* 401 已处理 */ }
}
$('curve-subject').addEventListener('change', drawCurve);

// ============ 我的考试：列表 / 改分 / 删除（F6） ============

// 老数据没写日期时库里存的是 0000-00-00，直接显示很吓人，这里换成「日期未填」
function fmtExamDate(d) {
  return (!d || String(d).startsWith('0000')) ? '日期未填' : d;
}

async function loadExamList() {
  const box = $('exam-list');
  if (!box) return;
  try {
    const d = await api('/api/exams');
    if (!d.exams.length) {
      box.innerHTML = '<div class="empty-state">还没有录入任何考试。</div>';
      return;
    }
    box.innerHTML = d.exams.map(e => {
      const rows = (e.scores || []).map(s => `<tr>
        <td>${esc(s.subject)}</td>
        <td>${esc(s.score)}</td>
        <td>${esc(s.full_score)}</td>
        <td>${s.rank == null ? '—' : esc(s.rank)}</td>
        <td>${s.rank_total == null ? '—' : esc(s.rank_total)}</td>
        <td><button class="ghost" onclick="editScore(this)"
          data-exam="${esc(e.id)}" data-subject="${esc(s.subject)}"
          data-score="${esc(s.score)}" data-full="${esc(s.full_score)}">改分</button></td>
      </tr>`).join('');
      const thumb = e.image
        ? `<img class="exam-thumb" data-img="${esc(e.id)}" alt="成绩单" src="">`
        : '';
      return `<div class="exam-block">
        <div class="exam-head">
          ${thumb}
          <b>${esc(e.name)}</b>
          <span class="hint">${esc(fmtExamDate(e.exam_date))} · ${(e.scores || []).length} 科</span>
          <button class="ghost" onclick="delExam(this)" data-exam="${esc(e.id)}"
            data-name="${esc(e.name)}">删除这场考试</button>
        </div>
        <table>
          <thead><tr><th>科目</th><th>分数</th><th>满分</th><th>名次</th><th>排名人数</th><th></th></tr></thead>
          <tbody>${rows || '<tr><td colspan="6">该考试下暂无成绩</td></tr>'}</tbody>
        </table>
      </div>`;
    }).join('');
    // 缩略图异步加载（带 token），点开看大图
    box.querySelectorAll('img.exam-thumb').forEach(img => {
      const id = img.dataset.img;
      loadThumbImg(img, '/api/exams/' + encodeURIComponent(id) + '/image');
      img.addEventListener('click', () => {
        if (img.src && img.src.startsWith('blob:')) window.open(img.src, '_blank');
      });
    });
  } catch (_) { /* 401 已处理 */ }
}

window.editScore = async function (btn) {
  const examId = btn.dataset.exam, subject = btn.dataset.subject;
  const curScore = btn.dataset.score, curFull = btn.dataset.full;
  const score = prompt(`「${subject}」新的分数（当前 ${curScore}）`, curScore);
  if (score === null) return;
  const full = prompt(`「${subject}」满分（当前 ${curFull}）`, curFull);
  if (full === null) return;
  try {
    await postJSON(`/api/exams/${encodeURIComponent(examId)}/scores`,
      { subject, score: score.trim(), full_score: full.trim() });
    loadExamList(); loadSubjects();
  } catch (e) { alert(e.message); }
};

window.delExam = async function (btn) {
  const examId = btn.dataset.exam, name = btn.dataset.name;
  if (!confirm(`删除考试「${name}」？\n\n该考试的全部成绩和错题都会一起删除，无法恢复。`)) return;
  try {
    await api(`/api/exams/${encodeURIComponent(examId)}`, { method: 'DELETE' });
    loadExamList(); loadSubjects(); loadMistakeList(); loadWeak();
  } catch (e) { alert(e.message); }
};

let _chart = null;

// 只有 1 次成绩时的补画：折线的线段需要两个点才画得出来，单点数据集只剩一个孤零零的
// 圆点，红线的「得分率红线」也一起消失，页面看着像没数据。这里对所有单点数据集补一段
// 过该点的短横线（红线补满整个绘图区），并在点上方标出数值，让一次成绩也是一条"线"。
const singlePointSeries = {
  id: 'singlePointSeries',
  afterDatasetsDraw(chart) {
    if ((chart.data.labels || []).length !== 1) return;
    const { ctx, chartArea, data } = chart;
    data.datasets.forEach((ds, i) => {
      const meta = chart.getDatasetMeta(i);
      if (!meta.data || meta.data.length !== 1) return;
      const pt = meta.data[0];
      if (!pt || pt.skip) return;
      const color = ds.borderColor || '#6366f1';
      // 红线（pointRadius:0）画成满宽水平参考线；成绩系列画一段过点的短横线
      const fullWidth = ds.pointRadius === 0;
      const half = fullWidth ? (chartArea.right - chartArea.left) / 2 + 2
        : Math.min(90, (chartArea.right - chartArea.left) * 0.16);

      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = fullWidth ? 2 : (typeof ds.borderWidth === 'number' ? ds.borderWidth : 2.5);
      ctx.setLineDash(ds.borderDash || []);
      ctx.beginPath();
      ctx.moveTo(fullWidth ? chartArea.left : pt.x - half, pt.y);
      ctx.lineTo(fullWidth ? chartArea.right : pt.x + half, pt.y);
      ctx.stroke();
      ctx.restore();

      if (fullWidth) return;   // 参考线不标数值，避免和两条数据线挤在一起
      const raw = data.datasets[i].data[0];
      const text = ds.label === '绝对分' ? `${round1(raw)}` : `${round1(raw)}%`;
      ctx.save();
      ctx.fillStyle = color;
      ctx.font = '600 12px -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'bottom';
      ctx.fillText(text, pt.x, pt.y - 9);
      ctx.restore();
    });
  },
};

function round1(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.round(n * 10) / 10 : v;
}

async function drawCurve() {
  const subject = $('curve-subject').value;
  if (!subject) return;
  const d = await api('/api/curve?subject=' + encodeURIComponent(subject));
  const pts = d.points;
  const labels = pts.map(p => p.exam_name || p.exam_date);
  const scoreData = pts.map(p => p.score);
  const rateData = pts.map(p => p.score_rate);
  // 只有一场考试：折线画不出趋势，交给 singlePointSeries 补线 + 标数值，横轴给满分口径
  const single = pts.length === 1;
  const fullScore = single ? (Number(pts[0].full_score) || 100) : 100;
  const alertStr = pts.filter(p => p.alert.length).map(p =>
    `<b>${esc(p.exam_name)}</b>：${p.alert.join('、')}（得分率 ${p.score_rate}%，名次 ${p.rank ?? '—'}）`
  ).join('<br>');
  $('curve-alerts').innerHTML = alertStr ? ('⚠️ 警戒：<br>' + alertStr) : '';
  if (d.nickname) {
    $('curve-title').innerHTML = `${esc(d.nickname)} 的成绩曲线 <span class="hint">（双轴：绝对分 + 得分率＝得分÷满分，两条红色警戒线）</span>`;
  }
  // 单次成绩单独说明一句，免得用户以为曲线坏了
  const note = $('curve-note');
  if (note) {
    note.classList.toggle('hidden', !single);
    note.textContent = single
      ? `「${subject}」目前只有 1 次成绩（${round1(pts[0].score)} / ${round1(pts[0].full_score)}），`
        + '录入第 2 次考试后这里就会连成趋势线。'
      : '';
  }

  if (_chart) _chart.destroy();
  _chart = new Chart($('curve-chart'), {
    type: 'line',   // Chart.js v4 必须显式指定类型，缺了 new Chart 直接抛异常
    plugins: [singlePointSeries],
    data: {
      labels,
      datasets: [
        { label: '绝对分', data: scoreData, yAxisID: 'y', borderColor: '#6366f1',
          backgroundColor: '#6366f1', tension: .3, pointRadius: single ? 6 : 3,
          pointHoverRadius: 7, borderWidth: 2.5 },
        { label: '得分率(%)', data: rateData, yAxisID: 'y1', borderColor: '#10b981',
          backgroundColor: '#10b981', tension: .3, borderDash: [5, 5],
          pointRadius: single ? 6 : 3, pointHoverRadius: 7, borderWidth: 2.5 },
        { label: '得分率红线', data: labels.map(() => d.red_line_score_rate), yAxisID: 'y1',
          borderColor: '#ef4444', borderDash: [8, 4], borderWidth: 2, pointRadius: 0 },
      ],
    },
    options: {
      scales: {
        // 单点时纵轴按满分给口径（0~满分），否则 Chart.js 会缩到 86~93 这种窄区间，
        // 看着像一条莫名其妙的斜线；多次成绩仍用自动缩放
        y: single
          ? { position: 'left', min: 0, max: Math.ceil(fullScore * 1.05),
              title: { display: true, text: '绝对分' } }
          : { position: 'left', title: { display: true, text: '绝对分' } },
        y1: { position: 'right', min: 0, max: 100, grid: { drawOnChartArea: false },
              title: { display: true, text: '得分率 %' } },
      },
      plugins: {
        title: { display: true, text: `${d.nickname || ''} · ${subject}`, color: '#23264a', font: { size: 15, weight: '600' } },
      },
    },
  });
}

// ============ 报告导出（PDF）============
// 单科报告：标题 + 曲线图 + 每次成绩明细 + 薄弱点汇总 + 警戒线命中。
// 填进隐藏的 #report-pdf 容器，再 window.print() 让家长「另存为 PDF」。
// 曲线图直接抓 Chart.js 已渲染的 canvas 转 dataURL，不重画、不引额外依赖。
async function exportReport() {
  const subject = $('curve-subject').value;
  if (!subject) return alert('请先选择一个科目');
  // 重新拉一次数据，确保明细/薄弱点与当前曲线一致
  const d = await api('/api/curve?subject=' + encodeURIComponent(subject));
  const pts = d.points;
  const weak = await api('/api/weakpoints?subject=' + encodeURIComponent(subject));

  const nickname = (d.nickname || ME?.nickname || '');
  const today = new Date();
  const ts = today.getFullYear() + '-' + String(today.getMonth() + 1).padStart(2, '0') + '-' +
    String(today.getDate()).padStart(2, '0');

  // 曲线图：抓当前 canvas。若当前页还没画（如刚切换科目）就跳过图片区。
  let chartImg = '';
  if (_chart && _chart.canvas) {
    try { chartImg = _chart.toBase64Image(); } catch (_) { chartImg = ''; }
  }

  // 成绩明细表
  const scoreRows = pts.length ? pts.map((p, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${esc(p.exam_name || '')}</td>
        <td>${esc(fmtExamDate(p.exam_date))}</td>
        <td>${round1(p.score)}</td>
        <td>${round1(p.full_score)}</td>
        <td>${round1(p.score_rate)}%</td>
        <td>${p.rank != null ? p.rank : '—'}${p.rank_total != null ? ' / ' + p.rank_total : ''}</td>
      </tr>`).join('')
    : '<tr><td colspan="7" class="rp-empty">暂无该科目的成绩</td></tr>';

  // 警戒线命中
  const alerts = pts.filter(p => p.alert && p.alert.length);
  const alertHtml = alerts.length
    ? alerts.map(p => `<div class="rp-alert"><b>${esc(p.exam_name)}</b>：${p.alert.map(esc).join('、')}（得分率 ${round1(p.score_rate)}%，名次 ${p.rank != null ? p.rank : '—'}）</div>`).join('')
    : '';

  // 薄弱点汇总（该科目）
  const wp = weak.weakpoints || [];
  const maxCnt = wp.length ? Math.max(...wp.map(x => x.cnt)) : 0;
  const weakHtml = wp.length
    ? `<div class="rp-weak">` + wp.map(x => `
        <div class="wp-row">
          <span class="wp-name">${esc(x.knowledge_point || '未分类')}</span>
          <span class="wp-track"><span class="wp-fill" style="width:${(x.cnt / maxCnt * 100).toFixed(0)}%"></span></span>
          <span class="wp-cnt">${x.cnt} 题</span>
        </div>`).join('') + `</div>`
    : '<div class="rp-empty">暂无已确认的错题</div>';

  const box = $('report-pdf');
  box.innerHTML = `
    <div class="rp-head">
      <h1>${nickname ? esc(nickname) + ' · ' : ''}${esc(subject)} 成绩报告</h1>
      <div class="rp-sub">
        共 ${pts.length} 次考试 · 生成于 ${ts}<br>
        得分率 = 得分 ÷ 满分；两条红线分别为得分率警戒线（${d.red_line_score_rate}%）与名次警戒线（前 ${d.red_line_rank} 名）
      </div>
    </div>
    ${chartImg ? `<img class="rp-chart" src="${chartImg}" alt="成绩曲线">` : ''}
    <h2>历次成绩明细</h2>
    <table>
      <thead><tr><th>#</th><th>考试</th><th>日期</th><th>得分</th><th>满分</th><th>得分率</th><th>名次</th></tr></thead>
      <tbody>${scoreRows}</tbody>
    </table>
    ${alertHtml ? `<h2>警戒提醒</h2>` + alertHtml : ''}
    <h2>薄弱点汇总（${esc(subject)}）</h2>
    ${weakHtml}
    <div class="rp-foot">本报告由「WorkBuddy · 成绩分析」自动生成，仅供家校沟通参考。</div>
  `;
  // 预解码图表图（dataURL）+ 等一次渲染布局后再打印，避免预览空白/先 0KB
  await _preloadImage(chartImg);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  window.print();
}

$('curve-export').addEventListener('click', async () => {
  const btn = $('curve-export');
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = '生成中…';
  try {
    await exportReport();
  } catch (e) {
    alert('导出失败：' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
});

// ============ 错题整理（试卷 + 答题卡分离） ============

// 当前试卷识别结果暂存（前端状态机：试卷 -> 答题卡 -> 匹配确认）
let _paperState = {
  questions: [],        // 试卷题目列表 [{question_no,question_text,student_answer,knowledge_point,bbox}]
  hasHandwriting: null, // 试卷上是否有手写作答（null=不确定）
  paperThumb: '',       // 试卷缩略图相对路径（同卷校验用）
};

// 单图上传（试卷/答题卡），带进度计时。fields 是额外的 FormData 字段（questions/paper_thumb）。
async function uploadSingle(drop, path, file, fields, timeoutMs) {
  const fd = new FormData();
  fd.append('file', file, file.name);
  Object.keys(fields || {}).forEach(k => fd.append(k, fields[k]));
  const t0 = Date.now();
  const timer = setInterval(() => {
    const sec = Math.round((Date.now() - t0) / 1000);
    let hint = '';
    if (sec >= 60) hint = '（图片复杂时需要 1~2 分钟，正在识别，请勿关闭页面）';
    else if (sec >= 25) hint = '（服务繁忙时会更慢，请耐心等待）';
    showDropStatus(drop, `正在识别，已等待 ${sec} 秒…${hint}`, 'loading');
  }, 1000);
  try {
    return await api(path, { method: 'POST', body: fd, timeout: timeoutMs });
  } finally {
    clearInterval(timer);
  }
}

// 匹配置信度/同卷校验提示横幅（试卷兜底与答题卡匹配共用）
function showMatchWarning(d) {
  const el = $('match-warning');
  const parts = [];
  if (d.low_confidence_count > 0) {
    parts.push(`有 ${d.low_confidence_count} 道题答案匹配置信度低于 70%，请逐条核对「你的答案」是否对应正确；这些题未核对前不允许直接入库`);
  }
  if (d.same_paper && d.same_paper.same === false) {
    parts.push(`同卷校验结果存疑（${d.same_paper.reason || '无法确定是否同一份卷'}），请人工核对试卷与答题卡是否一致`);
  }
  if (parts.length) {
    el.innerHTML = parts.map(p => esc(p)).join('<br>');
    el.classList.remove('hidden');
  } else {
    el.classList.add('hidden');
  }
}

// 展示错题确认页（试卷兜底结果与答题卡匹配结果共用）
async function showMistakeResult(items, meta) {
  await loadExamOptions();
  _mistakeRows = items || [];
  if (!_mistakeRows.length) {
    $('sheet-result-msg').textContent = '没识别出错题（可能全对，或作答识别不清）';
    $('sheet-result-msg').classList.remove('hidden');
    return;
  }
  showMatchWarning(meta || {});
  $('sheet-result-msg').classList.add('hidden');
  $('mistake-extract-result').classList.remove('hidden');
  renderMistakeTable(_mistakeRows);
  requestAnimationFrame(refitAutosize);
  $('mistake-extract-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// 试卷上传：解析题目 + 手写检测
function bindPaperDrop() {
  const drop = $('paper-drop');
  const fileInput = $('paper-file');
  let file = null;

  function render() {
    const previews = $('paper-previews');
    previews.innerHTML = file
      ? `<div class="preview-item"><img src="${_objectUrls[file._objKey] || ''}" alt="">
          <button type="button" class="rm" title="删除这张">×</button></div>`
      : '';
    if (file) previews.querySelector('.rm').addEventListener('click', () => { file = null; render(); resetPaper(); });
  }

  function addFile(f) {
    if (!f) return;
    const k = f.name + '_' + Date.now() + '_' + Math.random();
    _objectUrls[k] = URL.createObjectURL(f);
    f._objKey = k;
    file = f;
    render();
    if (META && !META.vision_ready) {
      showDropStatus(drop, META.vision_message || '照片识别暂未启用，请联系管理员', 'err');
      return;
    }
    doUploadPaper();
  }

  async function doUploadPaper() {
    if (!file) return;
    resetPaper();
    $('paper-result-msg').classList.add('hidden');
    showDropStatus(drop, '正在识别试卷…', 'loading');
    try {
      const d = await uploadSingle(drop, '/api/extract/paper', file, {}, 210000);
      clearDropStatus(drop);
      if (!d.ok) {
        $('paper-result-msg').textContent = '识别失败：' + (d.error || '未知错误');
        $('paper-result-msg').classList.remove('hidden');
        showDropStatus(drop, '识别失败：' + (d.error || '未知错误'), 'err', doUploadPaper);
        return;
      }
      _paperState.questions = d.questions || [];
      _paperState.hasHandwriting = d.has_handwriting;
      _paperState.paperThumb = d.paper_thumb || '';
      showPaperResult(d);
    } catch (e) {
      clearDropStatus(drop);
      $('paper-result-msg').textContent = '识别失败：' + e.message;
      $('paper-result-msg').classList.remove('hidden');
      showDropStatus(drop, '识别失败：' + e.message, 'err', doUploadPaper);
    }
  }

  function showPaperResult(d) {
    $('paper-result').classList.remove('hidden');
    const n = _paperState.questions.length;
    let msg = `已识别试卷题目 ${n} 道`;
    const fallback = (d && d.fallback_mistakes) || [];
    if (_paperState.hasHandwriting === true) {
      msg += '（检测到试卷上有手写作答）';
      if (fallback.length) {
        $('paper-summary').innerHTML = msg + `，已用试卷手写作答临时识别出 <b>${fallback.length}</b> 道错题。<span style="color:#c2410c;">当前使用试卷上的手写答案，建议上传答题卡以获得更准确的识别结果。</span>`;
        // 直接用兜底结果展示确认页
        showMistakeResult(fallback, { low_confidence_count: 0, same_paper: null });
        return;
      }
      $('paper-summary').innerHTML = msg + '。<span style="color:var(--muted)">建议继续上传答题卡获得更准确的识别结果。</span>';
    } else if (_paperState.hasHandwriting === false) {
      msg += '（未检测到试卷手写作答）';
      $('paper-summary').innerHTML = msg + '。<span style="color:#c2410c;">请在上方上传答题卡。</span>';
      $('sheet-drop').scrollIntoView({ behavior: 'smooth', block: 'center' });
    } else {
      $('paper-summary').innerHTML = msg + '。<span style="color:var(--muted)">请在上方上传答题卡。</span>';
    }
  }

  drop.addEventListener('click', () => fileInput.click());
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('dragover'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('dragover'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault(); drop.classList.remove('dragover');
    if (e.dataTransfer.files.length) addFile(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener('change', () => {
    if (fileInput.files.length) { addFile(fileInput.files[0]); fileInput.value = ''; }
  });
  drop._getFile = () => file;
}

function resetPaper() {
  $('paper-result').classList.add('hidden');
  $('mistake-extract-result').classList.add('hidden');
  _paperState = { questions: [], hasHandwriting: null, paperThumb: '' };
  // 清空答题卡状态
  const sd = $('sheet-drop');
  if (sd && sd._clearFiles) sd._clearFiles();
}

// 答题卡上传：检测有效作答 -> 同卷校验 -> 题目答案匹配 -> 判对错
function bindSheetDrop() {
  const drop = $('sheet-drop');
  const fileInput = $('sheet-file');
  let file = null;

  function render() {
    const previews = $('sheet-previews');
    previews.innerHTML = file
      ? `<div class="preview-item"><img src="${_objectUrls[file._objKey] || ''}" alt="">
          <button type="button" class="rm" title="删除这张">×</button></div>`
      : '';
    if (file) previews.querySelector('.rm').addEventListener('click', () => { file = null; render(); });
  }

  function addFile(f) {
    if (!f) return;
    const k = f.name + '_' + Date.now() + '_' + Math.random();
    _objectUrls[k] = URL.createObjectURL(f);
    f._objKey = k;
    file = f;
    render();
    if (META && !META.vision_ready) {
      showDropStatus(drop, META.vision_message || '照片识别暂未启用，请联系管理员', 'err');
      return;
    }
    doUploadSheet();
  }

  async function doUploadSheet() {
    if (!file) return;
    if (!_paperState.questions.length) {
      showDropStatus(drop, '请先在上方上传试卷，识别出题目后再上传答题卡', 'err');
      file = null;
      render();
      return;
    }
    $('sheet-result-msg').classList.add('hidden');
    $('mistake-extract-result').classList.add('hidden');
    showDropStatus(drop, '正在识别答题卡…', 'loading');
    try {
      const d = await uploadSingle(drop, '/api/extract/answer-sheet', file, {
        questions: JSON.stringify(_paperState.questions),
        paper_thumb: _paperState.paperThumb || '',
      }, 240000);
      clearDropStatus(drop);
      if (!d.ok) {
        $('sheet-result-msg').textContent = d.error || '识别失败';
        $('sheet-result-msg').classList.remove('hidden');
        showDropStatus(drop, d.error || '识别失败', 'err', doUploadSheet);
        return;
      }
      await showMistakeResult(d.mistakes || [], d);
    } catch (e) {
      clearDropStatus(drop);
      $('sheet-result-msg').textContent = '识别失败：' + e.message;
      $('sheet-result-msg').classList.remove('hidden');
      showDropStatus(drop, '识别失败：' + e.message, 'err', doUploadSheet);
    }
  }

  drop.addEventListener('click', () => fileInput.click());
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('dragover'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('dragover'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault(); drop.classList.remove('dragover');
    if (e.dataTransfer.files.length) addFile(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener('change', () => {
    if (fileInput.files.length) { addFile(fileInput.files[0]); fileInput.value = ''; }
  });
  drop._clearFiles = () => { file = null; render(); };
}

bindPaperDrop();
bindSheetDrop();

let _mistakeRows = [];
// 错因大类只认这 4 个枚举；模型给出枚举外的值，后端会收敛成「未分类」，
// 这里必须给它一个可见、可选的项，否则 <select> 会默认落到「计算错误」上，
// 把「模型没给出可信分类」静默改成「计算错误」入库——那才是最坏的一种失真。
const ERROR_TYPE_OPTIONS = ['计算错误', '概念不清', '审题失误', '空白'];

// 「未分类」不是一种错因，而是「模型没给出可信分类、需要人看一眼」的标记。
// 展示层统一加后缀，避免家长把它当成一个正经结论。
// 错因置信度（后端落库字段 confidence，注意和答题卡匹配置信度是两回事）低于
// 60 时同样标「待人工确认」——只做展示标记，不改 error_type 的值，避免污染统计。
const ERROR_CONFIDENCE_THRESHOLD = 60;
function errorTypeLabel(t, confidence) {
  if (!t) return '';
  const base = t === '未分类' ? '未分类' : t;
  const low = (typeof confidence === 'number') && confidence < ERROR_CONFIDENCE_THRESHOLD;
  if (base === '未分类' || low) return base + '（待人工确认）';
  return base;
}

function renderMistakeTable(items) {
  const tb = $('mistake-table').querySelector('tbody');
  tb.innerHTML = items.map((m, i) => `
    <tr>
      <td class="check-cell"><input type="checkbox" data-i="${i}" data-k="_checked" ${m._checked === false ? '' : 'checked'}></td>
      <td><input value="${esc(m.question_no)}" data-i="${i}" data-k="question_no" style="width:100%"></td>
      <td><textarea class="autosize" data-i="${i}" data-k="question_text">${esc(m.question_text)}</textarea></td>
      <td><textarea class="autosize" data-i="${i}" data-k="student_answer">${esc(m.student_answer)}</textarea></td>
      <td><select data-i="${i}" data-k="error_type" style="width:100%">
        ${ERROR_TYPE_OPTIONS.map(t =>
          `<option value="${t}" ${m.error_type===t?'selected':''}>${t}</option>`).join('')}
        <option value="未分类" ${!ERROR_TYPE_OPTIONS.includes(m.error_type)?'selected':''}>未分类（待人工确认）</option>
      </select></td>
      <td><textarea class="autosize" data-i="${i}" data-k="knowledge_point">${esc(m.knowledge_point)}</textarea></td>
      <td><textarea class="autosize" data-i="${i}" data-k="correct_answer">${esc(m.correct_answer)}</textarea></td>
      <td><textarea class="autosize" data-i="${i}" data-k="solution">${esc(m.solution)}</textarea></td>
      <td><button class="ghost" onclick="removeRow(${i})">删</button></td>
    </tr>`).join('');
  bindAutosize();
}
window.removeRow = function(i) {
  // 先把当前勾选状态存回数据，避免重渲染丢失勾选
  document.querySelectorAll('#mistake-table tbody input[data-k="_checked"]').forEach(cb => {
    const idx = parseInt(cb.dataset.i, 10);
    if (_mistakeRows[idx]) _mistakeRows[idx]._checked = cb.checked;
  });
  _mistakeRows.splice(i, 1);
  renderMistakeTable(_mistakeRows);
};

// textarea 自适应高度：内容变化时自动撑高，不用手动拖
// 关键点：容器 display:none 时 scrollHeight 恒为 0，此时必须跳过，等显示后再量
function fitTextarea(ta, force) {
  if (!ta || !ta.offsetParent) return;      // 元素还藏着（或已移除）→ 量不出来，跳过
  if (force) {
    ta.style.height = 'auto';
    ta.style.height = Math.max(ta.scrollHeight + 2, 34) + 'px';
  } else if (ta.scrollHeight > ta.clientHeight + 1) {
    // 输入时只往上撑：绝不把用户手动拖高的框压回去
    ta.style.height = (ta.scrollHeight + 2) + 'px';
  }
}

function bindAutosize() {
  document.querySelectorAll('#mistake-table textarea.autosize').forEach(ta => {
    if (ta._autosized) return;
    ta._autosized = true;
    ta.addEventListener('input', () => fitTextarea(ta));
    // 记录按下位置：松手时据此判断用户是否横向拖动过（textarea 拖拽不触发任何事件）
    ta.addEventListener('pointerdown', () => { _dragTA = ta; });
    fitTextarea(ta, true);
  });
}

// 拖动右下角时，浏览器只改 textarea 的内联尺寸，不发事件；靠 pointerup 收尾。
// 横向拖 → 把增量换算成整列宽度（表格总宽随之增长、可横向滚动），再把 textarea 宽度交还给列；
// 纵向拖 → 只保留用户拖出来的高度（fitTextarea 的输入态永不压回）。
let _dragTA = null;
function onResizeEnd() {
  const ta = _dragTA;
  _dragTA = null;
  if (!ta || !ta.isConnected || !ta.style.width) return;
  const w = parseFloat(ta.style.width);
  ta.style.width = '';                       // 宽度一律交还给列，避免盖住相邻列
  if (!w) return;
  const td = ta.closest('td');
  const table = $('mistake-table');
  const row = table && table.querySelector('tbody tr');
  if (!td || !table || !row) return;
  const cs = getComputedStyle(td);
  const cellW = td.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const delta = w - cellW;
  if (Math.abs(delta) < 8) return;           // 只是上下拖，未改宽度

  const cols = Array.from(table.querySelector('colgroup').children);
  // 首次手动调整：先把百分比列冻结成当前实际像素，否则别的列会跟着重新分配、越拖越乱
  if (!table.dataset.manualW) {
    Array.from(row.children).forEach((cell, i) => {
      if (cols[i]) cols[i].style.width = Math.round(cell.getBoundingClientRect().width) + 'px';
    });
    table.dataset.manualW = '1';
    $('mistake-col-tools').classList.remove('hidden');
  }
  const col = cols[td.cellIndex];
  if (!col) return;
  const cur = parseFloat(getComputedStyle(col).width) || cellW;
  // 单列限制在 110~720px，拖过头不会把表格撑到不可收拾
  col.style.width = Math.round(Math.max(110, Math.min(cur + delta, 720))) + 'px';
  // 表格总宽 = 各列之和：超过容器就横向滚动（下方「删除」列 sticky，不会滑走）
  const total = cols.reduce((s, c) => s + (parseFloat(getComputedStyle(c).width) || 0), 0);
  const box = table.parentElement;
  table.style.width = Math.round(Math.max(total, box.clientWidth)) + 'px';
  fitTextarea(ta, true);                     // 列变宽后行数会变，重新按内容定高
}
window.addEventListener('pointerup', onResizeEnd);
window.addEventListener('pointercancel', onResizeEnd);

// 手动调过列宽后可以一键回到自适应列宽
function resetColWidths() {
  const table = $('mistake-table');
  if (!table) return;
  Array.from(table.querySelector('colgroup').children).forEach(c => { c.style.width = ''; });
  table.style.width = '';
  delete table.dataset.manualW;
  $('mistake-col-tools').classList.add('hidden');
  refitAutosize();
}

// 容器从隐藏变可见、或窗口宽度变化（列宽随之改变，换行行数也变）时重算一次
function refitAutosize() {
  document.querySelectorAll('#mistake-table textarea.autosize').forEach(ta => fitTextarea(ta, true));
}
window.addEventListener('resize', () => {
  if (!$('mistake-extract-result').classList.contains('hidden')) refitAutosize();
});

const _colReset = $('mistake-col-reset');
if (_colReset) _colReset.addEventListener('click', resetColWidths);

// 全选 / 全不选
const _checkAll = $('mistake-check-all');
if (_checkAll) _checkAll.addEventListener('change', () => {
  document.querySelectorAll('#mistake-table tbody input[data-k="_checked"]').forEach(cb => {
    cb.checked = _checkAll.checked;
  });
});

async function loadExamOptions() {
  const sel = $('mistake-exam');
  const d = await api('/api/exams');
  const opts = d.exams.map(e => `<option value="${e.id}">${esc(e.name)}</option>`).join('');
  // 末尾固定加「新建考试」选项：没有考试时也能入库错题（选中后显示名称输入框）
  sel.innerHTML = opts + `<option value="__new__">＋ 新建考试…</option>`;
  // 无考试时默认停在「新建」，直接让家长输名字
  if (!d.exams.length) sel.value = '__new__';
  toggleNewExam();
}

function toggleNewExam() {
  const isNew = $('mistake-exam').value === '__new__';
  $('mistake-exam-new').classList.toggle('hidden', !isNew);
  if (isNew) $('mistake-exam-new').focus();
}
$('mistake-exam').addEventListener('change', toggleNewExam);

$('mistake-save').addEventListener('click', async () => {
  const isNew = $('mistake-exam').value === '__new__';
  const exam_name = isNew ? $('mistake-exam-new').value.trim() : '';
  const exam_id = isNew ? null : parseInt($('mistake-exam').value);
  const subject = $('mistake-subject').value.trim();
  if (isNew && !exam_name) return alert('请输入新考试名称');
  if (!isNew && !exam_id) return alert('请选考试');
  if (!subject) return alert('请填科目');
  // 只提交勾选的行（保留原始行下标 i，与 data-i 对应）
  const items = [];
  const lowNo = [];   // 作答匹配置信度低于阈值的题号：入库前必须让用户确认核对过
  for (let i = 0; i < _mistakeRows.length; i++) {
    if (!getChecked(i)) continue;
    const conf = _mistakeRows[i] ? _mistakeRows[i].confidence : null;
    if (typeof conf === 'number' && conf < 70) {
      lowNo.push(String(getInput(i, 'question_no') || '?'));
    }
    items.push({
      question_no: getInput(i, 'question_no'),
      question_text: getInput(i, 'question_text'),
      student_answer: getInput(i, 'student_answer'),
      error_type: getInput(i, 'error_type'),
      knowledge_point: getInput(i, 'knowledge_point'),
      correct_answer: getInput(i, 'correct_answer'),
      solution: getInput(i, 'solution'),
      confidence: (typeof conf === 'number') ? conf : null,   // 后端据此拦低置信入库
      evidence: _mistakeRows[i].evidence || '',               // 模型判断依据（可空）
      error_confidence: (typeof _mistakeRows[i].error_confidence === 'number') ? _mistakeRows[i].error_confidence : null,  // 错因分类置信度（可空）
      question_image: _mistakeRows[i].question_image || '',  // 题目原图（后端按 bbox 裁好的）
    });
  }
  if (!items.length) return alert('请至少勾选一道错题入库');
  // 低置信度结果不许静默入库：题号对得上不代表答案接对了，必须先核对再确认
  let lowAck = false;
  if (lowNo.length) {
    lowAck = confirm(`有 ${lowNo.length} 道题的作答匹配置信度低于 70%（第 ${lowNo.slice(0, 8).join('、')} 题）。
  
  请先在表格里核对「你的答案」是否对应正确，确认无误再入库。
  
  确定已经逐条核对过、仍然入库吗？`);
    if (!lowAck) return;
  }
  try {
    const payload = { subject, items };
    if (lowAck) payload.low_confidence_ack = true;
    if (isNew) payload.exam_name = exam_name; else payload.exam_id = exam_id;
    const d = await postJSON('/api/mistakes/confirm', payload);
    alert('已入库 ' + d.saved + ' 道错题');
    $('mistake-extract-result').classList.add('hidden');
    $('mistake-exam-new').value = '';
    loadMistakeList();
    loadExamOptions();  // 刷新考试下拉，新建的考试出现在列表里
  } catch (e) { alert(e.message); }
});
$('mistake-cancel').addEventListener('click', () => $('mistake-extract-result').classList.add('hidden'));

function getInput(i, k) {
  const el = $('mistake-table').querySelector(`[data-i="${i}"][data-k="${k}"]`);
  return el ? el.value : '';
}
function getChecked(i) {
  const el = $('mistake-table').querySelector(`[data-i="${i}"][data-k="_checked"]`);
  return el ? el.checked : true;
}

let _mistakeList = [];   // 已入库错题缓存：详情弹窗直接用这份数据，不再额外请求接口

async function loadMistakeList() {
  try {
    const d = await api('/api/mistakes?status=confirmed');
    _mistakeList = d.mistakes || [];
    const tools = $('mistake-list-tools');
    if (tools) tools.style.display = _mistakeList.length ? '' : 'none';
    if (!_mistakeList.length) { $('mistake-list').innerHTML = '暂无已入库错题'; return; }
    $('mistake-list').innerHTML = `
      <table>
        <thead><tr><th style="width:36px"></th><th>科目</th><th>题号</th><th>题目</th><th>错因</th><th>知识点</th><th>操作</th></tr></thead>
        <tbody>${_mistakeList.map((m, i) => `
          <tr>
            <td class="check-cell"><input type="checkbox" data-k="list-check" data-i="${i}" checked></td>
            <td>${esc(m.subject)}</td><td>${esc(m.question_no)}</td>
            <td title="${esc(m.question_text)}">${esc((m.question_text || '').slice(0, 40))}${(m.question_text || '').length > 40 ? '…' : ''}</td>
            <td>${esc(errorTypeLabel(m.error_type, m.confidence))}</td><td>${esc(m.knowledge_point)}</td>
            <td>
              <button class="ghost" onclick="openMistakeDetail(${m.id})">详情</button>
              <button class="ghost" onclick="delMistake(${m.id})">删</button>
            </td>
          </tr>`).join('')}</tbody>
      </table>`;
  } catch (_) { /* 401 已处理 */ }
}
window.delMistake = async function(id) {
  if (!confirm('删除这条错题？')) return;
  try {
    await postJSON('/api/mistakes/delete', { ids: [id] });
    loadMistakeList();
  } catch (e) { alert(e.message); }
};

// ============ 错题本导出 PDF ============
// 勾选部分错题 -> 取原题图(带token)转 dataURL -> 填进隐藏 #report-pdf -> window.print() 另存为 PDF
function _getCheckedMistakes() {
  const cbs = document.querySelectorAll('#mistake-list input[data-k="list-check"]');
  const idxs = [];
  cbs.forEach(cb => { if (cb.checked) idxs.push(parseInt(cb.dataset.i, 10)); });
  return idxs.map(i => _mistakeList[i]).filter(Boolean);
}

// 取一张原题图转 dataURL（带 token 鉴权；失败/超时返回空串，不阻断导出）
// size: 让后端压缩到长边 ≤ size 再返回，导出 PDF 用（原题图可达 700KB+，压缩后体积大降）
async function _thumbToDataURL(path, size) {
  if (!path) return '';
  try {
    const token = localStorage.getItem(TOKEN_KEY);
    let url = '/api/upload-thumb?path=' + encodeURIComponent(path);
    if (size) url += '&size=' + size;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 10000);  // 单张最多等 10 秒，超时放弃该图
    const resp = await fetch(url,
      Object.assign({ signal: ctrl.signal },
        token ? { headers: { 'Authorization': 'Bearer ' + token } } : {}));
    clearTimeout(timer);
    if (!resp.ok) return '';
    const blob = await resp.blob();
    return await new Promise((resolve) => {
      const fr = new FileReader();
      fr.onload = () => resolve(fr.result);
      fr.onerror = () => resolve('');
      fr.readAsDataURL(blob);
    });
  } catch (_) { return ''; }
}

// 把 dataURL 强制解码成「已就绪」的位图，等浏览器真正完成解码再继续。
// 关键：图片一旦以 dataURL 塞进 display:none 的容器，浏览器不会主动解码它，
// window.print() 时才现场解 base64 + 排版，导致打印预览十几秒空白、落盘 PDF 先 0KB。
// 这里用 Image.decode() 提前把每张图解好，print 时直接复用已解码的像素，秒出。
async function _preloadImage(dataURL) {
  if (!dataURL) return;
  return new Promise((resolve) => {
    const img = new Image();
    const done = () => resolve();
    img.onload = () => { if (img.decode) { img.decode().then(done).catch(done); } else done(); };
    img.onerror = done;
    img.src = dataURL;
  });
}

async function exportMistakePDF() {
  const items = _getCheckedMistakes();
  if (!items.length) return alert('请先勾选要导出的错题');
  const btn = $('mistake-export');
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = '生成中…';
  try {
    const nickname = (ME?.nickname || '');
    const now = new Date();
    const ts = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' +
      String(now.getDate()).padStart(2, '0');

    // 并行取所有原题图（不再逐题串行），每张独立超时，快的先好、慢的放弃。
    // 导出压缩到长边 1000，原题图（可达 700KB+）体积大降、打印也更快。
    const imgs = await Promise.all(items.map(m => _thumbToDataURL(m.question_image, 1000)));

    // 组装每道题的卡片
    const cards = items.map((m, i) => {
      const img = imgs[i];
      const block = (label, val) => val
        ? `<div class="mq-row"><span class="mq-label">${label}</span><span class="mq-val">${esc(val)}</span></div>`
        : '';
      return `
        <div class="mq-card">
          <div class="mq-head"><b>第 ${esc(m.question_no || '—')} 题</b><span class="mq-tag">${esc(m.subject || '')}</span></div>
          ${img ? `<div class="mq-img"><img src="${img}" alt="原题"></div>` : ''}
          ${block('错因', errorTypeLabel(m.error_type, m.confidence))}
          ${block('知识点', m.knowledge_point)}
          ${block('题目', m.question_text)}
          ${block('你的答案', m.student_answer)}
          ${block('正确答案', m.correct_answer)}
          ${block('解题过程', m.solution || m.ai_solution)}
        </div>`;
    });

    const box = $('report-pdf');
    box.innerHTML = `
      <div class="rp-head">
        <h1>${nickname ? esc(nickname) + ' · ' : ''}错题本</h1>
        <div class="rp-sub">共 ${items.length} 道错题 · 生成于 ${ts}</div>
      </div>
      <div class="mq-wrap">${cards.join('')}</div>
      <div class="rp-foot">本错题本由「WorkBuddy · 成绩分析」自动生成，仅供学习辅导参考。</div>
    `;

    // 先把所有原题图提前解码完成，再让浏览器完成一次渲染布局，最后才触发打印。
    // 否则 window.print() 会在图片还没解码时就弹预览，出现「先 0KB、十几秒后才出内容」。
    await Promise.all(imgs.map(_preloadImage));
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    window.print();
  } catch (e) {
    alert('导出失败：' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

$('mistake-export').addEventListener('click', exportMistakePDF);
$('mistake-list-check-all').addEventListener('change', (e) => {
  document.querySelectorAll('#mistake-list input[data-k="list-check"]').forEach(cb => {
    cb.checked = e.target.checked;
  });
});

// 错题详情：把入库时的题目、你的答案、正确答案、解题过程整块摊开，给学生复习用
function detailBlock(label, value, cls) {
  const body = value
    ? `<div class="detail-pre ${cls}">${esc(value)}</div>`
    : `<div class="detail-pre ${cls} empty">（没有记录）</div>`;
  return `<h3>${label}</h3>${body}`;
}

// 题目原图：有裁剪图就展示（带 token 鉴权取图），没有则只显示文字题目
function questionImageBlock(m) {
  if (!(m.question_image || '')) return '';
  return `<div class="detail-qimg"><img data-src="/api/upload-thumb?path=${encodeURIComponent(m.question_image)}" alt="题目原图"></div>`;
}

// 解题过程区块：有原始解题过程直接展示；否则给「AI 补写」入口（标注 AI 生成，请核对）
function solutionBlock(m) {
  if (m.solution) {
    return detailBlock('解题过程', m.solution, 'plain');
  }
  if (m.ai_solution) {
    // 已生成过：展示 AI 结果，附「重新生成」入口
    return `<h3>解题过程 <span class="ai-badge">AI 生成，请核对</span></h3>
      <div class="detail-pre ai">${esc(m.ai_solution)}</div>
      <div class="ai-actions"><button class="ghost" type="button"
        onclick="genSolution(${m.id})">重新生成</button></div>`;
  }
  // 既无人工解题过程、也没 AI 结果：给「生成」按钮（仅当有题目原文才可生成）
  if (!(m.question_text || '').trim()) {
    return detailBlock('解题过程', '', 'plain');
  }
  return `<h3>解题过程</h3>
    <div class="detail-pre empty">这道题还没有解题过程。</div>
    <div class="ai-actions"><button class="primary" type="button"
      onclick="genSolution(${m.id})">AI 生成解题过程</button>
      <span class="hint">由 AI 根据题目生成，仅供参考，请核对后使用</span></div>`;
}

let _detailMistakeId = null;

window.openMistakeDetail = function (id) {
  const m = _mistakeList.find(x => x.id === id);
  if (!m) return;
  _detailMistakeId = m.id;
  const head = [m.subject, m.question_no ? '第 ' + m.question_no + ' 题' : ''].filter(Boolean).join(' · ');
  $('detail-title').textContent = head || '错题详情';
  const tags = [];
  if (m.error_type) tags.push(`<span class="detail-tag warn">错因：${esc(errorTypeLabel(m.error_type, m.confidence))}</span>`);
  if (m.knowledge_point) tags.push(`<span class="detail-tag info">知识点：${esc(m.knowledge_point)}</span>`);
  $('detail-tags').innerHTML = tags.join('');

  $('detail-body').innerHTML = `
    <div class="detail-sec">${questionImageBlock(m)}${detailBlock('题目', m.question_text, 'plain')}</div>
    <div class="detail-sec">
      <div class="detail-qa">
        <div>${detailBlock('你的答案', m.student_answer, 'wrong')}</div>
        <div>${detailBlock('正确答案', m.correct_answer, 'right')}</div>
      </div>
    </div>
    ${m.evidence ? `<div class="detail-sec">${detailBlock('判断依据', m.evidence, 'plain')}</div>` : ''}
    <div class="detail-sec">${solutionBlock(m)}</div>`;

  // 题目原图带 token 拉取（img 标签带不了 Authorization header），点开看大图
  const qimg = $('detail-body').querySelector('.detail-qimg img');
  if (qimg) {
    loadThumbImg(qimg, qimg.dataset.src);
    qimg.addEventListener('click', () => { if (qimg.src) _openImgViewer(qimg.src); });
  }

  $('mistake-detail').classList.remove('hidden');
  $('detail-body').scrollTop = 0;
};

// AI 生成解题过程（V2）：调 /api/mistakes/solve，结果落库并刷新弹窗
window.genSolution = async function (id) {
  const btn = document.querySelector(`.ai-actions button[onclick="genSolution(${id})"]`);
  if (btn) {
    btn.disabled = true;
    btn.textContent = '生成中…';
  }
  try {
    const d = await postJSON('/api/mistakes/solve', { id });
    // 回写缓存并刷新弹窗（结果已持久化到 ai_solution，下次打开详情也能看到）
    const m = _mistakeList.find(x => x.id === id);
    if (m) { m.ai_solution = d.ai_solution; m.ai_solution_status = 'generated'; }
    openMistakeDetail(id);
  } catch (e) {
    alert(e.message);
    if (btn) { btn.disabled = false; btn.textContent = 'AI 生成解题过程'; }
  }
};

function closeMistakeDetail() {
  const gate = $('mistake-detail');
  if (gate) gate.classList.add('hidden');
}
window.closeMistakeDetail = closeMistakeDetail;

(function bindMistakeDetail() {
  const gate = $('mistake-detail');
  if (!gate) return;
  $('detail-close').addEventListener('click', closeMistakeDetail);
  $('detail-ok').addEventListener('click', closeMistakeDetail);
  // 点遮罩（不是弹窗本体）也关掉
  gate.addEventListener('click', (e) => { if (e.target === gate) closeMistakeDetail(); });
})();

// 知识点错题列表弹窗：关闭按钮 / 知道了 / 点遮罩 / Esc 都能关
(function bindWeakDetail() {
  const gate = $('weak-detail');
  if (!gate) return;
  $('weak-detail-close').addEventListener('click', closeWeakDetail);
  $('weak-detail-ok').addEventListener('click', closeWeakDetail);
  gate.addEventListener('click', (e) => { if (e.target === gate) closeWeakDetail(); });
})();

// ============ 薄弱点 ============

async function loadWeak() {
  const sel = $('weak-subject');
  try {
    const d = await api('/api/curve?subject=');
    if (sel.options.length <= 1) {
      sel.innerHTML = '<option value="">全部</option>' +
        d.subjects.map(s => `<option>${esc(s)}</option>`).join('');
    }
    if (d.nickname) {
      $('weak-title').innerHTML = `${esc(d.nickname)} 的薄弱点统计 <span class="hint">（按知识点汇总已确认错题）</span>`;
    }
  } catch (_) { /* 401 已处理 */ }
  await drawWeak();
}
$('weak-subject').addEventListener('change', drawWeak);

async function drawWeak() {
  const subject = $('weak-subject').value;
  try {
    const d = await api('/api/weakpoints' + (subject ? '?subject=' + encodeURIComponent(subject) : ''));
    const list = d.weakpoints;
    if (!list.length) { $('weak-list').innerHTML = '<div class="hint">暂无已确认的错题，先去「错题整理」导入。</div>'; return; }
    const max = Math.max(...list.map(x => x.cnt));
    $('weak-list').innerHTML = list.map(x => `
      <div class="weak-bar weak-clickable" data-kp="${esc(x.knowledge_point || '')}"
        title="点击查看该知识点下的错题">
        <span class="name">${esc(x.knowledge_point || '未分类')}</span>
        <span class="track"><span class="fill" style="width:${(x.cnt/max*100).toFixed(0)}%"></span></span>
        <span class="cnt">${x.cnt} 题</span>
        <span class="chevron">›</span>
      </div>`).join('');
    // 点薄弱点条目 → 打开该知识点下的错题列表
    document.querySelectorAll('#weak-list .weak-clickable').forEach(el => {
      el.addEventListener('click', () => openWeakDetail(el.dataset.kp, el.dataset.kp || '未分类'));
    });
  } catch (_) { /* 401 已处理 */ }
}

// 知识点错题列表：按 knowledge_point 从错题缓存里过滤出原题，点「详情」复用详情弹窗
async function openWeakDetail(kp, displayName) {
  // 确保错题缓存已加载（薄弱点 tab 下可能还没拉过错题列表）
  if (!_mistakeList.length) {
    try {
      const d = await api('/api/mistakes?status=confirmed');
      _mistakeList = d.mistakes || [];
    } catch (_) { /* 401 已处理 */ }
  }
  const items = _mistakeList.filter(m => (m.knowledge_point || '') === kp);
  const subjectTag = items[0]?.subject || '';
  $('weak-detail-title').textContent = displayName || '错题列表';
  $('weak-detail-tags').innerHTML = subjectTag
    ? `<span class="detail-tag info">科目：${esc(subjectTag)}</span>
       <span class="detail-tag">${items.length} 道错题</span>`
    : `<span class="detail-tag">${items.length} 道错题</span>`;
  $('weak-detail-body').innerHTML = items.length
    ? items.map(m => `
      <div class="weak-q-item">
        <div class="qi-main">
          <div class="qi-head">
            <b>${m.question_no ? '第 ' + esc(m.question_no) + ' 题' : '错题'}</b>
            ${m.error_type ? `<span class="qi-subject">错因：${esc(errorTypeLabel(m.error_type, m.confidence))}</span>` : ''}
          </div>
          <div class="qi-text">${esc(m.question_text || '（题目未记录）')}</div>
        </div>
        <div class="qi-btn"><button class="ghost" type="button"
          onclick="openMistakeDetail(${m.id})">详情</button></div>
      </div>`).join('')
    : '<div class="hint">没有找到该知识点下的错题。</div>';
  $('weak-detail').classList.remove('hidden');
  $('weak-detail-body').scrollTop = 0;
}

// 函数声明（会提升）：bindWeakDetail 在文件更靠前位置立即执行时也能引用到
function closeWeakDetail() {
  $('weak-detail').classList.add('hidden');
}
window.closeWeakDetail = closeWeakDetail;

// ---------------- 错题重练（简化艾宾浩斯：做对降频、做错回到每天） ----------------

async function loadReview() {
  const list = $('review-list');
  list.innerHTML = '<div class="hint">加载中…</div>';
  let d;
  try {
    d = await api('/api/review/today');
  } catch (_) { return; /* 401 已处理 */ }

  const items = d.items || [];
  if (d.nickname) {
    $('review-title').innerHTML = `${esc(d.nickname)} · 错题重练`;
  }
  const done = items.length;
  if (!done) {
    $('review-sub').textContent = '今天没有到期的错题，都复习到位了。';
    list.innerHTML = '<div class="rv-empty">今日没有需要复习的错题。🎉<br>新增的错题会从今天开始进入复习，做对降频、做错回到每天练。</div>';
    return;
  }
  $('review-sub').textContent = '先自己想一想，再点「看答案」核对；做对降频、做错明天继续。';
  $('review-progress')?.remove();
  const prog = document.createElement('div');
  prog.className = 'rv-progress';
  prog.id = 'review-progress';
  prog.textContent = `今日共 ${done} 道待复习`;
  list.innerHTML = '';
  list.appendChild(prog);

  const cards = items.map((m, i) => {
    const ans = (m.correct_answer || '') || (m.solution || '') || (m.ai_solution || '');
    const hasAns = !!ans;
    return `
      <div class="rv-card" id="rv-${m.id}">
        <div class="rv-head">
          <span class="rv-no">${m.question_no ? '第 ' + esc(m.question_no) + ' 题' : '错题 ' + (i + 1)}</span>
          ${m.subject ? `<span class="rv-tag">${esc(m.subject)}</span>` : ''}
          ${m.knowledge_point ? `<span class="rv-tag">${esc(m.knowledge_point)}</span>` : ''}
          ${m.error_type ? `<span class="rv-tag">错因：${esc(errorTypeLabel(m.error_type, m.confidence))}</span>` : ''}
        </div>
        <div class="rv-qtext">${esc(m.question_text || '（题目未记录）')}</div>
        ${hasAns ? `
        <div class="rv-answer" id="rv-ans-${m.id}">
          ${m.correct_answer ? `<div class="rv-ans-label">正确答案</div><div class="rv-ans-val">${esc(m.correct_answer)}</div>` : ''}
          ${(m.solution || m.ai_solution) ? `<div class="rv-ans-label">解题过程</div><div class="rv-ans-val">${esc(m.solution || m.ai_solution)}</div>` : ''}
        </div>` : ''}
        <div class="rv-actions">
          ${hasAns ? `<button class="ghost" type="button" onclick="rvToggleAnswer(${m.id})">看答案</button>` : ''}
          <button class="rv-btn-correct" type="button" onclick="rvAnswer(${m.id}, true)">✓ 做对了</button>
          <button class="rv-btn-wrong" type="button" onclick="rvAnswer(${m.id}, false)">✗ 没做对</button>
        </div>
      </div>`;
  }).join('');
  list.insertAdjacentHTML('beforeend', cards);
}

// 展开/收起答案
window.rvToggleAnswer = function(id) {
  const el = $('rv-ans-' + id);
  if (el) el.classList.toggle('show');
};

// 提交做对/做错
window.rvAnswer = async function(id, correct) {
  const card = $('rv-' + id);
  if (!card) return;
  try {
    const r = await postJSON('/api/review/answer', { id: id, correct: correct });
    // 即时反馈：这张卡片标记完成并移除
    const label = correct ? '已做对' : '已标记重练';
    card.style.opacity = '0.4';
    card.innerHTML = `<div class="rv-actions">
      <span class="rv-done-hint">${label} · 下次复习：${r.due_date}（间隔 ${r.interval} 天）</span>
    </div>`;
    // 更新顶部进度：已完成 / 今日总数
    const all = document.querySelectorAll('#review-list .rv-card').length;
    const finished = document.querySelectorAll('#review-list .rv-card[style*="opacity"]').length;
    const prog = $('review-progress');
    if (prog) {
      if (finished >= all) {
        prog.textContent = '今日复习全部完成 🎉';
      } else {
        prog.textContent = `今日共 ${all} 道 · 已完成 ${finished} 道`;
      }
    }
  } catch (e) { alert(e.message); }
};

// ---------------- 用户管理（仅管理员） ----------------
async function loadAdminUsers() {
  try {
    const d = await api('/api/admin/users');
    const tb = $('admin-user-table').querySelector('tbody');
    if (!d.users.length) { tb.innerHTML = '<tr><td colspan="6" class="hint">暂无用户</td></tr>'; return; }
    tb.innerHTML = d.users.map(u => `
      <tr>
        <td>${u.id}</td>
        <td>${esc(u.phone)}</td>
        <td>${esc(u.nickname)}</td>
        <td>${esc(u.created_at)}</td>
        <td>${u.login_count}</td>
        <td>${u.is_admin ? '<span class="tag red">管理员</span>' : '<span class="tag gray">普通用户</span>'}</td>
      </tr>`).join('');
  } catch (e) {
    $('admin-user-table').querySelector('tbody').innerHTML = '<tr><td colspan="6" class="hint">加载失败</td></tr>';
  }
}

$('admin-create-btn').addEventListener('click', async () => {
  const msg = (t, k) => { const el = $('admin-msg'); el.textContent = t; el.className = 'auth-msg ' + (k || ''); };
  const phone = $('admin-new-phone').value.trim();
  const nickname = $('admin-new-nickname').value.trim();
  const password = $('admin-new-password').value;
  if (!phone || !nickname || !password) return msg('请填写手机号、昵称和初始密码', 'err');
  try {
    await postJSON('/api/admin/create-user', { phone, nickname, password });
    msg(`已创建账号：${nickname}（${phone}），初始密码请私下告知家长`, 'ok');
    $('admin-new-phone').value = ''; $('admin-new-nickname').value = ''; $('admin-new-password').value = '';
    loadAdminUsers();
  } catch (e) {
    msg(e.message, 'err');
  }
});

// ---------------- 管理员查看意见建议 ----------------
function _openImgViewer(src) {
  const v = document.createElement('div');
  v.className = 'img-viewer';
  v.innerHTML = `<img src="${src}" alt="意见截图">`;
  v.addEventListener('click', () => v.remove());
  document.body.appendChild(v);
}

async function loadAdminSuggests() {
  const box = $('admin-suggest-list');
  try {
    const d = await api('/api/admin/suggests');
    const list = d.suggests || [];
    if (!list.length) {
      box.innerHTML = '<div class="hint">还没有家长提交过意见。</div>';
      return;
    }
    box.innerHTML = list.map(s => {
      const imgs = (s.images || []).map(p =>
        `<img data-src="/api/admin/suggest-image?uid=${encodeURIComponent(s.user_id)}&path=${encodeURIComponent(p)}" alt="截图" loading="lazy">`).join('');
      const imgHtml = imgs ? `<div class="suggest-imgs">${imgs}</div>` : '';
      return `
      <div class="suggest-item">
        <div class="suggest-meta">
          <b>${esc(s.nickname || '匿名')}</b>
          <span class="phone">${esc(s.phone || '')}</span>
          <span class="t">${esc(s.time || '')}</span>
        </div>
        <div class="suggest-content">${esc(s.content || '')}</div>
        ${imgHtml}
      </div>`;
    }).join('');
    // 带 token 拉缩略图（img 标签带不了 Authorization header），点开看大图
    box.querySelectorAll('.suggest-imgs img').forEach(img => {
      loadThumbImg(img, img.dataset.src);
      img.addEventListener('click', () => _openImgViewer(img.src));
    });
  } catch (e) {
    box.innerHTML = '<div class="hint">加载失败：' + esc(e.message) + '</div>';
  }
}
$('admin-suggest-refresh').addEventListener('click', loadAdminSuggests);

// ---------------- 意见建议 ----------------
let _suggestImgs = [];  // 待提交的贴图（File 对象数组，最多 3 张）
const SUGGEST_MAX_IMG = 3;

function renderSuggestPreviews() {
  const box = $('suggest-previews');
  if (!box) return;
  box.innerHTML = '';
  _suggestImgs.forEach((f, i) => {
    const url = f._previewUrl || (f._previewUrl = URL.createObjectURL(f));
    const d = document.createElement('div');
    d.className = 'suggest-thumb';
    d.innerHTML = `<img src="${url}" alt="截图"><span class="rm" data-i="${i}">×</span>`;
    d.querySelector('.rm').addEventListener('click', () => {
      _suggestImgs.splice(i, 1);
      renderSuggestPreviews();
    });
    box.appendChild(d);
  });
}

function addSuggestImgs(list) {
  const arr = Array.from(list || []);
  const room = SUGGEST_MAX_IMG - _suggestImgs.length;
  if (arr.length > room) {
    arr.splice(room);
    if (room <= 0) {
      $('suggest-msg').textContent = '最多附 3 张截图';
      $('suggest-msg').className = 'auth-msg err';
      return;
    }
  }
  _suggestImgs = _suggestImgs.concat(arr);
  renderSuggestPreviews();
}

// 在意见输入框里直接粘贴截图
$('suggest-input').addEventListener('paste', (e) => {
  const items = e.clipboardData && e.clipboardData.items;
  if (!items) return;
  const imgs = [];
  for (const it of items) {
    if (it.type && it.type.startsWith('image/')) {
      const f = it.getAsFile();
      if (f) imgs.push(f);
    }
  }
  if (imgs.length) {
    e.preventDefault();  // 拦截默认粘贴，避免把图片乱码塞进文本框
    addSuggestImgs(imgs);
  }
});

$('suggest-pick').addEventListener('click', () => {
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = 'image/*';
  inp.multiple = true;
  inp.addEventListener('change', () => { if (inp.files.length) addSuggestImgs(inp.files); });
  inp.click();
});

$('suggest-save').addEventListener('click', async () => {
  const input = $('suggest-input');
  const msg = (t, k) => { const el = $('suggest-msg'); el.textContent = t; el.className = 'auth-msg ' + (k || ''); };
  const content = input.value.trim();
  if (!content) return msg('请先写下您的意见', 'err');
  try {
    const fd = new FormData();
    fd.append('content', content);
    _suggestImgs.forEach(f => fd.append('images', f, f.name || 'screenshot.png'));
    await api('/api/suggest', { method: 'POST', body: fd });
    input.value = '';
    _suggestImgs = [];
    renderSuggestPreviews();
    msg('谢谢您的意见，我们已认真记录，会持续改进产品', 'ok');
  } catch (e) {
    msg(e.message, 'err');
  }
});

// ---------------- 启动 ----------------
async function loadMeta() {
  try {
    META = await fetch('/api/meta').then(r => r.json());
  } catch (_) {
    META = { register_enabled: true, vision_ready: true };
    return;
  }
  // 线上关闭自助注册：隐藏注册入口，改文案
  if (!META.register_enabled) {
    $('auth-tab-register').classList.add('hidden');
    $('auth-foot').textContent = '账号由管理员开通；忘记密码可用手机号接收短信验证码重置密码。';
    if (!$('form-register').classList.contains('hidden')) switchAuthMode('login');
  }
  // 注册关闭：把「获取验证码」按钮直接禁用，别等点了才报 403
  if (!META.register_enabled && $('reg-send')) {
    $('reg-send').disabled = true;
    $('reg-send').textContent = '注册已关闭';
  }
  // 云端视觉 API 未配置：页面顶部给出明确提示，不静默失败
  if (!META.vision_ready) {
    const n = $('vision-notice');
    n.textContent = '⚠️ 照片识别暂未启用：' + (META.vision_message || '视觉服务未配置');
    n.classList.remove('hidden');
  }
}

async function boot() {
  await loadMeta();
  const token = localStorage.getItem(TOKEN_KEY);
  // 没登录就直接给首页（空白成绩曲线 + 登录入口），不弹登录框拦人
  if (!token) { showGuest(); return; }
  try {
    const d = await api('/api/auth/me');
    ME = d.user;
    hideAuth();
    applyUser();
    await loadStudents();   // 先加载学生档案，确定当前学生，再拉业务数据
    initData();
  } catch (_) {
    localStorage.removeItem(TOKEN_KEY);
    showGuest('登录已过期，请重新登录');
  }
}

function initData() {
  loadSubjects();
  loadExamList();
  loadExamOptions().catch(() => {});
}

// ---------------- 学生档案（多孩子） ----------------
let _students = []; // [{id, name, ...}]

async function loadStudents() {
  try {
    const d = await api('/api/students');
    _students = d.students || [];
    const def = d.default_student_id;
    // 恢复上次选的学生（localStorage），没有则用默认第一个
    const saved = localStorage.getItem('score_student_id');
    let sid = saved && _students.some(s => String(s.id) === String(saved))
      ? parseInt(saved, 10) : def;
    if (!_students.some(s => s.id === sid)) sid = _students[0]?.id;
    CUR_STUDENT_ID = sid || null;
    renderStudentSwitcher();
  } catch (_) { /* 401 已处理 */ }
}

function renderStudentSwitcher() {
  const box = $('student-switcher');
  if (!box) return;
  if (!_students.length) { box.classList.add('hidden'); return; }
  box.classList.remove('hidden');
  const sel = $('student-select');
  sel.innerHTML = _students.map(s =>
    `<option value="${s.id}" ${s.id === CUR_STUDENT_ID ? 'selected' : ''}>${esc(s.name)}</option>`).join('');
}

// 切换学生：更新当前学生并重拉所有 tab 数据
window.switchStudent = async function() {
  const sid = parseInt($('student-select').value, 10);
  if (sid === CUR_STUDENT_ID) return;
  CUR_STUDENT_ID = sid;
  localStorage.setItem('score_student_id', String(sid));
  // 清空旧学生残留数据，重拉
  loadSubjects();
  loadExamList();
  loadExamOptions().catch(() => {});
  loadMistakeList();
  loadWeak();
  // 当前可见的 tab 重新渲染
  const active = document.querySelector('.tabs button.active, .mobile-nav button.active');
  if (active && active.dataset.tab === 'review') loadReview();
};

// 新增学生
window.addStudent = async function() {
  const name = (prompt('请输入新学生的名字（如「二宝」）：') || '').trim();
  if (!name) return;
  try {
    await postJSON('/api/students', { name });
    await loadStudents();
    // 切到新学生
    const s = _students.find(x => x.name === name);
    if (s) {
      CUR_STUDENT_ID = s.id;
      localStorage.setItem('score_student_id', String(s.id));
      renderStudentSwitcher();
      loadSubjects(); loadExamList(); loadMistakeList(); loadWeak();
    }
  } catch (e) { alert(e.message); }
};

// 给学生改名（默认「我的孩子」可改成「大宝」等）
window.renameStudent = async function() {
  if (!CUR_STUDENT_ID) return;
  const cur = _students.find(s => s.id === CUR_STUDENT_ID);
  const name = (prompt('给「' + (cur ? cur.name : '') + '」改个名字：', cur ? cur.name : '') || '').trim();
  if (!name || name === cur.name) return;
  try {
    await postJSON('/api/students/rename', { id: CUR_STUDENT_ID, name });
    await loadStudents();
  } catch (e) { alert(e.message); }
};

// 删除学生（危险：连同其名下考试/成绩/错题一起删，需二次确认）
window.deleteStudent = async function() {
  if (!CUR_STUDENT_ID) return;
  const cur = _students.find(s => s.id === CUR_STUDENT_ID);
  const name = cur ? cur.name : '这个孩子';
  if (!confirm(`确定删除「${name}」吗？\n\n这会同时删除 TA 名下的全部考试、成绩和错题，且不可恢复。`)) return;
  try {
    await postJSON('/api/students/delete', { id: CUR_STUDENT_ID });
    // 删除后重新加载学生列表，自动切到剩余的第一个
    CUR_STUDENT_ID = null;
    localStorage.removeItem('score_student_id');
    await loadStudents();
    // 重拉当前 tab 数据
    loadSubjects(); loadExamList(); loadExamOptions().catch(() => {});
    loadMistakeList(); loadWeak();
    const active = document.querySelector('.tabs button.active, .mobile-nav button.active');
    if (active && active.dataset.tab === 'review') loadReview();
  } catch (e) { alert(e.message); }
};

function esc(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

boot();
