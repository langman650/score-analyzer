/* WorkBuddy 机构工作台（ToB）—— 独立于家长端的单页。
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
    document.getElementById(v).classList.toggle('hidden', v !== name);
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
  document.getElementById('btn-add-mistake').addEventListener('click', addMistake);
  document.getElementById('btn-add-score').addEventListener('click', addScore);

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

async function addMistake() {
  const sid = document.getElementById('mk-student').value;
  if (!sid) { toast('请先选择学生', true); return; }
  const subject = document.getElementById('mk-subject').value.trim();
  if (!subject) { toast('科目不能为空', true); return; }
  try {
    await api('POST', `/api/classes/${state.classId}/students/${sid}/mistakes`, {
      subject,
      error_type: document.getElementById('mk-error').value,
      question_text: document.getElementById('mk-question').value.trim(),
      student_answer: document.getElementById('mk-answer').value.trim(),
      knowledge_point: document.getElementById('mk-point').value.trim(),
    });
    toast('错题已录入');
    document.getElementById('mk-question').value = '';
    document.getElementById('mk-answer').value = '';
    document.getElementById('mk-point').value = '';
    await loadClass();
  } catch (e) { toast(e.message, true); }
}

async function addScore() {
  const sid = document.getElementById('sc-student').value;
  if (!sid) { toast('请先选择学生', true); return; }
  const subject = document.getElementById('sc-subject').value.trim();
  if (!subject) { toast('科目不能为空', true); return; }
  const score = parseFloat(document.getElementById('sc-score').value);
  const full = parseFloat(document.getElementById('sc-full').value);
  if (isNaN(score) || isNaN(full)) { toast('分数必须是数字', true); return; }
  try {
    await api('POST', `/api/classes/${state.classId}/students/${sid}/scores`,
      { subject, score, full_score: full });
    toast('成绩已录入');
    document.getElementById('sc-subject').value = '';
    document.getElementById('sc-score').value = '';
    await loadClass();
  } catch (e) { toast(e.message, true); }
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
