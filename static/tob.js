/* 启程 机构工作台（ToB）—— 独立于家长端的单页。
 * 复用家长端同一套登录 token（localStorage.score_token），
 * 所有请求带 Authorization Bearer；越权由后端 403 兜底。
 */
'use strict';

const TOKEN_KEY = 'score_token';

const state = {
  user: null,
  orgs: [],
  orgId: null,
  orgRole: '',
  org: null,
  members: [],
  classes: [],
  students: [],
  classId: null,
  classInfo: null,
  classStudents: [],
  dashboard: null,
};

let charts = [];

// ---------------- 工具 ----------------

function token() { return localStorage.getItem(TOKEN_KEY); }

async function api(method, path, body) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const t = token();
  if (t) headers['Authorization'] = 'Bearer ' + t;
  const resp = await fetch(path, {
    method, headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await resp.json(); } catch (_) { /* 空响应 */ }
  if (!resp.ok) {
    const msg = data.detail || ('HTTP ' + resp.status);
    if (resp.status === 401) {
      toast('登录已过期，请返回家长端重新登录', true);
      setTimeout(() => location.href = '/', 1200);
    }
    throw new Error(msg);
  }
  return data;
}

function toast(msg, isErr) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast' + (isErr ? ' err' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add('hidden'), 2200);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function showView(name) {
  ['view-orgs', 'view-org', 'view-class'].forEach(v => {
    document.getElementById(v).classList.toggle('hidden', v !== 'view-' + name);
  });
}

function isManager() { return state.orgRole === 'owner' || state.orgRole === 'admin'; }
function isOwner() { return state.orgRole === 'owner'; }

// ---------------- 初始化 ----------------

async function init() {
  if (!token()) {
    document.getElementById('app').innerHTML =
      '<div class="card empty">尚未登录。<a href="/">请先到家长端登录</a>，再进入机构工作台。</div>';
    return;
  }
  document.getElementById('btn-logout').addEventListener('click', logout);
  document.getElementById('btn-create-org').addEventListener('click', createOrg);
  document.getElementById('btn-back-orgs').addEventListener('click', () => showView('orgs'));
  document.getElementById('btn-back-org').addEventListener('click', () => showView('org'));
  document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => switchTab(t.dataset.tab)));

  document.getElementById('btn-create-class').addEventListener('click', createClass);
  document.getElementById('btn-cancel-class').addEventListener('click', () =>
    document.getElementById('class-create-form').classList.add('hidden'));
  document.getElementById('btn-add-student').addEventListener('click', addStudent);
  document.getElementById('btn-add-member').addEventListener('click', addMember);
  document.getElementById('btn-add-to-class').addEventListener('click', addToClass);
  bindTobPhoto();

  try {
    const me = await api('GET', '/api/auth/me');
    state.user = me.user || {};
    document.getElementById('user-name').textContent =
      state.user.nickname || state.user.phone || '';
    await loadOrgs();
  } catch (e) {
    toast(e.message, true);
  }
}

async function logout() {
  try { await api('POST', '/api/auth/logout', {}); } catch (_) { /* token 已失效 */ }
  localStorage.removeItem(TOKEN_KEY);
  location.href = '/';
}

// ---------------- 机构列表 ----------------

async function loadOrgs() {
  try {
    const d = await api('GET', '/api/orgs');
    state.orgs = d.orgs || [];
    renderOrgs();
  } catch (e) { toast(e.message, true); }
}

function renderOrgs() {
  const box = document.getElementById('org-list');
  if (!state.orgs.length) {
    box.innerHTML = '<div class="card empty" style="grid-column:1/-1;">还没有机构，点右上角「创建机构」开始。</div>';
    return;
  }
  box.innerHTML = state.orgs.map(o => `
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <div>
          <h3 style="font-size:15px;">${esc(o.name)}</h3>
          <span class="pill ${o.role}">${o.role === 'owner' ? '创建者' : o.role === 'admin' ? '管理员' : '老师'}</span>
        </div>
        <button class="btn primary sm" data-org="${o.id}">进入</button>
      </div>
    </div>`).join('');
  box.querySelectorAll('[data-org]').forEach(b => b.addEventListener('click', () => selectOrg(b.dataset.org)));
}

async function createOrg() {
  const name = prompt('机构名称：');
  if (!name || !name.trim()) return;
  try {
    const d = await api('POST', '/api/orgs', { name: name.trim() });
    toast('机构已创建');
    await loadOrgs();
    await selectOrg(d.org_id);
  } catch (e) { toast(e.message, true); }
}

