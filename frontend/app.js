const $ = (s) => document.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    ...opts,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) { /* ignore */ }
    throw new Error(detail);
  }
  return res.json();
}

let ACCOUNT = null;
let BOOT = null;
let REG = null;
let TASKS = [];
let CURRENT_TASK = null;
let VIEW = 'task';
let PENDING_REQ = null;
let PENDING_ACTION = null;
let AUTH_MODE = 'login';
let EDIT_POSITION = null;
let CREATE_KIND = null;
let EDIT_ITEM = null;

const VIEWS = {
  task: ['派个任务', '一句话，虚拟组织帮你拆、做、验、交'],
  positions: ['岗位编制', '新增岗位、勾选已注册的技能与工具，编制就是能力的边界'],
  registry: ['工具与技能', '自定义工具（含编译器）与 Skill 标准规范录入，注册后即可挂到岗位'],
  memory: ['记忆与轨迹', '每一步模型看到了什么、谁做了什么，都可复盘、可交接'],
};

const DEFAULT_TOOL_SCHEMA = JSON.stringify({
  type: 'object',
  properties: { code: { type: 'string', description: '要校验的源码文本' } },
  required: ['code'],
}, null, 2);

function toast(msg, kind = '') {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast ' + kind;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add('hidden'), 3200);
}

/* ------------------------------------------------ 粒子背景 */
function initNetwork() {
  const cv = $('#net');
  const ctx = cv.getContext('2d');
  let W = 0, H = 0, pts = [];
  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth; H = window.innerHeight;
    cv.width = W * dpr; cv.height = H * dpr;
    cv.style.width = W + 'px'; cv.style.height = H + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    pts = Array.from({ length: Math.min(46, Math.max(20, Math.floor(W * H / 30000))) }, () => ({
      x: Math.random() * W, y: Math.random() * H,
      vx: (Math.random() - .5) * .26, vy: (Math.random() - .5) * .26,
    }));
  }
  function tick() {
    ctx.clearRect(0, 0, W, H);
    for (const p of pts) {
      p.x += p.vx; p.y += p.vy;
      if (p.x < 0 || p.x > W) p.vx *= -1;
      if (p.y < 0 || p.y > H) p.vy *= -1;
    }
    for (let i = 0; i < pts.length; i++) {
      for (let j = i + 1; j < pts.length; j++) {
        const dx = pts[i].x - pts[j].x, dy = pts[i].y - pts[j].y, d2 = dx * dx + dy * dy;
        if (d2 < 14000) {
          ctx.strokeStyle = `rgba(107,77,240,${(1 - d2 / 14000) * .11})`;
          ctx.lineWidth = .7;
          ctx.beginPath(); ctx.moveTo(pts[i].x, pts[i].y); ctx.lineTo(pts[j].x, pts[j].y); ctx.stroke();
        }
      }
    }
    for (const p of pts) {
      ctx.fillStyle = 'rgba(107,77,240,.22)';
      ctx.beginPath(); ctx.arc(p.x, p.y, 1.4, 0, Math.PI * 2); ctx.fill();
    }
    requestAnimationFrame(tick);
  }
  window.addEventListener('resize', resize);
  resize(); tick();
}

/* ------------------------------------------------ 登录态 */
function renderWho() {
  $('#who').textContent = ACCOUNT
    ? `${ACCOUNT.display_name || ACCOUNT.email} · 已登录`
    : '未登录 · 点「派给虚拟组织」即可登录';
  $('#logout').classList.toggle('hidden', !ACCOUNT);
}
async function refreshAuth() {
  try { ACCOUNT = (await api('/api/auth/me')).account; }
  catch (e) { ACCOUNT = null; }
  renderWho();
}
function requireLogin(action) {
  if (ACCOUNT) return true;
  PENDING_ACTION = action;
  openAuth('这项配置会写进公司的组织空间，登录后会自动接着保存。');
  return false;
}

/* ------------------------------------------------ 视图 / 数据 */
function switchView(view) {
  VIEW = view;
  Object.keys(VIEWS).forEach((v) => $('#view-' + v).classList.toggle('hidden', v !== view));
  $('#view-title').textContent = VIEWS[view][0];
  $('#view-sub').textContent = VIEWS[view][1];
  $$('.org-nav button').forEach((b) => b.classList.toggle('on', b.dataset.view === view));
  if (view === 'positions') renderPositions();
  if (view === 'registry') renderRegistry();
  if (view === 'memory') loadMemory();
  $('.main').scrollTo({ top: 0, behavior: 'smooth' });
}
async function loadRegistry() { REG = await api('/api/registry/meta'); }

/* ------------------------------------------------ 历史任务 */
function renderTaskList() {
  const q = $('#task-search').value.trim().toLowerCase();
  const rows = TASKS.filter((t) => !q || t.title.toLowerCase().includes(q) || t.requirement.toLowerCase().includes(q));
  const box = $('#task-list');
  if (!rows.length) {
    box.innerHTML = '<div class="mini" style="border:none;color:var(--muted)">还没有任务，点上面「新建任务」开始</div>';
    return;
  }
  box.innerHTML = rows.map((t) => `
    <button class="task-item ${CURRENT_TASK && CURRENT_TASK.id === t.id ? 'on' : ''}" data-id="${esc(t.id)}">
      <b><span class="tk ${esc(t.status)}"></span>${esc(t.title)}</b>
      <small>${esc(statusLabel(t.status))} · ${esc(t.created_at)}</small>
    </button>`).join('');
  $$('.task-item', box).forEach((el) => {
    el.onclick = () => { switchView('task'); showTask(el.dataset.id); };
  });
}
async function loadTasks() {
  TASKS = await api('/api/tasks');
  renderTaskList();
  const sel = $('#memory-task');
  const prev = sel.value;
  sel.innerHTML = TASKS.map((t) => `<option value="${esc(t.id)}">${esc(t.title)} · ${esc(t.id)}</option>`).join('');
  if (TASKS.some((t) => t.id === prev)) sel.value = prev;
}

