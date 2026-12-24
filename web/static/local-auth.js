/* Local account gate. Application scripts start only after identity is resolved. */
(async () => {
  const nativeFetch = window.fetch.bind(window);
  const app = document.querySelector('.app');
  const gate = document.getElementById('account-gate');
  const message = document.getElementById('account-message');
  let current = null;
  let csrf = '';
  let booted = false;
  let generation = 0;
  let registering = false;
  let registrationEnabled = false;
  let locked = false;
  const requests = new Set();
  const rawSet = Storage.prototype.setItem;
  const channel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('sra-account') : null;
  const scripts = Array.from(document.querySelectorAll('script[data-account-script]'), tag => tag.src);
  // 独立的附加脚本（如 credits.js）没有 session cookie 之外的信息，
  // 需要一个读到当前 csrf 的通道；每次状态变化都同步一次，登出即清空。
  function syncCsrf() {
    window.SRA_CSRF = csrf;
    window.SRA_USER = current;
    window.dispatchEvent(new CustomEvent('sra-account-changed', {detail: current}));
  }
  function showLogin(text) {
    current = null; csrf = ''; generation++;
    syncCsrf();
    app.hidden = true; gate.hidden = false;
    // 退出登录时由设置面板写入一条提示（「已退出」/「请用另一个账号登录」），
    // 读一次就清掉：不清理的话下次因为会话过期回到登录页也会看到那条旧文案。
    let notice = '';
    try {
      notice = sessionStorage.getItem('sra.logout.notice') || '';
      if (notice) sessionStorage.removeItem('sra.logout.notice');
    } catch (_) { /* 隐私模式下忽略 */ }
    message.textContent = text || notice || '';
  }
  function notify() {
    if (channel) channel.postMessage({type:'changed'});
    else rawSet.call(localStorage, 'sra.account-event', String(Date.now()) + Math.random());
  }
  function expire() {
    if (locked) return;
    locked = true;
    showLogin('登录状态已变化，请重新登录。');
    for (const controller of requests) controller.abort();
    location.replace(homeUrl('expired'));
  }

  // 分享链接靠 ?sharecode= 授权，任何整页跳转都必须把它原样带上。
  // 之前登录成功后 replace('/') 把参数丢了，平台会判定"链接不完整"，
  // 于是刚登录成功就被弹到一个打不开的页面。
  function homeUrl(loginState) {
    const params = new URLSearchParams(location.search);
    params.delete('login');
    if (loginState) params.set('login', loginState);
    const query = params.toString();
    return '/' + (query ? '?' + query : '');
  }
  // 体积大、且只在渲染公式时才用到的脚本。它们不进首屏关键路径：
  // MathJax 的 tex-svg-full.js 有 2.2MB，是全部脚本里最大的一笔，
  // 但用户要看到一行公式，得先读到一条含公式的消息——通常已经在
  // 首屏渲染之后了。research-document.js 自己会检查
  // MathJax.startup 是否就绪，没就绪就报错而不是崩掉，所以延后是安全的。
  const DEFERRED = [/vendor\/mathjax\//];

  // 首屏必须先到的脚本。app.js（340KB）与 conversation-home.js（260KB）
  // 是真正把界面画出来的那两个，其余是它们的依赖模块或按需功能。
  // 分两级加载的原因：并行虽好，但 await 的是「最慢那个」——只要有一个
  // 冷门模块（比如 discovery.js）在慢网络上拖住，首屏就得跟着等。
  // 让这两个先到，界面就能先出来，剩下的在背后补齐。
  const FIRST_SCREEN = [
    /\/static\/app\.js$/, /\/static\/conversation-home\.js$/,
    /\/static\/local-auth\.js$/, /\/static\/conversation-home\.css$/,
  ];

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const tag = document.createElement('script');
      tag.src = src;
      tag.onload = resolve;
      // 单个脚本失败不该让整个应用起不来：以前一个 onerror 就 reject，
      // 外层 try/catch 把整次 boot 丢掉，页面永远停在「加载中…」。
      // 现在记一条警告继续往下走，缺哪个模块由它自己的调用点去暴露。
      tag.onerror = () => {
        console.warn('[boot] 脚本加载失败，已跳过：', src);
        resolve();
      };
      document.body.appendChild(tag);
    });
  }

  function bootStatus(text) {
    const node = document.getElementById('boot-status');
    if (node) node.textContent = text;
  }

  async function boot() {
    if (booted) return;
    booted = true;

    const deferred = scripts.filter(src => DEFERRED.some(re => re.test(src)));
    const critical = scripts.filter(src => !DEFERRED.some(re => re.test(src)));
    const first = critical.filter(src => FIRST_SCREEN.some(re => re.test(src)));
    const rest = critical.filter(src => !FIRST_SCREEN.some(re => re.test(src)));
    let done = 0;

    // 关键脚本并行加载。原来是 for + await 串行，20 个脚本一个接一个排队，
    // 总耗时是各脚本之和；并行之后是其中最大的那个，首屏能快一个数量级。
    // 这里不担心顺序：各模块都是先定义自己的 window.SRA_* 再被别人读取，
    // 互相之间没有同步依赖，真正的组装发生在 app.js / conversation-home.js
    // 的 init 里，那时全部脚本都已就绪。
    //
    // 分两批而不是一次 Promise.all：第一批是真正画界面的那两个（app.js、
    // conversation-home.js），它们到齐就能先渲染；第二批是各个功能模块，
    // 慢一点也只影响那些功能的入口，不挡首屏。两批都并行发起——
    // 不串行等待，否则第二批反而被推迟。
    const firstBatch = Promise.all(first.map(src => loadScript(src).then(() => {
      done += 1;
      bootStatus(`正在载入 ${done}/${critical.length}`);
    })));
    const restBatch = Promise.all(rest.map(src => loadScript(src).then(() => {
      done += 1;
      bootStatus(`正在载入 ${done}/${critical.length}`);
    })));

    // 先等第一批：界面能出来的那一刻就解除「加载中」。
    await firstBatch;
    bootStatus('');
    // 第二批继续在后台加载，不等它——它的失败已经由 loadScript 吞掉了，
    // 不会产生未处理的 rejection。
    restBatch.catch(() => {});

    // 大文件放到最后，不阻塞首屏。渲染公式时若还没到，
    // research-document.js 会提示「公式排版组件未加载」，不会静默出错。
    for (const src of deferred) loadScript(src);
  }
  function scopedStorage() {
    const proto = Storage.prototype;
    const get = proto.getItem, set = proto.setItem, remove = proto.removeItem;
    const scoped = key => current ? ((current.id === 'local' || current.id === 'public') ? String(key) : `sra.account.${current.id}:${String(key)}`) : null;
    proto.getItem = function(key) { const k = scoped(key); return k ? get.call(this, k) : null; };
    proto.setItem = function(key, value) { const k = scoped(key); if (k) set.call(this, k, value); };
    proto.removeItem = function(key) { const k = scoped(key); if (k) remove.call(this, k); };
  }
  scopedStorage();
  window.fetch = async (input, init={}) => {
    const url = new URL(input instanceof Request ? input.url : String(input), location.href);
    const method = (init.method || (input instanceof Request ? input.method : 'GET')).toUpperCase();
    const options = {...init};
    const protectedAPI = url.origin === location.origin && url.pathname.startsWith('/api/') && !url.pathname.startsWith('/api/auth/');
    if (protectedAPI && (!current || locked)) throw new DOMException('请重新登录', 'AbortError');
    const controller = new AbortController();
    requests.add(controller);
    const signal = init.signal || (input instanceof Request ? input.signal : undefined);
    options.signal = signal ? AbortSignal.any([signal,controller.signal]) : controller.signal;
    if (url.origin === location.origin && url.pathname.startsWith('/api/')) {
      options.headers = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
      if (csrf) options.headers.set('X-SRA-CSRF', csrf);
    }
    const captured = generation;
    try {
      const response = await nativeFetch(input, options);
      if (protectedAPI && captured !== generation) throw new DOMException('账号已切换', 'AbortError');
      if (protectedAPI && response.status === 401 && current) {
        expire();
        throw new DOMException('请重新登录', 'AbortError');
      }
      return response;
    } finally { requests.delete(controller); }
  };
  async function session() {
    try {
      const response = await nativeFetch('/api/auth/me', {cache:'no-store'});
      if (!response.ok) {
        const expired = location.search.includes('login=expired');
        showLogin(expired ? '登录已失效，请重新登录。原账号草稿保留在原账号下。'
          : response.status === 401 ? '' : '无法核对登录状态，请稍后刷新。');
        return;
      }
      const result = await response.json();
      if (result.mode === 'local' || result.mode === 'public') {
        const isPublic = result.mode === 'public';
        current = {id: isPublic ? 'public' : 'local'};
        syncCsrf();
        gate.hidden = true; app.hidden = false;
        document.getElementById('account-controls').hidden = false;
        document.getElementById('account-email').textContent = isPublic
          ? '公开演示 · 共享工作区' : '历史项目演示 · 无需登录';
        document.getElementById('account-logout').hidden = true;
        await boot(); return;
      }
      if (current && current.id !== result.user.id) location.reload();
      current = result.user; csrf = result.csrf_token; generation++;
      syncCsrf();
      gate.hidden = true; app.hidden = false;
      const account = document.getElementById('account-controls');
      account.hidden = false;
      document.getElementById('account-email').textContent = result.user.email
        + (result.user.email_verified ? '' : ' · 邮箱未验证');
      // 管理入口只对管理员显示。真正能不能进由服务端每个接口再判定一次，
      // 这里隐藏只是别让普通用户看到一个点不动的链接。
      const adminEntry = document.getElementById('admin-entry');
      if (adminEntry) adminEntry.hidden = !result.user.is_admin;
      await boot();
    } catch (_) { showLogin('无法核对登录状态，请稍后刷新。'); }
  }
  function passwordVisibility(button, visible) {
    document.getElementById(button.dataset.passwordToggle).type = visible ? 'text' : 'password';
    const label = (visible ? '隐藏' : '显示') + button.dataset.passwordName;
    button.setAttribute('aria-pressed', String(visible));
    button.setAttribute('aria-label', label);
    button.title = label;
  }
  function hidePasswords() {
    document.querySelectorAll('[data-password-toggle]').forEach(button=>passwordVisibility(button,false));
  }
  document.querySelectorAll('[data-password-toggle]').forEach(button=>{
    button.addEventListener('click',()=>passwordVisibility(button,button.getAttribute('aria-pressed') !== 'true'));
  });

  // ===== 三个独立视图：登录 / 注册 / 重设密码 =====
  const form = document.getElementById('account-form');
  const views = document.querySelectorAll('.account-view');
  let activeView = 'login';
  const codes = {login:{id:'', purpose:'login', cooldown:0, timer:null}, reset:{id:'', purpose:'reset', cooldown:0, timer:null}};
  // 服务端认证模式。默认按 cloud 走——线上就是 cloud，且 /api/auth/login-password
  // 在 accounts 模式下压根不注册，猜错方向会让登录按钮直接 404。
  // /api/auth/options 探测回来后覆盖成真实值。
  let authMode = 'cloud';

  function setMessage(text, kind) {
    message.textContent = text || '';
    message.classList.toggle('is-error', kind === 'error');
    message.classList.toggle('is-ok', kind === 'ok');
  }

  function switchView(name) {
    activeView = name;
    views.forEach(view => { view.hidden = view.dataset.view !== name; });
    setMessage('');
    hidePasswords();
    const input = form.querySelector(`.account-view:not([hidden]) input[name="email"]`);
    if (input) input.focus({preventScroll:true});
  }
  document.querySelectorAll('[data-goto]').forEach(button => {
    button.addEventListener('click', () => switchView(button.dataset.goto));
  });

  // 当前视图里的输入，按 name 取，避免三个视图的同名输入互相干扰
  function field(name) {
    const view = form.querySelector('.account-view:not([hidden])');
    return view ? view.querySelector(`[name="${name}"]`) : null;
  }
  function viewOf(el) {
    const view = el.closest('.account-view');
    return view ? view.dataset.view : 'login';
  }

  function startCooldown(button, store) {
    store.cooldown = 60;
    button.textContent = store.cooldown + ' 秒后重发';
    store.timer = setInterval(() => {
      store.cooldown -= 1;
      if (store.cooldown <= 0) {
        clearInterval(store.timer); store.timer = null; store.cooldown = 0;
        button.disabled = false; button.textContent = '获取验证码';
        return;
      }
      button.textContent = store.cooldown + ' 秒后重发';
    }, 1000);
  }

  document.querySelectorAll('[data-send]').forEach(button => {
    button.addEventListener('click', async () => {
      const purpose = button.dataset.send;
      const store = codes[purpose] || codes.login;
      if (store.cooldown > 0) return;
      const emailInput = field('email');
      const email = (emailInput?.value || '').trim();
      if (!email) { setMessage('请先填写邮箱。', 'error'); emailInput?.focus(); return; }
      button.disabled = true; button.textContent = '发送中…';
      setMessage('正在发送验证码…');
      const endpoint = purpose === 'reset' ? '/api/auth/send-reset-code' : '/api/auth/send-code';
      const response = await nativeFetch(endpoint, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({email, purpose})
      }).catch(() => null);
      if (!response?.ok) {
        const data = await response?.json().catch(()=>({}));
        // 404 = 该邮箱还没注册：直接带去注册页并填好邮箱，一步到位。
        // 注意 switchView 会清空提示，所以消息必须在切换之后再设。
        if (response?.status === 404 && purpose === 'reset') {
          button.disabled = false; button.textContent = '获取验证码';
          switchView('register');
          const regEmail = field('email');
          if (regEmail) { regEmail.value = email; regEmail.focus(); }
          setMessage('该邮箱还没有注册，先设置一个密码即可开通。', 'error');
          return;
        }
        setMessage(typeof data?.detail === 'string' ? data.detail
          : (response ? '验证码发送失败，请稍后重试。' : '暂时无法连接服务，请稍后重试。'), 'error');
        button.disabled = false; button.textContent = '获取验证码';
        return;
      }
      const data = await response.json();
      store.id = data.verification_id || '';
      setMessage(data.message || '验证码已发送，请查收邮箱。', 'ok');
      const codeInput = field('code');
      if (codeInput) codeInput.focus();
      startCooldown(button, store);
    });
  });

  async function submitAuth(endpoint, payload, submitButton, doneText) {
    submitButton.disabled = true;
    const restore = submitButton.textContent;
    submitButton.textContent = '处理中…';
    const response = await nativeFetch(endpoint, {
      method:'POST',
      // accounts 模式的登录/注册端点带了一道 CSRF 校验，要求这个头。
      // 它跟登录后的 X-SRA-CSRF 不是一回事：登录前还没有会话，拿不到 csrf，
      // 服务端只能靠这个固定头判断「请求来自页面表单而不是跨站伪造」。
      headers:{'Content-Type':'application/json','x-sra-login':'1'},
      body:JSON.stringify(payload)
    }).catch(() => null);
    submitButton.disabled = false;
    submitButton.textContent = restore;
    if (!response?.ok) {
      const data = await response?.json().catch(()=>({}));
      const seconds = Number(response?.headers.get('Retry-After'));
      if (response?.status === 429 && seconds > 0) {
        const until = new Date(Date.now() + seconds * 1000);
        setMessage('请求过于频繁。请在 ' + until.toLocaleTimeString('zh-CN', {hour12:false})
          + ' 后重试（约 ' + Math.ceil(seconds / 60) + ' 分钟）。', 'error');
      } else if (!response) {
        setMessage('暂时无法连接服务，请稍后重试。', 'error');
      } else {
        setMessage(typeof data?.detail === 'string' ? data.detail : '操作未完成，请稍后重试。', 'error');
      }
      return false;
    }
    // 本地注册只创建账号，不产生登录会话。保留邮箱，清空密码并回到登录页。
    if (endpoint === '/api/auth/register-local') {
      form.reset();
      switchView('login');
      field('email').value = payload.email;
      field('password').focus();
      setMessage(doneText, 'ok');
      return true;
    }
    setMessage(doneText, 'ok');
    notify();
    location.replace(homeUrl());
    return true;
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const view = activeView;
    const email = (field('email')?.value || '').trim();
    if (!email) { setMessage('请填写邮箱。', 'error'); field('email')?.focus(); return; }

    if (view === 'login') {
      const password = field('password')?.value || '';
      if (!password) { setMessage('请填写密码。', 'error'); field('password')?.focus(); return; }
      const submit = document.getElementById('login-submit');
      // cloud 模式把密码交给云端校验（login-password）；accounts 模式是本地
      // 账号库校验（login）。两个端点互相不通用：cloud 端点受 _cloud_gate()
      // 保护，在 accounts 模式下没注册，写死它会让本地登录直接 404。
      const endpoint = authMode === 'accounts' ? '/api/auth/login' : '/api/auth/login-password';
      await submitAuth(endpoint, {email, password}, submit, '登录成功，正在进入…');
      return;
    }

    // 注册与重设密码共用同一套校验
    const store = codes[view === 'register' ? 'login' : 'reset'];
    const isRegister = view === 'register';

    // accounts 模式是纯本地账号库，没有验证码这一环：注册直接开号（密码≥8 位），
    // 找回密码前台没有自助入口。走 cloud 那套带 code 的端点只会拿到 404。
    if (authMode === 'accounts') {
      const password = field('password')?.value || '';
      const confirm = field('confirm_password')?.value || '';
      if (password.length < 8) { setMessage('密码至少 8 位。', 'error'); field('password')?.focus(); return; }
      if (password !== confirm) { setMessage('两次密码不一致，请重新核对。', 'error'); return; }
      const submit = document.getElementById(isRegister ? 'register-submit' : 'forgot-submit');
      await submitAuth('/api/auth/register-local',
        {email, password, confirm_password: confirm}, submit, '账号已创建，请使用刚设置的密码登录。');
      return;
    }

    const code = (field('code')?.value || '').trim();
    if (!store.id) { setMessage('请先点击「获取验证码」。', 'error'); return; }
    if (!/^\d{4,8}$/.test(code)) { setMessage('请填写邮件里的验证码。', 'error'); field('code')?.focus(); return; }
    const password = field('password')?.value || '';
    const confirm = field('confirm_password')?.value || '';
    if (password.length < 8) { setMessage('密码至少 8 位。', 'error'); field('password')?.focus(); return; }
    if (password !== confirm) { setMessage('两次密码不一致，请重新核对。', 'error'); return; }

    const submit = document.getElementById(isRegister ? 'register-submit' : 'forgot-submit');
    const payload = {email, verification_id: store.id, code, password, confirm_password: confirm};
    const ok = await submitAuth(isRegister ? '/api/auth/register' : '/api/auth/reset-password',
      payload, submit, isRegister ? '注册成功，正在进入…' : '密码已重设，正在登录…');
    if (ok) { store.id = ''; }
  });

  document.getElementById('account-logout').addEventListener('click', async () => {
    const result = current && csrf ? await nativeFetch('/api/auth/logout', {method:'POST',headers:{'X-SRA-CSRF':csrf}}).catch(()=>null) : null;
    if (!result || (!result.ok && result.status !== 401)) {
      alert('退出未成功，请保持页面打开并重试。'); return;
    }
    showLogin('已退出。');
    notify();
    location.replace(homeUrl());
  });
  if (channel) channel.onmessage = expire;
  else window.addEventListener('storage', event => { if (event.key === 'sra.account-event') expire(); });
  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
  async function checkSession() {
    if (!current || current.id === 'local' || current.id === 'public') return;
    const response = await nativeFetch('/api/auth/me', {cache:'no-store'}).catch(()=>null);
    if (!response) return;
    const data = response.ok ? await response.json() : null;
    if (!data || data.user.id !== current.id || data.csrf_token !== csrf) expire();
  }
  setInterval(checkSession, 30000);
  window.addEventListener('focus', checkSession);

  try {
    const options = await nativeFetch('/api/auth/options', {cache:'no-store'});
    if (options.ok) {
      const data = await options.json();
      registrationEnabled = data.registration_enabled === true;
      // 登录用哪个端点取决于服务端模式：cloud 走云端校验，accounts 走本地账号库。
      // 认错过一次——accounts 模式下写死 login-password 会直接 404。
      if (data.mode === 'accounts' || data.mode === 'cloud') authMode = data.mode;
      const canSendCode = authMode === 'cloud' && data.email_code_login === true;
      document.getElementById('account-signup').hidden = !(registrationEnabled || canSendCode);
      document.querySelector('[data-goto="forgot"]').hidden = !canSendCode;
      // accounts 模式没有验证码环节：隐藏「获取验证码」并把验证码输入框整个收起来，
      // 免得用户点了按钮拿到 404 还不知道为什么。
      if (authMode === 'accounts') {
        document.querySelectorAll('[data-send]').forEach(button => { button.hidden = true; });
        document.querySelectorAll('.account-view [name="code"]').forEach(input => {
          const row = input.closest('.account-password-field');
          if (row) row.hidden = true;
        });
        document.getElementById('account-register-hint').textContent = '使用邮箱和密码创建本地账号，无需验证码。';
        document.getElementById('register-submit').textContent = '创建账号';
      }
    }
  } catch (_) { /* 能力探测失败不暴露不可用的入口 */ }

  await session();
})();