async function selectOrg(orgId) {
  state.orgId = orgId;
  try {
    const d = await api('GET', '/api/orgs/' + orgId);
    state.org = d.org;
    const members = await api('GET', '/api/orgs/' + orgId + '/members');
    state.members = members.members || [];
    state.orgRole = (state.members.find(m => m.user_id === state.user.id) || {}).role || 'teacher';
    const [cls, stu] = await Promise.all([
      api('GET', '/api/orgs/' + orgId + '/classes'),
      api('GET', '/api/orgs/' + orgId + '/students'),
    ]);
    state.classes = cls.classes || [];
    state.students = stu.students || [];
    renderOrg();
    showView('org');
  } catch (e) { toast(e.message, true); }
}

function renderOrg() {
  document.getElementById('org-title').textContent = state.org ? state.org.name : '';
  const role = document.getElementById('org-role');
  role.textContent = state.orgRole === 'owner' ? '创建者' : state.orgRole === 'admin' ? '管理员' : '老师';
  role.className = 'role-tag' + (state.orgRole === 'owner' ? ' owner' : '');

  // 建班级表单：owner/admin 可见
  document.getElementById('class-create-form').classList.toggle('hidden', !isManager());
  // 添加成员表单：owner/admin 可见
  document.getElementById('member-add-form').classList.toggle('hidden', !isManager());

  renderClasses();
  renderStudents();
  renderMembers();
}

function switchTab(tab) {
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  ['classes', 'students', 'members'].forEach(t =>
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== tab));
}

// ---------------- 班级 ----------------

function renderClasses() {
  const box = document.getElementById('class-list');
  if (!state.classes.length) {
    box.innerHTML = '<div class="card empty" style="grid-column:1/-1;">还没有班级。</div>';
    return;
  }
  box.innerHTML = state.classes.map(c => `
    <div class="card" style="cursor:pointer;" data-class="${c.id}">
      <h3 style="font-size:15px;">${esc(c.name)}</h3>
      <div class="muted">创建于 ${esc((c.created_at || '').slice(0, 10))}</div>
    </div>`).join('');
  box.querySelectorAll('[data-class]').forEach(el =>
    el.addEventListener('click', () => selectClass(el.dataset.class)));
}