/* ------------------------------------------------ 派任务 */
function resetProgress() {
  $$('.pnode').forEach((n) => n.classList.remove('on'));
  $$('.pwire').forEach((w) => w.classList.remove('on'));
  $('#prog-log').textContent = '';
  $('#prog-state').textContent = '准备中';
}
async function playProgress() {
  const steps = [
    ['规划 Agent · 拆解需求', '正在梳理需求、制定步骤并分派岗位…'],
    ['生成 Agent · 分头产出', '各岗位按已挂载技能与工具产出，结论逐条标注来源…'],
    ['评估 Agent · 独立验收', '独立验收成果、检测漏洞、审核合规…'],
    ['质量守卫 · 三项校验', '格式 / 业务逻辑 / 风险合规，全部通过才允许输出…'],
  ];
  const nodes = $$('.pnode'), wires = $$('.pwire');
  for (let i = 0; i < 4; i++) {
    nodes[i].classList.add('on');
    if (i < 3) wires[i].classList.add('on');
    $('#prog-state').textContent = steps[i][0];
    $('#prog-log').textContent += '› ' + steps[i][1] + '\n';
    await sleep(400);
  }
}
async function runTask(requirement) {
  if (SETUP_NEEDS && !GENERIC_TOASTED) {
    GENERIC_TOASTED = true;
    toast('通用模式：本次不做岗位分工，可随时一键启用示例组织');
  }
  $('#send').disabled = true;
  $('#progress').classList.remove('hidden');
  $('#result').classList.add('hidden');
  $('#clarify-box').classList.add('hidden');
  CLARIFY = null;
  $('#empty-hint').classList.add('hidden');
  $('#detail-box').classList.add('hidden');
  resetProgress();
  const anim = playProgress();
  const slowHint = setTimeout(() => {
    $('#prog-state').textContent = '模型生成中，可能需要 1–3 分钟…';
    $('#prog-log').textContent += '› 正在等待模型返回，请勿关闭页面…\n';
  }, 2500);
  let task;
  try {
    task = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ title: requirement.slice(0, 28), requirement }),
    });
  } catch (e) {
    clearTimeout(slowHint);
    await anim;
    $('#prog-state').textContent = '执行失败';
    $('#prog-log').textContent += '\n' + e.message;
    $('#send').disabled = false;
    if (e.message.includes('登录')) { PENDING_REQ = requirement; openAuth(); }
    return;
  }
  clearTimeout(slowHint);
  await anim;
  $('#prog-state').textContent = task.status === 'awaiting_clarification'
    ? '需要你补充信息' : '执行完成 · ' + statusLabel(task.status);
  await loadTasks();
  await showTask(task.id);
  $('#send').disabled = false;
}
function onSend() {
  const req = $('#req').value.trim();
  if (!req) { $('#req').focus(); $('#req').placeholder = '先写一句你想让虚拟组织做什么吧…'; return; }
  if (!ACCOUNT) { PENDING_REQ = req; openAuth(); return; }
  runTask(req);
}

/* ------------------------------------------------ 人机澄清表单 */
let CLARIFY = null;

function statusLabel(s) {
  return ({ awaiting_clarification: '待你澄清', running: '执行中', completed: '已完成',
            accepted: '已验收', rejected: '已驳回' })[s] || s;
}

function clarifyInput(q) {
  const cid = `cq-${q.id}`;
  if (q.type === 'single') {
    return `<select id="${cid}" class="clarify-input"><option value="">请选择…</option>` +
      (q.options || []).map((o) => `<option value="${esc(o)}">${esc(o)}</option>`).join('') +
      `</select>`;
  }
  if (q.type === 'multi' || q.type === 'scale') {
    const t = q.type === 'multi' ? 'checkbox' : 'radio';
    return `<div class="clarify-multi" data-qtype="${q.type}">` +
      (q.options || []).map((o) => `<label><input type="${t}" name="${esc(cid)}" value="${esc(o)}" /> ${esc(o)}</label>`).join('') +
      `</div>`;
  }
  return `<textarea id="${cid}" rows="3" class="clarify-input" ` +
    `placeholder="${esc(q.placeholder || '请描述一个具体场景…')}"></textarea>`;
}

function renderClarification(data, taskId) {
  CLARIFY = { data, taskId };
  const box = $('#clarify-box');
  if (!data.pending) { box.classList.add('hidden'); return; }
  box.classList.remove('hidden');
  const r = data.round || {};
  $('#clarify-raw').innerHTML = `<b>原始需求</b>${esc(r.requirement || '')}` +
    (r.input_kind === 'solution'
      ? `<div class="clarify-note">模型判断这是「方案」，正在溯源本质需求：${esc(r.inferred_need || '—')}</div>`
      : '');
  $('#clarify-questions').innerHTML = (data.questions || []).map((q) => `
    <div class="clarify-q" data-qid="${esc(q.id)}" data-qtype="${esc(q.type)}">
      <div class="clarify-qhead"><span class="clarify-qid">${esc(q.id)}</span>
        <b>${esc(q.question)}</b>${q.required ? '<span class="clarify-req">必答</span>' : ''}</div>
      ${q.why ? `<div class="clarify-why">${esc(q.why)}</div>` : ''}
      ${clarifyInput(q)}
      <div class="clarify-default">未填则默认：${esc(q.default_answer || '—')}</div>
    </div>`).join('');
  $('#clarify-msg').classList.add('hidden');
}

async function loadClarification(taskId) {
  return renderClarification(await api(`/api/tasks/${taskId}/clarifications`), taskId);
}

function collectClarificationAnswers() {
  return $$('.clarify-q').map((wrap) => {
    const qid = wrap.dataset.qid;
    const type = wrap.dataset.qtype;
    let val = '';
    if (type === 'multi' || type === 'scale') {
      val = $$('input:checked', wrap).map((i) => i.value).join('、');
    } else {
      const el = wrap.querySelector('.clarify-input');
      val = el ? String(el.value || '').trim() : '';
    }
    return { id: qid, answer: val };
  });
}

