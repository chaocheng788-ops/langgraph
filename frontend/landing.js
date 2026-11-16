const $ = (s) => document.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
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

/* ---------------------------------------------- 粒子网络背景 */
function initNetwork() {
  const cv = $('#net');
  const ctx = cv.getContext('2d');
  let W = 0, H = 0, pts = [];
  const mouse = { x: -1000, y: -1000 };

  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth; H = window.innerHeight;
    cv.width = W * dpr; cv.height = H * dpr;
    cv.style.width = W + 'px'; cv.style.height = H + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const n = Math.min(72, Math.max(28, Math.floor(W * H / 19000)));
    pts = Array.from({ length: n }, () => ({
      x: Math.random() * W, y: Math.random() * H,
      vx: (Math.random() - .5) * .34, vy: (Math.random() - .5) * .34,
      r: 1 + Math.random() * 1.5,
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
        const a = pts[i], b = pts[j];
        const dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy;
        if (d2 < 16000) {
          ctx.strokeStyle = `rgba(107,77,240,${(1 - d2 / 16000) * .17})`;
          ctx.lineWidth = .7;
          ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        }
      }
    }
    for (const p of pts) {
      const near = Math.hypot(p.x - mouse.x, p.y - mouse.y) < 150;
      ctx.fillStyle = near ? 'rgba(18,182,200,.8)' : 'rgba(107,77,240,.34)';
      ctx.beginPath(); ctx.arc(p.x, p.y, p.r + (near ? 1.3 : 0), 0, Math.PI * 2); ctx.fill();
    }
    requestAnimationFrame(tick);
  }

  window.addEventListener('resize', resize);
  window.addEventListener('mousemove', (e) => { mouse.x = e.clientX; mouse.y = e.clientY; });
  resize(); tick();
}

/* ---------------------------------------------- 输入框 */
const PLACEHOLDERS = [
  '帮我做一份 Q3 经营分析报告，结论要标出处',
  '整理客户尽调材料，检查合规风险',
  '写一份投标方案，包含风险与报价依据',
  '汇总本周项目进展，给出下周行动建议',
];
function initPrompt() {
  let i = 0;
  setInterval(() => {
    if (document.activeElement !== $('#prompt-input')) {
      i = (i + 1) % PLACEHOLDERS.length;
      $('#prompt-input').placeholder = PLACEHOLDERS[i];
    }
  }, 3400);
  $$('.chip').forEach((c) => {
    c.onclick = () => {
      $('#prompt-input').value = c.dataset.q;
      $('#prompt-input').focus();
    };
  });
}

/* ---------------------------------------------- 编排演示 */
const DEMO_STEPS = [
  { state: '规划 Agent · 拆解需求', lines: [
    '正在梳理需求与可用岗位…',
    '已拆解为 5 个步骤：数据整理 → 财务核对 → 业务回顾 → 经营分析 → 文稿呈现',
  ] },
  { state: '生成 Agent · 分头产出', lines: [
    '按岗位挂载已注册的技能与工具…',
    '5 个岗位并行产出，每处结论标注来源，产出版本 v1',
  ] },
  { state: '评估 Agent · 独立验收', lines: [
    '独立验收：漏洞检测 / 合规审核 / 引用完整性…',
    '评估结论：pass，未发现未标注来源的断言',
  ] },
  { state: '质量守卫 · 三项校验', lines: [
    '格式校验 ✓　业务逻辑校验 ✓　风险合规校验 ✓',
    '全部通过 → 允许输出一份可签字交付物',
  ] },
];

async function typeLines(lines) {
  const el = $('#typing');
  el.textContent = '';
  for (const line of lines) {
    for (let i = 0; i < line.length; i++) {
      el.textContent += line[i];
      await sleep(11);
    }
    el.textContent += '\n';
    await sleep(230);
  }
}

function resetDemo() {
  $$('.dnode').forEach((n) => n.classList.remove('on'));
  $$('.wire').forEach((w) => w.classList.remove('on'));
  $('#typing').textContent = '';
  $('#demo-cta').classList.add('hidden');
  $('#demo-state').textContent = '等待启动';
}

async function playDemo() {
  resetDemo();
  for (let i = 0; i < DEMO_STEPS.length; i++) {
    $$('.dnode')[i].classList.add('on');
    if (i < 3) $$('.wire')[i].classList.add('on');
    $('#demo-state').textContent = DEMO_STEPS[i].state;
    await typeLines(DEMO_STEPS[i].lines);
    await sleep(180);
  }
}

async function runReal(requirement) {
  resetDemo();
  $('#demo-state').textContent = '真实编排执行中…';
  try {
    const task = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ title: requirement.slice(0, 28), requirement }),
    });
    $$('.dnode').forEach((n) => n.classList.add('on'));
    $$('.wire').forEach((w) => w.classList.add('on'));
    $('#demo-state').textContent = '执行完成 · ' + task.status;
    await typeLines([
      `任务 ${task.id} 已由三段式编排执行完毕`,
      `状态：${task.status}　重试计数：${task.retry_count}`,
      task.result
        ? `已生成 ${task.result.length} 字可验收交付物，可在工作台查看`
        : `未输出成果：${task.reject_reason}`,
    ]);
    $('#demo-cta-text').textContent = '这是真实运行的结果，任务、上下文与交付物已保存在你的组织空间。';
    $('#cta-signup').classList.add('hidden');
    $('#cta-workbench').classList.remove('hidden');
  } catch (e) {
    $('#demo-state').textContent = '执行失败';
    await typeLines(['执行失败：' + e.message]);
  }
  $('#demo-cta').classList.remove('hidden');
}