async function createClass() {
  const name = document.getElementById('new-class-name').value.trim();
  if (!name) { toast('班级名称不能为空', true); return; }
  try {
    await api('POST', '/api/orgs/' + state.orgId + '/classes', { name });
    toast('班级已创建');
    document.getElementById('new-class-name').value = '';
    document.getElementById('class-create-form').classList.add('hidden');
    const d = await api('GET', '/api/orgs/' + state.orgId + '/classes');
    state.classes = d.classes || [];
    renderClasses();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 学生池 ----------------

function renderStudents() {
  document.getElementById('stu-pool-count').textContent = `共 ${state.students.length} 人`;
  const box = document.getElementById('stu-pool');
  if (!state.students.length) {
    box.innerHTML = '<div class="empty">学生池为空，先添加学生。</div>';
    return;
  }
  box.innerHTML = '<table><thead><tr><th>姓名</th><th>手机号</th><th>添加时间</th></tr></thead><tbody>' +
    state.students.map(s => `<tr><td>${esc(s.name)}</td><td>${esc(s.phone || '-')}</td><td>${esc((s.created_at || '').slice(0, 10))}</td></tr>`).join('') +
    '</tbody></table>';
}

async function addStudent() {
  const name = document.getElementById('new-stu-name').value.trim();
  if (!name) { toast('学生姓名不能为空', true); return; }
  try {
    await api('POST', '/api/orgs/' + state.orgId + '/students', {
      name, phone: document.getElementById('new-stu-phone').value.trim(),
    });
    toast('学生已添加');
    document.getElementById('new-stu-name').value = '';
    document.getElementById('new-stu-phone').value = '';
    const d = await api('GET', '/api/orgs/' + state.orgId + '/students');
    state.students = d.students || [];
    renderStudents();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 成员 ----------------

function renderMembers() {
  const box = document.getElementById('member-list');
  box.innerHTML = '<table><thead><tr><th>昵称</th><th>手机号</th><th>角色</th>' +
    (isManager() ? '<th>操作</th>' : '') + '</tr></thead><tbody>' +
    state.members.map(m => {
      const roleTxt = m.role === 'owner' ? '创建者' : m.role === 'admin' ? '管理员' : '老师';
      let ops = '';
      if (isManager() && m.role !== 'owner') {
        ops = `<button class="btn sm" data-role="${m.user_id}">${m.role === 'teacher' ? '设为管理员' : '设为老师'}</button>
               <button class="btn danger sm" data-rm="${m.user_id}">移除</button>`;
      }
      return `<tr><td>${esc(m.nickname || '-')}</td><td>${esc(m.phone)}</td>
              <td><span class="pill ${m.role}">${roleTxt}</span></td>
              ${isManager() ? '<td>' + ops + '</td>' : ''}</tr>`;
    }).join('') + '</tbody></table>';

  box.querySelectorAll('[data-role]').forEach(b => b.addEventListener('click', () => changeRole(b.dataset.role)));
  box.querySelectorAll('[data-rm]').forEach(b => b.addEventListener('click', () => removeMember(b.dataset.rm)));
}

async function addMember() {
  const phone = document.getElementById('new-member-phone').value.trim();
  if (!phone) { toast('手机号不能为空', true); return; }
  const role = document.getElementById('new-member-role').value;
  try {
    await api('POST', '/api/orgs/' + state.orgId + '/members', { phone, role });
    toast('成员已添加');
    document.getElementById('new-member-phone').value = '';
    const d = await api('GET', '/api/orgs/' + state.orgId + '/members');
    state.members = d.members || [];
    renderMembers();
  } catch (e) { toast(e.message, true); }
}

async function changeRole(uid) {
  const m = state.members.find(x => String(x.user_id) === String(uid));
  const newRole = m.role === 'teacher' ? 'admin' : 'teacher';
  if (!confirm(`将「${m.nickname || m.phone}」设为${newRole === 'admin' ? '管理员' : '老师'}？`)) return;
  try {
    await api('POST', '/api/orgs/' + state.orgId + '/members/role', { user_id: parseInt(uid, 10), role: newRole });
    toast('角色已更新');
    const d = await api('GET', '/api/orgs/' + state.orgId + '/members');
    state.members = d.members || [];
    renderMembers();
  } catch (e) { toast(e.message, true); }
}

async function removeMember(uid) {
  const m = state.members.find(x => String(x.user_id) === String(uid));
  if (!confirm(`确认移除成员「${m.nickname || m.phone}」？`)) return;
  try {
    await api('POST', '/api/orgs/' + state.orgId + '/members/remove', { user_id: parseInt(uid, 10) });
    toast('成员已移除');
    const d = await api('GET', '/api/orgs/' + state.orgId + '/members');
    state.members = d.members || [];
    renderMembers();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 班级详情 ----------------

async function selectClass(classId) {
  state.classId = classId;
  state.classInfo = state.classes.find(c => String(c.id) === String(classId));
  document.getElementById('class-title').textContent = state.classInfo ? state.classInfo.name : '';
  await loadClass();
  showView('class');
}

async function loadClass() {
  try {
    const [stu, dash] = await Promise.all([
      api('GET', '/api/classes/' + state.classId + '/students'),
      api('GET', '/api/classes/' + state.classId + '/dashboard'),
    ]);
    state.classStudents = stu.students || [];
    state.dashboard = dash;
    renderClass();
  } catch (e) { toast(e.message, true); }
}

function renderClass() {
  document.getElementById('class-stu-count').textContent = `（${state.classStudents.length} 人）`;

  // 学生池下拉（未入班的学生优先）
  const inClassIds = new Set(state.classStudents.map(s => s.org_student_id));
  const pool = document.getElementById('select-stu-to-class');
  pool.innerHTML = state.students
    .filter(s => !inClassIds.has(s.id))
    .map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join('') ||
    '<option value="">学生池里没有可入班的学生</option>';

  // 录入下拉
  const mkSel = document.getElementById('mk-student');
  const scSel = document.getElementById('sc-student');
  const opts = state.classStudents.map(s => `<option value="${s.org_student_id}">${esc(s.name)}</option>`).join('');
  mkSel.innerHTML = opts || '<option value="">班级暂无学生</option>';
  scSel.innerHTML = opts || '<option value="">班级暂无学生</option>';

  // 班级学生列表
  const box = document.getElementById('class-students');
  if (!state.classStudents.length) {
    box.innerHTML = '<div class="empty">班级还没有学生。</div>';
  } else {
    box.innerHTML = '<table><thead><tr><th>姓名</th>' + (isManager() ? '<th>操作</th>' : '') +
      '</tr></thead><tbody>' +
      state.classStudents.map(s => `<tr><td>${esc(s.name)}</td>` +
        (isManager() ? `<td><button class="btn danger sm" data-out="${s.org_student_id}">移出</button></td>` : '') +
        '</tr>').join('') + '</tbody></table>';
    box.querySelectorAll('[data-out]').forEach(b => b.addEventListener('click', () => removeFromClass(b.dataset.out)));
  }

  renderDashboard();
}

async function addToClass() {
  const sid = document.getElementById('select-stu-to-class').value;
  if (!sid) { toast('请先选择学生', true); return; }
  try {
    await api('POST', '/api/classes/' + state.classId + '/students', { org_student_id: parseInt(sid, 10) });
    toast('已入班');
    await loadClass();
  } catch (e) { toast(e.message, true); }
}

async function removeFromClass(sid) {
  if (!confirm('确认将该学生移出班级？')) return;
  try {
    await api('POST', '/api/classes/' + state.classId + '/students/remove', { org_student_id: parseInt(sid, 10) });
    toast('已移出');
    await loadClass();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 拍照识别录入（复用家长端 /api/extract/* 识别能力） ----------------

let _paperState = { questions: [], hasHandwriting: null, paperThumb: '' };
let _mistakeRows = [];
let _scoreRows = [];

const TOB_ERROR_TYPES = ['计算错误', '概念不清', '审题失误', '空白'];

// 拍照上传：FormData + Authorization，带超时保护
async function uploadPhoto(path, file, fields, timeoutMs, fieldName) {
  const fd = new FormData();
  fd.append(fieldName || 'file', file, file.name);
  if (fields) Object.keys(fields).forEach(k => fd.append(k, fields[k]));
  const t = token();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs || 240000);
  try {
    const resp = await fetch(path, {
      method: 'POST',
      headers: t ? { 'Authorization': 'Bearer ' + t } : {},
      body: fd,
      signal: ctrl.signal,
    });
    let data = {};
    try { data = await resp.json(); } catch (_) { /* 空响应 */ }
    if (!resp.ok) {
      let msg = data.detail || data.error || ('HTTP ' + resp.status);
      if (typeof msg !== 'string') msg = '上传失败（HTTP ' + resp.status + '）';
      if (resp.status === 401) {
        toast('登录已过期，请返回家长端重新登录', true);
        setTimeout(() => location.href = '/', 1200);
      }
      throw new Error(msg);
    }
    return data;
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('识别超时：服务响应太慢，请稍后重试');
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function setDropStatus(msgId, text, type) {
  const el = document.getElementById(msgId);
  if (!el) return;
  if (!text) { el.className = 'drop-status hidden'; return; }
  el.textContent = text;
  el.className = 'drop-status ' + (type || '');
}

function bindPhotoDrop(dropId, inputId, onFile) {
  const drop = document.getElementById(dropId);
  const input = document.getElementById(inputId);
  drop.addEventListener('click', () => input.click());
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.style.borderColor = 'var(--primary)'; });
  drop.addEventListener('dragleave', () => { drop.style.borderColor = ''; });
  drop.addEventListener('drop', (e) => {
    e.preventDefault();
    drop.style.borderColor = '';
    if (e.dataTransfer.files.length) onFile(e.dataTransfer.files[0]);
  });
  input.addEventListener('change', () => {
    if (input.files.length) { onFile(input.files[0]); input.value = ''; }
  });
}

function bindTobPhoto() {
  bindPhotoDrop('tob-paper-drop', 'tob-paper-file', doUploadPaper);
  bindPhotoDrop('tob-sheet-drop', 'tob-sheet-file', doUploadSheet);
  bindPhotoDrop('tob-score-drop', 'tob-score-file', doUploadScore);
  document.getElementById('tob-mistake-save').addEventListener('click', saveMistakes);
  document.getElementById('tob-mistake-cancel').addEventListener('click', cancelMistakes);
  document.getElementById('tob-score-save').addEventListener('click', saveScores);
  document.getElementById('tob-score-cancel').addEventListener('click', cancelScores);
  document.getElementById('tob-mk-check-all').addEventListener('change', (e) => {
    document.querySelectorAll('#tob-mistake-table tbody input[type="checkbox"]').forEach(cb => { cb.checked = e.target.checked; });
  });
  document.getElementById('tob-template-link').addEventListener('click', (e) => { e.preventDefault(); downloadTemplate(); });
  bindPhotoDrop('tob-import-drop', 'tob-import-file', doImportScores);
}

// ---- 错题：试卷 + 答题卡两段式 ----

async function doUploadPaper(file) {
  setDropStatus('tob-paper-msg', '正在识别试卷…（题目多时需 1~2 分钟）', 'loading');
  document.getElementById('tob-mistake-result').classList.add('hidden');
  try {
    const d = await uploadPhoto('/api/extract/paper', file, null, 210000);
    if (!d.ok) {
      setDropStatus('tob-paper-msg', '识别失败：' + (d.error || '未知错误'), 'err');
      return;
    }
    _paperState.questions = d.questions || [];
    _paperState.hasHandwriting = d.has_handwriting;
    _paperState.paperThumb = d.paper_thumb || '';
    const n = _paperState.questions.length;
    let summary = `已识别试卷题目 ${n} 道`;
    const fallback = d.fallback_mistakes || [];
    if (fallback.length) {
      summary += `，检测到试卷手写作答，已临时识别出 ${fallback.length} 道错题（建议继续上传答题卡更准）`;
      showMistakeResult(fallback);
    } else if (_paperState.hasHandwriting === false) {
      summary += '，未检测到试卷手写作答，请上传答题卡';
    } else {
      summary += '，请继续上传答题卡';
    }
    const sum = document.getElementById('tob-paper-summary');
    sum.textContent = summary;
    sum.classList.remove('hidden');
    setDropStatus('tob-paper-msg', '试卷识别成功', 'ok');
  } catch (e) {
    setDropStatus('tob-paper-msg', '识别失败：' + e.message, 'err');
  }
}

async function doUploadSheet(file) {
  if (!_paperState.questions.length) {
    setDropStatus('tob-sheet-msg', '请先上传试卷识别题目', 'err');
    return;
  }
  setDropStatus('tob-sheet-msg', '正在识别答题卡…（需 1~2 分钟）', 'loading');
  try {
    const d = await uploadPhoto('/api/extract/answer-sheet', file, {
      questions: JSON.stringify(_paperState.questions),
      paper_thumb: _paperState.paperThumb || '',
    }, 240000);
    if (!d.ok) {
      setDropStatus('tob-sheet-msg', d.error || '识别失败', 'err');
      return;
    }
    showMistakeResult(d.mistakes || []);
    setDropStatus('tob-sheet-msg', '答题卡识别成功', 'ok');
  } catch (e) {
    setDropStatus('tob-sheet-msg', '识别失败：' + e.message, 'err');
  }
}

function showMistakeResult(items) {
  _mistakeRows = items || [];
  if (!_mistakeRows.length) {
    document.getElementById('tob-mistake-result').classList.add('hidden');
    toast('没识别出错题（可能全对，或作答识别不清）', true);
    return;
  }
  renderMistakeTable();
  document.getElementById('tob-mistake-result').classList.remove('hidden');
  document.getElementById('tob-mistake-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderMistakeTable() {
  const tb = document.querySelector('#tob-mistake-table tbody');
  tb.innerHTML = _mistakeRows.map((m, i) => `
    <tr>
      <td><input type="checkbox" data-i="${i}" ${m._checked === false ? '' : 'checked'}></td>
      <td><input value="${esc(m.question_no)}" data-i="${i}" data-k="question_no"></td>
      <td><textarea rows="2" data-i="${i}" data-k="question_text">${esc(m.question_text)}</textarea></td>
      <td><textarea rows="2" data-i="${i}" data-k="student_answer">${esc(m.student_answer)}</textarea></td>
      <td><select data-i="${i}" data-k="error_type">
        ${TOB_ERROR_TYPES.map(t => `<option value="${t}" ${m.error_type === t ? 'selected' : ''}>${t}</option>`).join('')}
      </select></td>
      <td><textarea rows="2" data-i="${i}" data-k="knowledge_point">${esc(m.knowledge_point)}</textarea></td>
      <td><textarea rows="2" data-i="${i}" data-k="correct_answer">${esc(m.correct_answer)}</textarea></td>
      <td><textarea rows="2" data-i="${i}" data-k="solution">${esc(m.solution)}</textarea></td>
    </tr>`).join('');
}

function cancelMistakes() {
  document.getElementById('tob-mistake-result').classList.add('hidden');
  _mistakeRows = [];
  _paperState = { questions: [], hasHandwriting: null, paperThumb: '' };
  document.getElementById('tob-paper-summary').classList.add('hidden');
  setDropStatus('tob-paper-msg', '', '');
  setDropStatus('tob-sheet-msg', '', '');
}

async function saveMistakes() {
  const sid = document.getElementById('mk-student').value;
  if (!sid) { toast('请先选择学生', true); return; }
  const subject = document.getElementById('mk-subject').value.trim();
  if (!subject) { toast('请填科目', true); return; }
  const rows = [];
  document.querySelectorAll('#tob-mistake-table tbody tr').forEach((tr) => {
    const cb = tr.querySelector('input[type="checkbox"]');
    if (!cb || !cb.checked) return;
    const get = (k) => { const el = tr.querySelector(`[data-k="${k}"]`); return el ? el.value.trim() : ''; };
    rows.push({
      subject,
      error_type: get('error_type') || '计算错误',
      question_text: get('question_text'),
      student_answer: get('student_answer'),
      knowledge_point: get('knowledge_point'),
      correct_answer: get('correct_answer'),
      solution: get('solution'),
    });
  });
  if (!rows.length) { toast('请至少勾选一道错题', true); return; }
  let ok = 0;
  for (const r of rows) {
    try {
      await api('POST', `/api/classes/${state.classId}/students/${sid}/mistakes`, r);
      ok++;
    } catch (e) {
      toast(`第 ${ok + 1} 道错题保存失败：${e.message}`, true);
      return;
    }
  }
  toast(`已入库 ${ok} 道错题`);
  cancelMistakes();
  await loadClass();
}

// ---- 成绩：拍单学生成绩表 ----

async function doUploadScore(file) {
  setDropStatus('tob-score-msg', '正在识别成绩表…', 'loading');
  document.getElementById('tob-score-result').classList.add('hidden');
  try {
    const d = await uploadPhoto('/api/extract/scores', file, null, 210000, 'files');
    if (!d.ok) {
      setDropStatus('tob-score-msg', '识别失败：' + (d.error || '未知错误'), 'err');
      return;
    }
    _scoreRows = d.scores || [];
    if (!_scoreRows.length) {
      setDropStatus('tob-score-msg', '没识别出成绩，请重拍清晰的成绩表', 'err');
      return;
    }
    renderScoreTable();
    document.getElementById('tob-score-result').classList.remove('hidden');
    setDropStatus('tob-score-msg', `识别成功，共 ${_scoreRows.length} 科，请核对`, 'ok');
  } catch (e) {
    setDropStatus('tob-score-msg', '识别失败：' + e.message, 'err');
  }
}

function renderScoreTable() {
  const tb = document.querySelector('#tob-score-table tbody');
  tb.innerHTML = _scoreRows.map((s, i) => `
    <tr>
      <td><input value="${esc(s.subject)}" data-i="${i}" data-k="subject"></td>
      <td><input type="number" value="${s.score}" data-i="${i}" data-k="score"></td>
      <td><input type="number" value="${s.full_score || ''}" data-i="${i}" data-k="full_score" placeholder="满分"></td>
    </tr>`).join('');
}

function cancelScores() {
  document.getElementById('tob-score-result').classList.add('hidden');
  _scoreRows = [];
  setDropStatus('tob-score-msg', '', '');
}

async function saveScores() {
  const sid = document.getElementById('sc-student').value;
  if (!sid) { toast('请先选择学生', true); return; }
  const rows = [];
  document.querySelectorAll('#tob-score-table tbody tr').forEach((tr) => {
    const get = (k) => { const el = tr.querySelector(`[data-k="${k}"]`); return el ? el.value : ''; };
    const subject = get('subject').trim();
    const score = parseFloat(get('score'));
    const full = parseFloat(get('full_score'));
    if (!subject || isNaN(score) || isNaN(full) || full <= 0) return;
    rows.push({ subject, score, full_score: full });
  });
  if (!rows.length) { toast('没有可入库的成绩，请核对科目/分数/满分', true); return; }
  let ok = 0;
  for (const r of rows) {
    try {
      await api('POST', `/api/classes/${state.classId}/students/${sid}/scores`, r);
      ok++;
    } catch (e) {
      toast(`第 ${ok + 1} 科成绩保存失败：${e.message}`, true);
      return;
    }
  }
  toast(`已入库 ${ok} 科成绩`);
  cancelScores();
  await loadClass();
}

// ---- 班级成绩批量导入（Excel/CSV）----

async function downloadTemplate() {
  try {
    const t = token();
    const resp = await fetch(`/api/classes/${state.classId}/scores-template`, {
      headers: t ? { 'Authorization': 'Bearer ' + t } : {},
    });
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || ('HTTP ' + resp.status));
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'scores_template.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    toast('模板下载失败：' + e.message, true);
  }
}

async function doImportScores(file) {
  setDropStatus('tob-import-msg', '正在导入…', 'loading');
  document.getElementById('tob-import-result').classList.add('hidden');
  try {
    const d = await uploadPhoto(`/api/classes/${state.classId}/import-scores`, file, null, 60000);
    if (!d.ok) {
      setDropStatus('tob-import-msg', '导入失败：' + (d.error || '未知错误'), 'err');
      return;
    }
    const parts = [`成功导入 ${d.imported} 条成绩（${d.matched_students} 名学生）`];
    if (d.skipped_students && d.skipped_students.length) {
      parts.push(`未匹配学生：${d.skipped_students.join('、')}（请先加入班级）`);
    }
    if (d.bad_cells) parts.push(`跳过非法/越界单元格 ${d.bad_cells} 个`);
    const sum = document.getElementById('tob-import-summary');
    sum.textContent = parts.join('；');
    document.getElementById('tob-import-result').classList.remove('hidden');
    setDropStatus('tob-import-msg', '导入完成', 'ok');
    await loadClass();
  } catch (e) {
    setDropStatus('tob-import-msg', '导入失败：' + e.message, 'err');
  }
}

// ---------------- 班级看板 ----------------

function renderDashboard() {
  const box = document.getElementById('dashboard');
  const d = state.dashboard || {};
  charts.forEach(c => { try { c.destroy(); } catch (_) { /* noop */ } });
  charts = [];

  const errorTypes = d.error_type_dist || [];
  const weakPoints = d.weak_points || [];
  const scoreDist = d.score_dist || [];

  let html = `<div class="muted" style="margin-bottom:10px;">学生 ${d.student_count || 0} 人 ·
    已录错题 ${errorTypes.reduce((a, b) => a + b.count, 0)} 条 ·
    已录成绩 ${scoreDist.reduce((a, b) => a + b.count, 0)} 条</div>`;

  // 错因分布
  html += '<div class="section-title">错因分布</div>';
  if (errorTypes.length) {
    const max = Math.max(...errorTypes.map(e => e.count));
    html += errorTypes.map(e => `
      <div class="bar-row">
        <div class="bar-label">${esc(e.error_type)}</div>
        <div class="bar-track"><div class="bar-fill" style="width:${Math.max(8, e.count / max * 100)}%">${e.count}</div></div>
      </div>`).join('');
  } else {
    html += '<div class="empty">暂无错题数据，先在右侧「录入错题」。</div>';
  }

  // 薄弱点
  html += '<div class="section-title">薄弱点 TOP10</div>';
  if (weakPoints.length) {
    html += '<table><thead><tr><th>知识点</th><th>错题数</th></tr></thead><tbody>' +
      weakPoints.map(w => `<tr><td>${esc(w.knowledge_point)}</td><td>${w.count}</td></tr>`).join('') +
      '</tbody></table>';
  } else {
    html += '<div class="empty">暂无薄弱点数据。</div>';
  }

  // 成绩分布
  html += '<div class="section-title">成绩分布（按科目）</div>';
  if (scoreDist.length) {
    html += '<table><thead><tr><th>科目</th><th>录入次数</th><th>平均分</th><th>平均得分率</th></tr></thead><tbody>' +
      scoreDist.map(s => `<tr><td>${esc(s.subject)}</td><td>${s.count}</td><td>${s.avg_score}</td><td>${s.avg_rate}%</td></tr>`).join('') +
      '</tbody></table>';
  } else {
    html += '<div class="empty">暂无成绩数据，先在右侧「录入成绩」。</div>';
  }

  box.innerHTML = html;
}

// ---------------- 启动 ----------------

document.addEventListener('DOMContentLoaded', init);