async function submitClarification(skip) {
  if (!CLARIFY) return;
  const btn = $('#clarify-submit');
  const msg = $('#clarify-msg');
  btn.disabled = true;
  msg.classList.remove('hidden');
  msg.textContent = skip ? '正在用默认值继续…' : '已提交，正在接着刚才那一轮继续编排（可能需要几分钟）…';
  try {
    const path = `/api/tasks/${CLARIFY.taskId}/clarifications` + (skip ? '/skip' : '');
    const body = skip ? {} : { answers: collectClarificationAnswers() };
    const task = await api(path, { method: 'POST', body: JSON.stringify(body) });
    await loadTasks();
    await showTask(task.id);
    toast(skip ? '已用默认值继续' : '澄清已提交，编排继续');
  } catch (e) {
    msg.textContent = '提交失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------ 结果与详情 */
async function showTask(taskId) {
  const [task, steps, evaluations, gates, agentData] = await Promise.all([
    api(`/api/tasks/${taskId}`),
    api(`/api/tasks/${taskId}/steps`),
    api(`/api/tasks/${taskId}/evaluations`),
    api(`/api/tasks/${taskId}/gates`),
    api(`/api/tasks/${taskId}/agents`),
  ]);
  const awaiting = task.status === 'awaiting_clarification';
  CURRENT_TASK = task;
  renderTaskList();
  $('#result').classList.remove('hidden');
  $('#followup').classList.toggle('hidden', awaiting);
  $('#followup-out').classList.add('hidden');
  $('#followup-out').innerHTML = '';
  $('#followup-input').value = '';
  $('#progress').classList.add('hidden');
  $('#empty-hint').classList.add('hidden');
  const badge = $('#result-badge');
  badge.textContent = statusLabel(task.status);
  badge.className = 'badge ' + (task.status === 'completed' || task.status === 'accepted' ? 'ok'
    : (task.status === 'rejected' ? 'bad' : (awaiting ? 'warn' : '')));
  $('#result-id').textContent = task.id;
  $('#deliverable').textContent = awaiting
    ? '（任务已暂停：需求分析岗的 Agent 自主发起了一组澄清问题，请在下方回答后继续；答案会接回刚才那一轮生成）'
    : (task.result || '（质量守卫未通过，未输出任何成果）');
  if (awaiting) await loadClarification(taskId);
  else { $('#clarify-box').classList.add('hidden'); CLARIFY = null; }
  $('#result-meta').textContent =
    `任务 ${task.id} ｜ 重试计数 ${task.retry_count}` +
    (task.reject_reason ? ` ｜ 驳回原因：${task.reject_reason}` : '');
  $('#accept').classList.toggle('hidden', task.status !== 'completed');
  $('#reject').classList.toggle('hidden', task.status !== 'completed');
  // 规划步骤按执行批次分组：同批同时开工，跨批按依赖排队
  const groups = {};
  steps.forEach((s) => {
    const k = Number(s.layer || s.seq);
    (groups[k] || (groups[k] = [])).push(s);
  });
  const layerKeys = Object.keys(groups).sort((a, b) => Number(a) - Number(b));
  $('#steps-list').innerHTML = layerKeys.map((k) => {
    const g = groups[k];
    const parallel = g.length > 1;
    const rows = g.map((s) => {
      const deps = Array.isArray(s.depends_on) ? s.depends_on : [];
      const wait = deps.length
        ? `<span class="pill">等待 步骤 ${deps.join('、')}</span>`
        : '<span class="pill ok">无需等待</span>';
      return `<div class="mini"><b>步骤 ${s.seq} · ${esc(s.title)} ${wait}</b>`
        + `<small>${esc(s.instruction)}</small></div>`;
    }).join('');
    return `<div class="layer-block"><div class="layer-head">第 ${k} 批`
      + `<span class="pill ${parallel ? 'ok' : ''}">${parallel ? `同时开工 · ${g.length} 个岗位` : '单独执行'}</span>`
      + `</div>${rows}</div>`;
  }).join('') || '<div class="mini">无步骤</div>';
  $('#eval-list').innerHTML = evaluations.map((e) =>
    `<div class="mini"><b>验收 ${esc(e.verdict)}<span class="pill ${e.verdict === 'pass' ? 'ok' : 'bad'}">${e.verdict}</span></b><small>${esc((e.findings || []).join('；') || '未发现问题')}</small></div>`
  ).join('') || '<div class="mini">无评估记录</div>';
  $('#gate-list').innerHTML = gates.map((g) =>
    `<div class="mini"><b>${esc(g.check_type)}<span class="pill ${g.passed ? 'ok' : 'bad'}">${g.passed ? '通过' : '不通过'}</span></b><small>${esc(g.detail)}</small></div>`
  ).join('') || '<div class="mini">无守卫记录</div>';
  const runs = agentData.runs || [];
  const hans = agentData.handoffs || [];
  $('#agent-list').innerHTML = (agentData.mode === 'multi' && runs.length)
    ? `<div class="mini"><b>模式：独立 Agent（supervisor 派发）</b><small>共 ${runs.length} 个岗位 Agent，各自持有 system 与决策循环</small></div>`
      + runs.map((r) => {
        const h = hans.find((x) => x.from_step === r.seq);
        const qs = (h && h.open_questions) || [];
        return `<div class="mini"><b>步骤 ${esc(r.seq)} · ${esc(r.position_name || '通用岗位')}`
          + `<span class="pill ${r.status === 'completed' ? 'ok' : 'bad'}">${esc(r.status)}</span></b>`
          + `<small>独立 system ${esc((r.system_prompt || '').length)} 字 · ${esc(r.iterations)} 轮决策 · `
          + `交接：${esc((h && h.summary) || r.summary || '—')}</small>`
          + (qs.length ? `<small>待确认：${esc(qs.join('；'))}</small>` : '')
          + `</div>`;
      }).join('')
    : '<div class="mini">legacy 模式：单 generator 节点，无独立 Agent 运行记录</div>';
}
async function decide(kind) {
  if (!CURRENT_TASK || !requireLogin(() => decide(kind))) return;
  try {
    await api(`/api/tasks/${CURRENT_TASK.id}/${kind}`, {
      method: 'POST', body: JSON.stringify({ note: '工作台操作' }),
    });
    await loadTasks();
    await showTask(CURRENT_TASK.id);
  } catch (e) { $('#result-meta').textContent = e.message; }
}

/* ------------------------------------------------ 第二轮对话 / 意图路由 */
let INTENTS = [];

async function loadIntents() {
  try {
    const d = await api('/api/intents');
    INTENTS = d.intents || [];
    $('#followup-intent').innerHTML = '<option value="">自动识别</option>'
      + INTENTS.map((i) => `<option value="${esc(i.id)}">${esc(i.label)}</option>`).join('');
  } catch (e) { /* 标签接口不可用时仍可自动识别 */ }
}

async function sendFollowup() {
  const text = ($('#followup-input').value || '').trim();
  if (!text) { toast('先写一句要说的话'); return; }
  if (!CURRENT_TASK || !requireLogin(() => sendFollowup())) return;
  const btn = $('#followup-send');
  const out = $('#followup-out');
  btn.disabled = true; btn.textContent = '识别中…';
  out.classList.remove('hidden');
  out.innerHTML = '正在识别意图…';
  try {
    const d = await api(`/api/conversations/${CURRENT_TASK.id}/messages`, {
      method: 'POST',
      body: JSON.stringify({
        message: text, ui_context: 'result_panel',
        intent_override: $('#followup-intent').value || '',
      }),
    });
    const dec = d.decision || {};
    const ctxN = (dec.envelope?.user_json?.conversation_history || []).length;
    const parts = [
      '<div>' +
      `<span class="f-badge">第 ${d.round} 轮 · ${esc(dec.intent_label || dec.intent || '')}</span>` +
      `<span class="f-badge">${esc(dec.intent || '')}</span>` +
      (ctxN ? `<span class="f-badge">已结合前 ${ctxN} 轮</span>` : '') +
      (dec.overridden ? '<span class="f-badge">人工修正</span>' : '') +
      (dec.fallback ? '<span class="f-badge f-warn">已安全降级</span>' : '') +
      '</div>',
      `<div>依据：${esc(dec.reason || '—')} ｜ 置信度 ${Number(dec.confidence || 0).toFixed(2)}</div>`,
    ];
    if ((dec.target_step_ids || []).length) {
      parts.push(`<div>目标步骤：${dec.target_step_ids.join('、')}</div>`);
    }
    if (d.status === 'answered') {
      parts.push(`<pre>${esc(d.reply.answer || '')}</pre>`);
      if (d.reply.cited) parts.push(`<div>依据摘录：${esc(d.reply.cited)}</div>`);
    } else {
      parts.push(`<div class="f-warn">${esc(d.hint || '未执行')}</div>`);
    }
    parts.push('<details><summary>查看结构化报文（system XML / user JSON / 模型原始返回）</summary><pre>'
      + esc(JSON.stringify(dec.envelope || {}, null, 2).slice(0, 6000)) + '</pre></details>');
    out.innerHTML = parts.join('');
    $('#followup-input').value = '';
  } catch (e) {
    out.innerHTML = `<div class="f-warn">请求失败：${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = '发送';
  }
}

/* ------------------------------------------------ 勾选芯片 */
const enabledTools = () => (REG?.tools || []).filter((t) => t.enabled && String(t.name || '').trim());
const enabledSkills = () => (REG?.skills || []).filter((s) => s.enabled && String(s.name || '').trim());
const checkedIds = (box) => $$('input[type="checkbox"]:checked', box).map((i) => i.value);

function renderChips(sel, items, selected, onChange, labelFn) {
  const box = $(sel);
  const list = items.filter((it) => String(it.name || '').trim());
  if (!list.length) {
    box.innerHTML = '<span class="chip empty">暂无可选项，先去「工具与技能」注册</span>';
    if (onChange) onChange([]);
    return;
  }
  box.innerHTML = list.map((it) => {
    const on = selected.includes(it.id);
    return `<label class="chip ${on ? 'on' : ''}"><input type="checkbox" value="${esc(it.id)}" ${on ? 'checked' : ''}>${esc(labelFn ? labelFn(it) : it.name)}</label>`;
  }).join('');
  $$('.chip', box).forEach((c) => {
    const cb = c.querySelector('input');
    if (!cb) return;
    cb.onchange = () => { c.classList.toggle('on', cb.checked); if (onChange) onChange(checkedIds(box)); };
  });
  if (onChange) onChange(checkedIds(box));
}

/* ------------------------------------------------ 岗位编制 */
function renderPositions() {
  const positions = REG?.positions || [];
  const skills = enabledSkills(), tools = enabledTools();
  const nameOf = (list, id) => (list.find((x) => x.id === id) || {}).name || id;
  const live = positions.filter((p) => p.enabled).length;
  const avg = positions.length
    ? (positions.reduce((n, p) => n + p.skill_ids.length + p.tool_ids.length, 0) / positions.length).toFixed(1)
    : '0';
  $('#pos-stats').innerHTML = [
    [live + ' / ' + positions.length, '在编岗位 / 总岗位'],
    [skills.length, '可挂载技能'],
    [tools.length, '可挂载工具'],
    [avg, '平均每岗位挂载能力'],
  ].map(([n, l]) => `<div class="stat"><b>${esc(n)}</b><small>${esc(l)}</small></div>`).join('');

  $('#position-list').innerHTML = positions.map((p) => `
    <div class="card ${p.enabled ? '' : 'pos-off'}">
      <h3>${esc(p.name)}<span class="pill ${p.dept_type === 'business' ? 'ok' : ''}">${p.dept_type === 'business' ? '业务' : '职能'}</span>${p.enabled ? '' : '<span class="pill bad">停用</span>'}</h3>
      <div class="mini"><b>职责</b><small>${esc(p.responsibility)}</small></div>
      <div class="mini"><b>交付物</b><small>${esc(p.deliverable)}</small></div>
      <div class="mini"><b>合格标准</b><small>${esc((p.acceptance_criteria || []).join(' / ') || '未填写')}</small></div>
      <div class="mini"><b>边界</b><small>${esc(p.boundary || '未填写')}</small></div>
      <div class="cap-lines">
        ${p.skill_ids.map((id) => `<span>技能 · ${esc(nameOf(REG.skills, id))}</span>`).join('')}
        ${p.tool_ids.map((id) => `<span class="t">工具 · ${esc(nameOf(REG.tools, id))}</span>`).join('')}
        ${(!p.skill_ids.length && !p.tool_ids.length) ? '<span>未挂载能力</span>' : ''}
      </div>
      <div class="card-actions">
        <button class="tiny-btn" data-edit-pos="${esc(p.id)}">编辑与勾选能力</button>
        <button class="tiny-btn ${p.enabled ? 'danger' : ''}" data-toggle-pos="${esc(p.id)}" data-en="${p.enabled ? 0 : 1}">${p.enabled ? '停用' : '启用'}</button>
      </div>
    </div>`).join('') || '<div class="card">暂无岗位，点「新增岗位」开始</div>';

  $$('[data-edit-pos]').forEach((b) => { b.onclick = () => openPosForm(b.dataset.editPos); });
  $$('[data-toggle-pos]').forEach((b) => {
    b.onclick = () => togglePosition(b.dataset.togglePos, b.dataset.en === '1');
  });
}

function openPosForm(id) {
  EDIT_POSITION = id || null;
  const p = id ? (REG.positions || []).find((x) => x.id === id) : null;
  $('#pos-title').textContent = p ? '编辑岗位 · ' + p.name : '新增岗位';
  $('#pos-name').value = p?.name || '';
  $('#pos-dept').value = p?.dept_type || 'functional';
  $('#pos-resp').value = p?.responsibility || '';
  $('#pos-deliver').value = p?.deliverable || '';
  $('#pos-boundary').value = p?.boundary || '';
  $('#pos-criteria').value = (p?.acceptance_criteria || []).join('\n');
  $('#pos-msg').textContent = '';
  renderChips('#pos-skills', enabledSkills(), p?.skill_ids || [],
    (ids) => { $('#pos-skill-count').textContent = '已选 ' + ids.length + ' 项'; });
  renderChips('#pos-tools', enabledTools(), p?.tool_ids || [],
    (ids) => { $('#pos-tool-count').textContent = '已选 ' + ids.length + ' 项'; });
  $('#pos-modal').classList.remove('hidden');
}
function closePosForm() { $('#pos-modal').classList.add('hidden'); }

function collectPosForm() {
  return {
    name: $('#pos-name').value.trim(),
    dept_type: $('#pos-dept').value,
    responsibility: $('#pos-resp').value.trim(),
    deliverable: $('#pos-deliver').value.trim(),
    boundary: $('#pos-boundary').value.trim(),
    acceptance_criteria: $('#pos-criteria').value.split('\n').map((s) => s.trim()).filter(Boolean),
    skill_ids: checkedIds($('#pos-skills')),
    tool_ids: checkedIds($('#pos-tools')),
  };
}
async function savePosition() {
  if (!requireLogin(savePosition)) return;
  const payload = collectPosForm();
  if (!payload.name) { $('#pos-msg').textContent = '岗位名称不能为空'; return; }
  try {
    const url = EDIT_POSITION ? `/api/positions/${EDIT_POSITION}` : '/api/positions';
    await api(url, { method: EDIT_POSITION ? 'PUT' : 'POST', body: JSON.stringify(payload) });
    await loadRegistry();
    closePosForm();
    renderPositions();
    toast(EDIT_POSITION ? '岗位已更新，能力挂载已生效' : '新岗位已加入编制', 'ok');
  } catch (e) { $('#pos-msg').textContent = '保存失败：' + e.message; }
}
async function togglePosition(id, enabled) {
  if (!requireLogin(() => togglePosition(id, enabled))) return;
  try {
    await api(`/api/positions/${id}`, { method: 'PATCH', body: JSON.stringify({ enabled }) });
    await loadRegistry(); renderPositions();
    toast(enabled ? '岗位已启用' : '岗位已停用', 'ok');
  } catch (e) { toast('操作失败：' + e.message, 'bad'); }
}

/* ------------------------------------------------ 工具与技能 */
/* ------------------------------------------------ 创建类型二选一 */
function setCreateKind(kind) {
  CREATE_KIND = kind;
  $('#create-picker').classList.add('hidden');
  $('#create-area').classList.remove('hidden');
  $('#form-tool').classList.toggle('hidden', kind !== 'tool');
  $('#form-skill').classList.toggle('hidden', kind !== 'skill');
  $$('#create-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.kind === kind));
  $('#create-kind-hint').textContent = kind === 'tool'
    ? '工具 = 一个可被调用的能力，注册后可在岗位编制里勾选'
    : '技能 = 按 SKILL.md 规范写清怎么做，并勾选允许调用的工具';
  if (VIEW === 'registry') $('#create-area').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  setTimeout(() => {
    const el = $(kind === 'tool' ? '#tool-name' : '#skill-name');
    if (el) el.focus();
  }, 80);
}
function _resetCreateForms() {
  $('#form-tool').classList.add('hidden');
  $('#form-skill').classList.add('hidden');
  $$('#create-tabs button').forEach((b) => b.classList.remove('on'));
}
function resetEditState() {
  EDIT_ITEM = null;
  $('#tool-btn').textContent = '注册自定义工具';
  $('#skill-btn').textContent = '按规范录入技能';
  $('#create-cancel-edit').classList.add('hidden');
}
function clearCreateForms() {
  ['#tool-name', '#tool-desc', '#tool-invocation', '#tool-language',
   '#skill-name', '#skill-desc', '#skill-scenario', '#skill-inputs',
   '#skill-outputs', '#skill-prompt', '#skill-acceptance', '#skill-paste',
   '#tool-test-code'].forEach((s) => { $(s).value = ''; });
  $('#tool-schema').value = DEFAULT_TOOL_SCHEMA;
  $('#tool-timeout').value = 8;
  $('#tool-type').value = 'builtin';
  onToolTypeChange();
  $('#tool-test-out').textContent = '（尚未运行）';
  $('#tool-test-out').className = 'out';
  $('#skill-version').value = '1.0';
  $('#tool-msg').textContent = '';
  $('#skill-msg').textContent = '';
  renderChips('#skill-tools', enabledTools(), [], updateSkillPreview);
  updateSkillPreview();
}
function openCreatePicker() {
  CREATE_KIND = null;
  resetEditState();
  clearCreateForms();
  $('#create-area').classList.add('hidden');
  _resetCreateForms();
  $('#create-picker').classList.remove('hidden');
  if (VIEW === 'registry') $('#create-picker').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}
function closeCreate() {
  CREATE_KIND = null;
  resetEditState();
  $('#create-area').classList.add('hidden');
  $('#create-picker').classList.add('hidden');
  _resetCreateForms();
}
function selectCreateKind(kind) {
  if (EDIT_ITEM) { resetEditState(); clearCreateForms(); }
  setCreateKind(kind);
}
function cancelEdit() {
  resetEditState();
  clearCreateForms();
  openCreatePicker();
  toast('已取消编辑');
}
function openEdit(kind, id) {
  const item = (kind === 'tool' ? (REG.tools || []) : (REG.skills || [])).find((x) => x.id === id);
  if (!item) { toast('找不到这条记录', 'bad'); return; }
  resetEditState();
  setCreateKind(kind);
  if (kind === 'tool') {
    $('#tool-name').value = item.name || '';
    $('#tool-desc').value = item.description || '';
    $('#tool-type').value = item.handler_type || 'builtin';
    onToolTypeChange();
    $('#tool-handler').value = item.handler_ref || '';
    $('#tool-schema').value = JSON.stringify(item.schema_json || {}, null, 2);
    const c = item.config || {};
    $('#tool-invocation').value = c.invocation || '';
    $('#tool-language').value = c.language || '';
    $('#tool-timeout').value = c.timeout || 8;
    $('#tool-test-out').textContent = '（尚未运行）';
    $('#tool-test-out').className = 'out';
  } else {
    const sp = item.spec || {};
    $('#skill-name').value = item.name || '';
    $('#skill-version').value = sp.version || '1.0';
    $('#skill-desc').value = item.description || sp.description || '';
    $('#skill-scenario').value = sp.scenario || '';
    $('#skill-inputs').value = sp.inputs || '';
    $('#skill-outputs').value = sp.outputs || '';
    $('#skill-prompt').value = item.prompt_template || sp.instructions || '';
    $('#skill-acceptance').value = sp.acceptance || '';
    $('#skill-paste').value = '';
    renderChips('#skill-tools', enabledTools(), item.tool_ids || [], updateSkillPreview);
    updateSkillPreview();
  }
  EDIT_ITEM = { kind, id };
  if (kind === 'tool') $('#tool-btn').textContent = '保存修改';
  else $('#skill-btn').textContent = '保存修改';
  $('#create-cancel-edit').classList.remove('hidden');
  $('#create-kind-hint').textContent =
    `正在编辑「${String(item.name || '').trim() || '未命名'}」，保存后立刻生效`;
  toast('已载入这条记录，改完点「保存修改」');
}

function onToolTypeChange(keepHandler = false) {
  if (!REG) return;
  const type = $('#tool-type').value;
  const cat = REG.handler_catalog[type];
  if (!cat) return;
  const prev = keepHandler ? $('#tool-handler').value : null;
  $('#tool-handler').innerHTML = Object.entries(cat.handlers)
    .map(([k, v]) => `<option value="${esc(k)}">${esc(k)} — ${esc(v)}</option>`).join('');
  if (prev && cat.handlers[prev]) $('#tool-handler').value = prev;
  $('#tool-hint').textContent = cat.hint;
}

function skillSpec() {
  return {
    name: $('#skill-name').value.trim(),
    description: $('#skill-desc').value.trim(),
    version: $('#skill-version').value.trim() || '1.0',
    scenario: $('#skill-scenario').value.trim(),
    inputs: $('#skill-inputs').value.trim(),
    outputs: $('#skill-outputs').value.trim(),
    instructions: $('#skill-prompt').value.trim(),
    acceptance: $('#skill-acceptance').value.trim(),
    allowed_tools: checkedIds($('#skill-tools')),
  };
}
function skillMd(spec) {
  const lines = ['---'];
  ['name', 'description', 'version', 'scenario', 'inputs', 'outputs'].forEach((k) => {
    if (spec[k]) lines.push(`${k}: ${spec[k]}`);
  });
  const names = spec.allowed_tools
    .map((id) => ((REG.tools || []).find((t) => t.id === id) || {}).name)
    .filter(Boolean);
  if (names.length) lines.push('allowed-tools: ' + names.join(', '));
  lines.push('---');
  if (spec.instructions) lines.push('', spec.instructions);
  if (spec.acceptance) lines.push('', '# 验收标准', spec.acceptance);
  return lines.join('\n') + '\n';
}
function updateSkillPreview() { $('#skill-preview').textContent = skillMd(skillSpec()); }

function parseSkillMd() {
  const raw = $('#skill-paste').value.trim();
  if (!raw) { toast('先把 SKILL.md 内容粘贴进来', 'bad'); return; }
  const fm = {};
  let body = raw;
  const m = raw.match(/^---\s*\n([\s\S]*?)\n---\s*\n?([\s\S]*)$/);
  if (m) {
    m[1].split('\n').forEach((line) => {
      const i = line.indexOf(':');
      if (i > 0) fm[line.slice(0, i).trim().toLowerCase()] = line.slice(i + 1).trim();
    });
    body = m[2];
  }
  let acceptance = fm['acceptance'] || '';
  const acc = body.match(/#\s*验收标准\s*\n([\s\S]*)$/);
  if (acc) { acceptance = acc[1].trim(); body = body.slice(0, acc.index).trim(); }
  const instructions = (body || fm['instructions'] || '').replace(/^#\s*执行指令\s*\n/, '').trim();
  $('#skill-name').value = fm['name'] || '';
  $('#skill-version').value = fm['version'] || '1.0';
  $('#skill-desc').value = fm['description'] || '';
  $('#skill-scenario').value = fm['scenario'] || '';
  $('#skill-inputs').value = fm['inputs'] || '';
  $('#skill-outputs').value = fm['outputs'] || '';
  $('#skill-prompt').value = instructions;
  $('#skill-acceptance').value = acceptance;
  const allowed = (fm['allowed-tools'] || fm['allowed_tools'] || '')
    .split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
  const ids = (REG.tools || []).filter((t) => allowed.includes(t.name) || allowed.includes(t.id)).map((t) => t.id);
  renderChips('#skill-tools', enabledTools(), ids, updateSkillPreview);
  updateSkillPreview();
  toast('已解析到表单，检查后点「按规范录入技能」', 'ok');
}

async function renderRegistry() {
  if (!REG) await loadRegistry();
  const typeSel = $('#tool-type');
  if (!typeSel.options.length) {
    typeSel.innerHTML = Object.entries(REG.handler_catalog)
      .map(([k, v]) => `<option value="${esc(k)}">${esc(v.label)}</option>`).join('');
  }
  if (!$('#tool-schema').value) $('#tool-schema').value = DEFAULT_TOOL_SCHEMA;
  onToolTypeChange(true);
  renderChips('#skill-tools', enabledTools(), checkedIds($('#skill-tools')), updateSkillPreview);
  updateSkillPreview();

  $('#tool-count').textContent = REG.tools.length + ' 项';
  $('#skill-count').textContent = REG.skills.length + ' 项';
  const isEditing = (kind, id) => EDIT_ITEM && EDIT_ITEM.kind === kind && EDIT_ITEM.id === id;
  $('#tool-list').innerHTML = REG.tools.map((t) => `
    <div class="mini${isEditing('tool', t.id) ? ' editing' : ''}">
      <b>${esc(String(t.name || '').trim() || '（未命名）')}<span class="pill ${t.enabled ? 'ok' : 'bad'}">${t.enabled ? '启用' : '停用'}</span></b>
      <small>${esc(t.description || '（无说明）')}</small>
      <small>${esc(t.handler_type)} / ${esc(t.handler_ref || '—')} · ${t.created_by === 'user' ? '用户注册' : '内置'}</small>
      ${t.handler_type === 'compiler' ? `<small>语言 ${esc(t.config?.language || '—')} · 约定 ${esc(t.config?.invocation || '—')}</small>` : ''}
      <div class="card-actions">
        <button class="tiny-btn" data-edit-tool="${esc(t.id)}">编辑</button>
        <button class="tiny-btn ${t.enabled ? 'danger' : ''}" data-toggle-tool="${esc(t.id)}" data-en="${t.enabled ? 0 : 1}">${t.enabled ? '停用' : '启用'}</button>
      </div>
    </div>`).join('') || '<div class="mini">暂无工具</div>';
  $('#skill-list').innerHTML = REG.skills.map((s) => `
    <div class="mini${isEditing('skill', s.id) ? ' editing' : ''}">
      <b>${esc(String(s.name || '').trim() || '（未命名）')}<span class="pill ${s.enabled ? 'ok' : 'bad'}">${s.enabled ? '启用' : '停用'}</span></b>
      <small>${esc(s.description || '（无说明）')}</small>
      <small>v${esc(s.spec?.version || '1.0')} · 允许工具 ${(s.tool_ids || []).length} 个 · ${s.created_by === 'user' ? '用户注册' : '内置'}</small>
      <div class="card-actions">
        <button class="tiny-btn" data-edit-skill="${esc(s.id)}">编辑</button>
        <button class="tiny-btn ${s.enabled ? 'danger' : ''}" data-toggle-skill="${esc(s.id)}" data-en="${s.enabled ? 0 : 1}">${s.enabled ? '停用' : '启用'}</button>
      </div>
    </div>`).join('') || '<div class="mini">暂无技能</div>';

  $$('[data-edit-tool]').forEach((b) => {
    b.onclick = () => openEdit('tool', b.dataset.editTool);
  });
  $$('[data-edit-skill]').forEach((b) => {
    b.onclick = () => openEdit('skill', b.dataset.editSkill);
  });
  $$('[data-toggle-tool]').forEach((b) => {
    b.onclick = () => toggleRegistryItem('tools', b.dataset.toggleTool, b.dataset.en === '1');
  });
  $$('[data-toggle-skill]').forEach((b) => {
    b.onclick = () => toggleRegistryItem('skills', b.dataset.toggleSkill, b.dataset.en === '1');
  });
}

async function toggleRegistryItem(kind, id, enabled) {
  if (!requireLogin(() => toggleRegistryItem(kind, id, enabled))) return;
  try {
    await api(`/api/${kind}/${id}`, { method: 'PATCH', body: JSON.stringify({ enabled }) });
    await loadRegistry(); await renderRegistry();
    toast(enabled ? '已启用，可在岗位编制里勾选' : '已停用', 'ok');
  } catch (e) { toast('操作失败：' + e.message, 'bad'); }
}

async function testTool() {
  if (!requireLogin(testTool)) return;
  const out = $('#tool-test-out');
  let config = { timeout: Number($('#tool-timeout').value || 8) };
  try {
    const res = await api('/api/tools/test', {
      method: 'POST',
      body: JSON.stringify({
        handler_type: $('#tool-type').value,
        handler_ref: $('#tool-handler').value,
        config,
        code: $('#tool-test-code').value,
      }),
    });
    out.textContent = res.output || '（无输出）';
    out.className = 'out ' + (res.ok ? 'ok' : 'bad');
  } catch (e) {
    out.textContent = '试运行失败：' + e.message;
    out.className = 'out bad';
  }
}

async function submitTool() {
  if (!requireLogin(submitTool)) return;
  let schema;
  try { schema = JSON.parse($('#tool-schema').value || '{}'); }
  catch (e) { $('#tool-msg').textContent = '参数规范不是合法 JSON：' + e.message; return; }
  const payload = {
    name: $('#tool-name').value.trim(),
    description: $('#tool-desc').value.trim(),
    schema_json: schema,
    handler_type: $('#tool-type').value,
    handler_ref: $('#tool-handler').value,
    config: {
      invocation: $('#tool-invocation').value.trim(),
      language: $('#tool-language').value.trim(),
      timeout: Number($('#tool-timeout').value || 8),
    },
  };
  const editing = EDIT_ITEM && EDIT_ITEM.kind === 'tool';
  try {
    await api(editing ? `/api/tools/${EDIT_ITEM.id}` : '/api/tools',
      { method: editing ? 'PUT' : 'POST', body: JSON.stringify(payload) });
    $('#tool-msg').textContent = '';
    resetEditState();
    clearCreateForms();
    await loadRegistry(); await renderRegistry();
    toast(editing ? '工具已更新，岗位编制里立即生效' : '自定义工具已注册，去岗位编制里勾选吧', 'ok');
  } catch (e) { $('#tool-msg').textContent = (editing ? '保存失败：' : '注册失败：') + e.message; }
}

async function submitSkill() {
  if (!requireLogin(submitSkill)) return;
  const spec = skillSpec();
  if (!spec.name || !spec.description || !spec.instructions) {
    $('#skill-msg').textContent = '按规范，名称 / description / 执行指令 都是必填';
    return;
  }
  const payload = {
    name: spec.name,
    description: spec.description,
    prompt_template: spec.instructions,
    tool_ids: spec.allowed_tools,
    spec,
  };
  const editing = EDIT_ITEM && EDIT_ITEM.kind === 'skill';
  try {
    await api(editing ? `/api/skills/${EDIT_ITEM.id}` : '/api/skills',
      { method: editing ? 'PUT' : 'POST', body: JSON.stringify(payload) });
    $('#skill-msg').textContent = '';
    resetEditState();
    clearCreateForms();
    await loadRegistry(); await renderRegistry();
    toast(editing ? '技能已更新，岗位编制里立即生效' : '技能已按标准规范录入', 'ok');
  } catch (e) { $('#skill-msg').textContent = (editing ? '保存失败：' : '录入失败：') + e.message; }
}

/* ------------------------------------------------ 记忆 */
async function loadMemory() {
  const id = $('#memory-task').value;
  if (!id) return;
  const [events, trace] = await Promise.all([
    api(`/api/tasks/${id}/context`), api(`/api/tasks/${id}/trace`),
  ]);
  $('#context-list').innerHTML = events.map((e) =>
    `<div class="mini"><b>[${esc(e.event_type)}] ${esc(e.source)}</b><small>${esc(e.content)}</small></div>`
  ).join('') || '<div class="mini">暂无事件</div>';
  $('#trace-list').innerHTML = trace.map((e) =>
    `<div class="mini"><b>${esc(e.source)}</b><small>${esc(e.created_at)} · ${esc(e.content)}</small></div>`
  ).join('') || '<div class="mini">暂无轨迹</div>';
}

/* ------------------------------------------------ 登录模态 */
function openAuth(hint) {
  $('#modal').classList.remove('hidden');
  setAuthMode('login');
  $('#modal-hint').textContent = hint || '你刚才输入的需求已经记下，登录完会自动派出去。';
  $('#auth-error').textContent = '';
}
function setAuthMode(mode) {
  AUTH_MODE = mode;
  $('#tab-login').classList.toggle('active', mode === 'login');
  $('#tab-register').classList.toggle('active', mode === 'register');
  $('#auth-ink').style.transform = mode === 'register' ? 'translateX(64px)' : 'translateX(0)';
  $('#name-label').classList.toggle('hidden', mode !== 'register');
  $('#auth-name').classList.toggle('hidden', mode !== 'register');
  $('#auth-submit').textContent = mode === 'register' ? '注册并继续' : '登录并继续';
  $('#auth-error').textContent = '';
}

/* ------------------------------------------------ 新用户引导 / 空态 */
const GUIDE_KEY = 'vo_guide_v1_done';
const GUIDE_STEPS = [
  {
    tag: '第 1 步 · 认识它',
    title: '这里是一支随叫随到的虚拟组织',
    body: '你只要说一句要做什么，系统会自动拆开、分给不同岗位、收齐结果，交给你一份能验收的东西。',
  },
  {
    tag: '第 2 步 · 派任务',
    title: '从上面那句话开始',
    body: '不用先配置任何东西。输入框写清要什么，点「派给虚拟组织」就能看到规划、生成、评估、质量守卫依次跑起来。',
    primary: { label: '给我填个例子 →', action: 'example' },
  },
  {
    tag: '第 3 步 · 岗位编制',
    title: '岗位决定「谁来做」',
    body: '每个岗位写清职责、交付物和合格标准，并勾选它能用的技能与工具。系统按这份编制拆活，不用你安排谁干什么。',
    primary: { label: '去看岗位编制 →', action: 'positions' },
  },
  {
    tag: '第 4 步 · 工具与技能',
    title: '能力决定「能做什么」',
    body: '工具是可调用的能力（含自定义编译器），技能按标准规范写清怎么做。注册后挂到岗位上，岗位才用得上。',
    primary: { label: '去看工具与技能 →', action: 'registry' },
  },
];
let GUIDE_STEP = 0;
let SETUP_NEEDS = false;
let GENERIC_TOASTED = false;

function guideDone() { try { return localStorage.getItem(GUIDE_KEY) === '1'; } catch (e) { return false; } }
function markGuideDone() { try { localStorage.setItem(GUIDE_KEY, '1'); } catch (e) { /* 隐私模式忽略 */ } }
function openGuide() {
  GUIDE_STEP = 0;
  $('#guide').classList.remove('hidden');
  renderGuide();
}
function closeGuide(markDone) {
  $('#guide').classList.add('hidden');
  $('#composer').classList.remove('guide-focus');
  if (markDone) markGuideDone();
}
function renderGuide() {
  const s = GUIDE_STEPS[GUIDE_STEP];
  $('#guide-tag').textContent = s.tag;
  $('#guide-title').textContent = s.title;
  $('#guide-body').textContent = s.body;
  $('#guide-dots').innerHTML = GUIDE_STEPS.map((_, i) =>
    `<span class="guide-dot ${i === GUIDE_STEP ? 'on' : ''}"></span>`).join('');
  $('#guide-prev').disabled = GUIDE_STEP === 0;
  $('#guide-next').textContent = GUIDE_STEP === GUIDE_STEPS.length - 1 ? '完成引导' : '下一步';
  const p = $('#guide-primary');
  p.classList.toggle('hidden', !s.primary);
  if (s.primary) p.textContent = s.primary.label;
  $('#composer').classList.toggle('guide-focus', GUIDE_STEP === 1);
}
function nextGuide() {
  if (GUIDE_STEP >= GUIDE_STEPS.length - 1) { closeGuide(true); toast('引导完成，随时可以派第一个任务', 'ok'); return; }
  GUIDE_STEP += 1; renderGuide();
}
function prevGuide() { if (GUIDE_STEP > 0) { GUIDE_STEP -= 1; renderGuide(); } }
function guidePrimary() {
  const action = (GUIDE_STEPS[GUIDE_STEP].primary || {}).action;
  if (action === 'example') {
    $('#req').value = '帮我做一份 Q3 经营分析报告，结论要标出处';
    $('#req').focus();
    toast('例子已填好，点「派给虚拟组织」就能跑', 'ok');
  } else if (action === 'positions') { switchView('positions'); closeGuide(true); }
  else if (action === 'registry') { switchView('registry'); closeGuide(true); }
}
async function checkSetup() {
  try {
    const s = await api('/api/onboarding/status');
    SETUP_NEEDS = !!s.needs_setup;
    $('#setup-hint').classList.toggle('hidden', !SETUP_NEEDS);
  } catch (e) { SETUP_NEEDS = false; }
}
async function restoreDefaults() {
  if (!requireLogin(restoreDefaults)) return;
  try {
    await api('/api/onboarding/restore-defaults', { method: 'POST' });
    await loadRegistry();
    await checkSetup();
    if (VIEW === 'positions') renderPositions();
    if (VIEW === 'registry') await renderRegistry();
    toast('示例组织已启用：5 个岗位、10 项技能、6 个工具', 'ok');
  } catch (e) { toast('启用失败：' + e.message, 'bad'); }
}

/* ------------------------------------------------ 事件绑定 */
function bind() {
  $('#org-nav').onclick = (e) => {
    const btn = e.target.closest('button[data-view]');
    if (btn) switchView(btn.dataset.view);
  };
  $('#new-task').onclick = () => {
    switchView('task');
    CURRENT_TASK = null; renderTaskList();
    $('#req').value = '';
    $('#result').classList.add('hidden');
    $('#followup').classList.add('hidden');
    $('#clarify-box').classList.add('hidden');
    $('#progress').classList.add('hidden');
    $('#empty-hint').classList.remove('hidden');
    $('#req').focus();
  };
  $('#task-search').oninput = renderTaskList;
  $$('.ex').forEach((b) => { b.onclick = () => { $('#req').value = b.dataset.q; $('#req').focus(); }; });
  $('#send').onclick = onSend;
  $('#followup-send').onclick = sendFollowup;
  $('#clarify-submit').onclick = () => submitClarification(false);
  $('#clarify-skip').onclick = () => submitClarification(true);
  $('#followup-input').onkeydown = (e) => { if (e.key === 'Enter') sendFollowup(); };
  $('#req').onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) onSend(); };
  $('#accept').onclick = () => decide('accept');
  $('#reject').onclick = () => decide('reject');
  $('#detail-toggle').onclick = () => {
    const box = $('#detail-box');
    box.classList.toggle('hidden');
    $('#detail-toggle').textContent = box.classList.contains('hidden') ? '查看完整过程 ↓' : '收起完整过程 ↑';
  };

  // 岗位编制
  $('#pos-new').onclick = () => openPosForm(null);
  $('#pos-close').onclick = closePosForm;
  $('#pos-cancel').onclick = closePosForm;
  $('#pos-modal').onclick = (e) => { if (e.target === $('#pos-modal')) closePosForm(); };
  $('#pos-save').onclick = savePosition;

  // 工具与技能：先选创建类型，再展开对应表单
  $('#create-new').onclick = openCreatePicker;
  $('#pick-tool').onclick = () => selectCreateKind('tool');
  $('#pick-skill').onclick = () => selectCreateKind('skill');
  $('#create-close').onclick = closeCreate;
  $('#create-cancel-edit').onclick = cancelEdit;
  $('#create-tabs').onclick = (e) => {
    const btn = e.target.closest('button[data-kind]');
    if (btn) selectCreateKind(btn.dataset.kind);
  };
  $('#tool-type').onchange = () => onToolTypeChange();
  $('#tool-test-btn').onclick = testTool;
  $('#tool-btn').onclick = submitTool;
  $('#skill-parse-btn').onclick = parseSkillMd;
  $('#skill-btn').onclick = submitSkill;
  ['#skill-name', '#skill-desc', '#skill-version', '#skill-scenario', '#skill-inputs',
   '#skill-outputs', '#skill-prompt', '#skill-acceptance'].forEach((s) => {
    $(s).addEventListener('input', updateSkillPreview);
  });

  // 引导与空态
  $('#guide-open').onclick = () => openGuide();
  $('#guide-close').onclick = () => closeGuide(false);
  $('#guide-next').onclick = nextGuide;
  $('#guide-prev').onclick = prevGuide;
  $('#guide-skip').onclick = () => { closeGuide(true); toast('已跳过引导，右上角「新手指引」可随时重开'); };
  $('#guide-primary').onclick = guidePrimary;
  $('#setup-restore').onclick = restoreDefaults;
  $('#setup-config').onclick = () => switchView('positions');
  $('#setup-dismiss').onclick = () => $('#setup-hint').classList.add('hidden');
  $('#memory-task').onchange = loadMemory;
  $('#logout').onclick = async () => {
    await api('/api/auth/logout', { method: 'POST' });
    ACCOUNT = null; renderWho();
  };
  $('#modal-close').onclick = () => $('#modal').classList.add('hidden');
  $('#modal').onclick = (e) => { if (e.target === $('#modal')) $('#modal').classList.add('hidden'); };
  $('#tab-login').onclick = () => setAuthMode('login');
  $('#tab-register').onclick = () => setAuthMode('register');
  $('#auth-form').onsubmit = async (e) => {
    e.preventDefault();
    $('#auth-submit').disabled = true;
    try {
      await api(AUTH_MODE === 'login' ? '/api/auth/login' : '/api/auth/register', {
        method: 'POST', body: JSON.stringify({
          email: $('#auth-email').value.trim(),
          password: $('#auth-password').value,
          display_name: $('#auth-name').value.trim(),
        }),
      });
      await refreshAuth();
      $('#modal').classList.add('hidden');
      const req = PENDING_REQ; PENDING_REQ = null;
      const action = PENDING_ACTION; PENDING_ACTION = null;
      if (req) await runTask(req);
      else if (action) await action();
    } catch (err) {
      $('#auth-error').textContent = err.message;
    } finally {
      $('#auth-submit').disabled = false;
    }
  };
}

(async function init() {
  initNetwork();
  try {
    await api('/api/health');
    $('#head-status').innerHTML = '<span class="dot"></span>服务正常';
  } catch (e) {
    $('#head-status').textContent = '服务不可用：' + e.message;
    return;
  }
  await refreshAuth();
  BOOT = await api('/api/bootstrap');
  await loadRegistry();
  await loadIntents();
  await loadTasks();
  bind();
  switchView('task');
  await checkSetup();
  if (!guideDone()) setTimeout(() => openGuide(), 650);
})();