async function onTry() {
  const q = $('#prompt-input').value.trim() || PLACEHOLDERS[0];
  $('#demo').classList.remove('hidden');
  $('#demo').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  $('#try-btn').disabled = true;
  if (ACCOUNT) {
    await runReal(q);
  } else {
    await playDemo();
    $('#demo-state').textContent = '演示完成 · 尚未登录';
    $('#demo-cta-text').textContent =
      '刚才是一次模拟演示。注册后即可真实运行编排，并把任务、上下文与交付物留在你自己的组织空间里。';
    $('#cta-signup').classList.remove('hidden');
    $('#cta-workbench').classList.add('hidden');
    $('#demo-cta').classList.remove('hidden');
  }
  $('#try-btn').disabled = false;
}

/* ---------------------------------------------- 登录注册 */
let AUTH_MODE = 'login';

function openModal(mode) {
  $('#modal').classList.remove('hidden');
  setMode(mode || 'login');
  $('#auth-error').textContent = '';
}
function closeModal() { $('#modal').classList.add('hidden'); }

function setMode(mode) {
  AUTH_MODE = mode;
  $('#tab-login').classList.toggle('active', mode === 'login');
  $('#tab-register').classList.toggle('active', mode === 'register');
  $('#auth-ink').style.transform = mode === 'register' ? 'translateX(64px)' : 'translateX(0)';
  $('#name-label').classList.toggle('hidden', mode !== 'register');
  $('#auth-name').classList.toggle('hidden', mode !== 'register');
  $('#auth-submit').textContent = mode === 'register' ? '注册并登录' : '登录';
  $('#auth-error').textContent = '';
}

function updateNav() {
  const logged = !!ACCOUNT;
  $('#nav-login').classList.toggle('hidden', logged);
  $('#nav-signup').classList.toggle('hidden', logged);
  $('#nav-workbench').classList.toggle('hidden', !logged);
  $('#nav-logout').classList.toggle('hidden', !logged);
}

async function refreshAuth() {
  try {
    const r = await api('/api/auth/me');
    ACCOUNT = r.account;
  } catch (e) { ACCOUNT = null; }
  updateNav();
}

function initAuth() {
  $('#nav-login').onclick = () => openModal('login');
  $('#nav-signup').onclick = () => openModal('register');
  $('#cta-signup').onclick = () => openModal('register');
  $('#bottom-signup').onclick = () => openModal('register');
  $('#modal-close').onclick = closeModal;
  $('#modal').onclick = (e) => { if (e.target === $('#modal')) closeModal(); };
  $('#tab-login').onclick = () => setMode('login');
  $('#tab-register').onclick = () => setMode('register');
  $('#nav-logout').onclick = async () => {
    await api('/api/auth/logout', { method: 'POST' });
    ACCOUNT = null; updateNav();
  };
  $('#auth-form').onsubmit = async (e) => {
    e.preventDefault();
    const payload = {
      email: $('#auth-email').value.trim(),
      password: $('#auth-password').value,
      display_name: $('#auth-name').value.trim(),
    };
    $('#auth-submit').disabled = true;
    try {
      await api(AUTH_MODE === 'login' ? '/api/auth/login' : '/api/auth/register', {
        method: 'POST', body: JSON.stringify(payload),
      });
      await refreshAuth();
      closeModal();
      if (!$('#demo').classList.contains('hidden')) {
        $('#demo-cta-text').textContent = '已登录。再点一次「试试看」即可真实运行编排，或直接进入工作台。';
        $('#cta-signup').classList.add('hidden');
        $('#cta-workbench').classList.remove('hidden');
      }
    } catch (err) {
      $('#auth-error').textContent = err.message;
    } finally {
      $('#auth-submit').disabled = false;
    }
  };
}

/* ---------------------------------------------- 滚动动效 */
function initReveal() {
  const io = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      en.target.classList.add('in');
      $$('.stat b', en.target).forEach((b) => {
        if (b.dataset.done) return;
        b.dataset.done = '1';
        const target = Number(b.dataset.count || 0);
        const t0 = performance.now();
        const step = (t) => {
          const k = Math.min(1, (t - t0) / 1100);
          b.textContent = Math.round(target * (1 - Math.pow(1 - k, 3))) + (b.dataset.suffix || '');
          if (k < 1) requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      });
      io.unobserve(en.target);
    });
  }, { threshold: .18 });
  $$('.reveal').forEach((el) => io.observe(el));
  $$('.stat b').forEach((b) => { if (b.textContent.includes('%')) b.dataset.suffix = '%'; });
}

(async function init() {
  initNetwork();
  initPrompt();
  initAuth();
  initReveal();
  $('#try-btn').onclick = onTry;
  await refreshAuth();
})();
