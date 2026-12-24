/* 科研点 / 模型选择 / 自带密钥的前端逻辑。
 *
 * 单独成一个文件，不改动 app.js：这部分是叠加在既有工作台之上的能力，
 * 混进主应用会让本来就很长的 app.js 更难维护。
 *
 * 与后端的约定：
 *   GET    /api/credits            余额与计费模式
 *   GET    /api/credits/usage      消耗流水
 *   GET    /api/models             可选模型
 *   POST   /api/credits/key        保存自带 key
 *   DELETE /api/credits/key        移除自带 key
 *   POST   /api/credits/key/verify 校验自带 key 是否有效
 */
(() => {
  const drawer = document.getElementById('credit-drawer');
  if (!drawer) return;

  const badge = document.getElementById('credit-badge');
  const manage = document.getElementById('credit-manage');
  const balanceEl = document.getElementById('credit-balance');
  const modeEl = document.getElementById('credit-mode');
  const barFill = document.getElementById('credit-bar-fill');
  const hintEl = document.getElementById('credit-hint');
  const groupsEl = document.getElementById('model-groups');
  const usageEl = document.getElementById('credit-usage');
  const ownKeyStatus = document.getElementById('own-key-status');
  const ownKeyInput = document.getElementById('own-key-input');
  const ownKeySave = document.getElementById('own-key-save');
  const ownKeyMessage = document.getElementById('own-key-message');
  const ownKeyOauth = document.getElementById('own-key-oauth');
  const ownKeyDetail = document.getElementById('own-key-detail');
  const ownKeyBalance = document.getElementById('own-key-balance');
  const ownKeyUsed = document.getElementById('own-key-used');
  const ownKeyQuota = document.getElementById('own-key-quota');
  const ownKeyReconcile = document.getElementById('own-key-reconcile');
  const ownKeyReconcileList = document.getElementById('own-key-reconcile-list');
  const ownKeyTopup = document.getElementById('own-key-topup');
  const ownKeyTopupPanel = document.getElementById('own-key-topup-panel');
  const ownKeyTopupAmount = document.getElementById('own-key-topup-amount');
  const ownKeyTopupCreate = document.getElementById('own-key-topup-create');
  const ownKeyTopupQr = document.getElementById('own-key-topup-qr');
  const ownKeyTopupStatus = document.getElementById('own-key-topup-status');

  let state = { balance: 0, initial: 20000, billing_mode: 'site', own_key: null, balance_cny: null };
  let modelsLoaded = false;
  // 充值轮询的定时器：离开抽屉或重新发起时必须清掉，
  // 否则一次只会有一个轮询在跑，但换单后旧的还在查旧单，状态会打架。
  let topupTimer = null;

  // 选中的模型存 localStorage，刷新后保留用户的选择
  const MODEL_KEY = 'sra.selectedModel';
  // 「自动」的取值，与后端 tokendance_catalog.AUTO_MODEL_ID 一致
  const AUTO_MODEL_ID = 'auto';
  function selectedModel() {
    return localStorage.getItem(MODEL_KEY) || '';
  }

  /* 会话粘滞标识（X-Session-ID）。
   *
   * 同一个会话的所有轮次带同一个值，网关就会把后续请求优先路由到
   * 上一轮命中 prompt cache 的端点，命中的输入按缓存价计费——直接省钱。
   *
   * 存在 localStorage 而不是每次新生成：多轮对话跨越页面刷新时，
   * 换了 ID 就等于换了会话，缓存全部作废，省钱效果归零。
   * 每隔一段时间（12 小时）换一次，避免一个 ID 用到底导致绑定
   * 长期挂在某个可能已经不合适的端点上。 */
  const SESSION_ID_KEY = 'sra.sessionId';
  const SESSION_ROTATE_MS = 12 * 60 * 60 * 1000;
  function sessionId() {
    try {
      const raw = localStorage.getItem(SESSION_ID_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        // 格式与网关要求一致：8–128 个 [A-Za-z0-9._:-]
        if (parsed && typeof parsed.id === 'string'
            && /^[A-Za-z0-9._:-]{8,128}$/.test(parsed.id)
            && Date.now() - (parsed.at || 0) < SESSION_ROTATE_MS) {
          return parsed.id;
        }
      }
    } catch (_) { /* 存储不可用时每次新建，功能不受影响 */ }

    // 前端生成：crypto.randomUUID 在旧浏览器没有，退回 getRandomValues
    let id = '';
    try {
      if (window.crypto && crypto.randomUUID) {
        id = 'sra-' + crypto.randomUUID().replace(/-/g, '');
      } else if (window.crypto && crypto.getRandomValues) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        id = 'sra-' + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
      }
    } catch (_) { /* 下面兜底 */ }
    if (!id) id = 'sra-' + Math.random().toString(36).slice(2) + Date.now().toString(36);

    try {
      localStorage.setItem(SESSION_ID_KEY, JSON.stringify({ id, at: Date.now() }));
    } catch (_) { /* 忽略：本次仍可用 */ }
    return id;
  }

  async function api(path, options = {}) {
    const csrf = window.SRA_CSRF || '';
    const headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
    if (csrf) headers['X-SRA-CSRF'] = csrf;
    const response = await fetch(path, Object.assign({}, options, { headers }));
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const error = new Error(typeof data.detail === 'string' ? data.detail : '请求失败');
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  function paintBalance() {
    const { balance, initial, billing_mode, balance_cny } = state;
    balanceEl.textContent = balance.toLocaleString('zh-CN');
    balanceEl.classList.toggle('is-low', billing_mode === 'site' && balance < 100);
    const pct = initial > 0 ? Math.max(0, Math.min(100, (balance / initial) * 100)) : 0;
    barFill.style.width = pct + '%';
    barFill.classList.toggle('is-low', pct < 10);

    if (billing_mode === 'own_key') {
      modeEl.textContent = '正在用你自己的密钥（不消耗科研点）';
      hintEl.textContent = '费用从你的 TokenDance 账户直接扣除，本站科研点保持不变。';
    } else if (billing_mode === 'own_endpoint') {
      // 三态而不是两态：自定义接口和 TokenDance 密钥都"不扣本站点数"，
      // 但用户需要知道具体走的是哪一条，否则改了接口却看到"用你自己的密钥"
      // 会以为设置没生效。
      modeEl.textContent = '正在用你自己的模型接口（不消耗科研点）';
      hintEl.textContent = '费用从你自己的接口账户扣除，本站科研点保持不变。'
        + (state.own_endpoint?.model ? `当前模型：${state.own_endpoint.model}。` : '');
    } else {
      // 不把点数折算成人民币：站内一律用「科研点」这一种单位，
      // 混着显示钱会让人下意识拿它跟别家的按量计价比，反而更困惑。
      modeEl.textContent = `站点额度 · 初始 ${initial.toLocaleString('zh-CN')} 点`;
      hintEl.textContent = balance < 100
        ? '余额不多了。可以接入自己的 TokenDance 密钥继续使用，不会消耗科研点。'
        : '一次普通对话约 3～7 点，旗舰模型约 100～150 点。日常检索建议用快速档。';
    }
    const own = billing_mode === 'own_key' || billing_mode === 'own_endpoint';
    badge.textContent = billing_mode === 'own_endpoint' ? '自有接口'
      : billing_mode === 'own_key' ? '自有密钥'
      : `科研点 ${balance.toLocaleString('zh-CN')}`;
    badge.classList.toggle('is-low', billing_mode === 'site' && balance < 100);
    badge.classList.toggle('is-own', own);
  }

  function paintOwnKey() {
    if (state.own_key) {
      ownKeyStatus.innerHTML = '';
      const chip = document.createElement('span');
      chip.className = 'own-key-chip';
      chip.textContent = state.own_key.label ? `已接入：${state.own_key.label}` : '已接入自有密钥';
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '移除';
      remove.onclick = async () => {
        if (!confirm('移除后将回退到消耗本站科研点，确定吗？')) return;
        await api('/api/credits/key', { method: 'DELETE' });
        stopTopupPolling();
        await refresh();
      };
      const verify = document.createElement('button');
      verify.type = 'button';
      verify.textContent = '刷新余额';
      verify.onclick = () => loadWallet();
      ownKeyStatus.append(chip, verify, remove);
      ownKeyInput.value = '';
      ownKeyInput.placeholder = '已保存，粘贴新 key 可覆盖';
      ownKeyDetail.hidden = false;
      loadWallet();
    } else {
      ownKeyStatus.textContent = '当前使用站点共享额度。';
      ownKeyInput.placeholder = 'sk-...';
      ownKeyDetail.hidden = true;
      stopTopupPolling();
      // 没接入时清空上一次的余额数字，避免切换账号后还显示别人的钱包
      ownKeyBalance.textContent = '--';
      ownKeyUsed.textContent = '--';
      ownKeyQuota.textContent = '--';
    }
  }

  function formatCny(value) {
    if (typeof value !== 'number' || !isFinite(value)) return '--';
    // 小额（几毛几分）多留几位，大额保留到分就够
    return value >= 1 ? `¥${value.toFixed(2)}` : `¥${value.toFixed(4)}`;
  }

  function formatPeriod(period) {
    return { day: '每天', week: '每周', month: '每月' }[period] || '累计';
  }

  /* 拉真实钱包状态：余额 + 密钥限额。
   * 这两个接口都要用户自己接了 key 才能用，401/404 是正常情况，
   * 静默跳过即可，不该在界面上报错。 */
  async function loadWallet() {
    try {
      const [balance, info] = await Promise.all([
        api('/api/credits/key/balance'),
        api('/api/credits/key/info').catch(() => null),
      ]);
      ownKeyBalance.textContent = formatCny(balance.balance_cny);
      ownKeyUsed.textContent = formatCny(balance.used_cny);
      if (info && info.quota_limit_cny != null) {
        ownKeyQuota.textContent = `${formatCny(info.quota_limit_cny)} / ${formatPeriod(info.quota_period)}`;
      } else if (info) {
        ownKeyQuota.textContent = '不限额';
      } else {
        ownKeyQuota.textContent = '--';
      }
    } catch (_) {
      // 密钥失效或网络不通：保留占位符，不打扰用户
    }
  }

  function stopTopupPolling() {
    if (topupTimer) {
      clearTimeout(topupTimer);
      topupTimer = null;
    }
  }

  /* 对账：拉 TokenDance 侧的真实调用记录，和本站流水互相印证。
   * 刻意做成手动触发——这个接口同一用户 1 秒 1 次限流，
   * 自动刷新会把自己刷成 429。 */
  async function reconcile() {
    ownKeyReconcile.disabled = true;
    ownKeyReconcile.textContent = '查询中…';
    ownKeyReconcileList.hidden = false;
    ownKeyReconcileList.textContent = '';
    try {
      const data = await api('/api/credits/key/usage?limit=20&window=7d');
      if (!data.items.length) {
        ownKeyReconcileList.textContent = '最近 7 天没有调用记录。';
        return;
      }
      const total = document.createElement('div');
      total.className = 'reconcile-row';
      total.innerHTML = `<span>最近 7 天共 ${data.count} 次调用</span>`
        + `<span class="reconcile-cost">${formatCny(data.total_cny)}</span>`;
      ownKeyReconcileList.appendChild(total);
      data.items.forEach(item => {
        const row = document.createElement('div');
        row.className = 'reconcile-row' + (item.ok ? '' : ' is-failed');
        const when = item.created_at ? new Date(item.created_at) : null;
        const timeText = when && !isNaN(when)
          ? when.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
          : '--';
        const label = document.createElement('span');
        // 命中缓存的 token 数单独标出来：这是会话粘滞有没有起作用的直接证据
        const cacheNote = item.cached_tokens ? `（缓存 ${item.cached_tokens}）` : '';
        label.textContent = `${timeText} · ${item.provider || '未知'} · `
          + `${item.input_tokens}+${item.output_tokens} tok${cacheNote}`
          + (item.ok ? '' : ' · 失败');
        const cost = document.createElement('span');
        cost.className = 'reconcile-cost';
        cost.textContent = formatCny(item.cost_cny);
        row.append(label, cost);
        ownKeyReconcileList.appendChild(row);
      });
    } catch (error) {
      ownKeyReconcileList.textContent = error.message;
    } finally {
      ownKeyReconcile.disabled = false;
      ownKeyReconcile.textContent = '对账（最近调用）';
    }
  }

  /* 充值：创建会话 → 展示二维码 → 轮询状态。
   * 钱进用户自己的 TokenDance 账户，本站不经手。 */
  async function createTopup() {
    const amount = parseInt(ownKeyTopupAmount.value, 10);
    if (!Number.isInteger(amount) || amount < 1 || amount > 100000) {
      ownKeyTopupStatus.textContent = '充值金额须为 1–100000 元的整数。';
      return;
    }
    stopTopupPolling();
    ownKeyTopupCreate.disabled = true;
    ownKeyTopupCreate.textContent = '创建中…';
    ownKeyTopupQr.hidden = true;
    ownKeyTopupQr.textContent = '';
    ownKeyTopupStatus.textContent = '';
    try {
      const data = await api('/api/credits/topup', {
        method: 'POST', body: JSON.stringify({ amount }),
      });
      const session = data.session;
      renderPayment(session);
      pollTopup(session);
    } catch (error) {
      ownKeyTopupStatus.textContent = error.message;
    } finally {
      ownKeyTopupCreate.disabled = false;
      ownKeyTopupCreate.textContent = '生成支付码';
    }
  }

  function renderPayment(session) {
    ownKeyTopupQr.hidden = false;
    ownKeyTopupQr.textContent = '';

    const isMobile = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
    if (isMobile) {
      // 移动端不要展示 payment_url：它是聚合码内容，不是可点击的网页地址。
      // 只给支付宝深链，缺失时明确告知改用电脑。
      if (session.alipay_url) {
        const link = document.createElement('a');
        link.href = session.alipay_url;
        link.textContent = `支付宝支付 ¥${session.amount}`;
        ownKeyTopupQr.append(link);
        ownKeyTopupQr.append(document.createTextNode('（点击后跳到支付宝 App）'));
      } else {
        ownKeyTopupQr.textContent = '本次会话暂不支持手机支付，请改用电脑端扫码。';
      }
      return;
    }

    // PC 端把 payment_url 渲染成二维码
    if (session.payment_url && window.SRA_QR) {
      const canvas = document.createElement('canvas');
      ownKeyTopupQr.append(canvas);
      try {
        window.SRA_QR.render(session.payment_url, canvas, { scale: 4 });
        const caption = document.createElement('div');
        caption.textContent = `微信或支付宝扫码支付 ¥${session.amount}`;
        ownKeyTopupQr.append(caption);
      } catch (error) {
        ownKeyTopupQr.textContent = '二维码生成失败：' + error.message;
      }
    } else {
      ownKeyTopupQr.textContent = '没有拿到支付码，请稍后重试。';
    }
  }

  function pollTopup(session) {
    const deadline = (session.expired_at || 0) * 1000;
    ownKeyTopupStatus.textContent = '等待支付…（付款成功后会自动确认）';

    const tick = async () => {
      // 会话过期就停：继续轮询只是在问一个永远不会有结果的单子
      if (deadline && Date.now() > deadline) {
        ownKeyTopupStatus.textContent = '支付会话已过期，请重新生成支付码。';
        stopTopupPolling();
        return;
      }
      try {
        const url = `/api/credits/topup/${encodeURIComponent(session.id)}`
          + `?status_url=${encodeURIComponent(session.status_url)}`;
        const status = await api(url);
        if (status.status === 'paid') {
          ownKeyTopupStatus.textContent = `已到账 ¥${status.amount}，账户余额已更新。`;
          stopTopupPolling();
          loadWallet();
          return;
        }
        if (['failed', 'closed', 'refunded'].includes(status.status)) {
          const labels = { failed: '支付失败', closed: '支付已关闭', refunded: '已退款' };
          ownKeyTopupStatus.textContent = `${labels[status.status]}，本次未完成充值。`;
          stopTopupPolling();
          return;
        }
        // 仍 pending：3 秒后再问一次（官方建议的间隔）
        topupTimer = setTimeout(tick, 3000);
      } catch (error) {
        ownKeyTopupStatus.textContent = error.message;
        stopTopupPolling();
      }
    };
    topupTimer = setTimeout(tick, 2000); // 首查稍等，给用户一点扫码时间
  }

  function paintModels(data) {
    groupsEl.innerHTML = '';
    if (!data.available) {
      const warn = document.createElement('p');
      warn.className = 'credit-hint is-warn';
      warn.textContent = '站点还没有配置模型凭据，AI 功能暂不可用。';
      groupsEl.appendChild(warn);
      return;
    }
    const current = selectedModel();

    // 「自动」置顶。抽出来单独渲染，是因为它和具体模型的行结构不同：
    // 它没有单价、没有厂商标识，只有一句策略说明。
    const autoMeta = data.auto || {};
    const autoRow = document.createElement('label');
    autoRow.className = 'model-row model-row-auto';
    const autoRadio = document.createElement('input');
    autoRadio.type = 'radio';
    autoRadio.name = 'sra-model';
    autoRadio.value = AUTO_MODEL_ID;
    // 没选过任何模型时默认勾自动：它是最省心的起点，
    // 用户不需要先理解「旗舰/均衡/快速」才能开始用。
    //
    // 判据必须同时看「没存过值」和「存的就是 auto」：
    // 只写 `current === AUTO_MODEL_ID` 会让从没选过的人一个都不勾，
    // 面板看起来像坏了；只写 `!current` 又会让选了具体模型的人被重置回自动。
    autoRadio.checked = current ? current === AUTO_MODEL_ID : true;
    autoRadio.onchange = () => {
      localStorage.setItem(MODEL_KEY, AUTO_MODEL_ID);
      window.dispatchEvent(new CustomEvent('sra-model-changed', { detail: AUTO_MODEL_ID }));
    };
    const autoText = document.createElement('div');
    autoText.className = 'model-text';
    const autoName = document.createElement('div');
    autoName.className = 'model-name';
    autoName.textContent = autoMeta.label || '自动';
    const autoMetaLine = document.createElement('div');
    autoMetaLine.className = 'model-meta';
    autoMetaLine.textContent = autoMeta.note || '基于任务调用最适配模型';
    autoText.append(autoName, autoMetaLine);
    autoRow.append(autoRadio, autoText);
    groupsEl.appendChild(autoRow);
    groupsEl.appendChild(Object.assign(document.createElement('div'), { className: 'model-divider' }));

    const byTier = new Map();
    data.models.forEach(model => {
      if (!byTier.has(model.tier)) byTier.set(model.tier, []);
      byTier.get(model.tier).push(model);
    });
    // 按 旗舰 → 均衡 → 快速 的顺序渲染，和单价直觉一致
    ['flagship', 'balanced', 'fast'].forEach(tier => {
      const list = byTier.get(tier);
      if (!list) return;
      const group = document.createElement('div');
      group.className = 'model-group';
      const title = document.createElement('div');
      title.className = 'model-group-title';
      title.textContent = list[0].tier_label;
      group.appendChild(title);

      list.forEach(model => {
        const row = document.createElement('label');
        row.className = 'model-row';
        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'sra-model';
        radio.value = model.id;
        // 没选过任何模型时**不能**勾「默认」那个：上面那行「自动」已经勾了，
        // 同一组 radio 里两个都设 checked，浏览器只会保留最后渲染的那个——
        // 结果就是自动那一行看着被取消，新用户以为自己没选自动。
        // 默认模型仍然带「（默认）」后缀说明它的身份，不需要靠勾选表达。
        radio.checked = !!current && current === model.id;        radio.onchange = () => {
          localStorage.setItem(MODEL_KEY, model.id);
          window.dispatchEvent(new CustomEvent('sra-model-changed', { detail: model.id }));
        };
        const text = document.createElement('div');
        text.className = 'model-text';
        const name = document.createElement('div');
        name.className = 'model-name';
        name.textContent = model.label + (model.is_default ? '（默认）' : '');
        // 把单价直接摆在名字右边：用户按「便宜/贵」选模型时，
        // 光看「快速/旗舰」这类档位名会误判（有些预览版比旗舰还贵）。
        //
        // 单位写「1K token」而不是「千 token」：11px 的中文「千」和「干」
        // 在等宽之外的字形里几乎分不出来，用户会看不懂这是千还是什么。
        // 用数字给的 1K 没有歧义，也顺手对齐了 token 这个英文单位。
        const price = document.createElement('span');
        price.className = 'model-price';
        price.textContent = `${model.credits_per_k} 点 / 1K token`;
        name.append(price);
        const meta = document.createElement('div');
        meta.className = 'model-meta';
        meta.textContent = `${model.vendor} · ${Math.round(model.context / 1000)}K 上下文 · ${model.note}`;
        text.append(name, meta);
        row.append(radio, text);
        group.appendChild(row);
      });
      groupsEl.appendChild(group);
    });
  }

  function paintUsage(items) {
    usageEl.innerHTML = '';
    if (!items || !items.length) {
      usageEl.textContent = '还没有消耗记录。';
      return;
    }
    items.forEach(item => {
      const row = document.createElement('div');
      row.className = 'usage-row';
      const when = new Date((item.created_at || 0) * 1000);
      const label = document.createElement('span');
      label.textContent = `${when.toLocaleString('zh-CN', { hour12: false })} · ${item.reason}`;
      const delta = document.createElement('span');
      delta.className = item.delta < 0 ? 'is-spend' : 'is-gain';
      delta.textContent = (item.delta > 0 ? '+' : '') + item.delta;
      row.append(label, delta);
      usageEl.appendChild(row);
    });
  }

  async function refresh() {
    try {
      state = await api('/api/credits');
    } catch (_) {
      return; // 未登录时静默，登录页本来就没有这个面板
    }
    paintBalance();
    paintOwnKey();
    loadEndpoint();
    api('/api/credits/usage?limit=15').then(d => paintUsage(d.items)).catch(() => {});
    if (!modelsLoaded) {
      try {
        paintModels(await api('/api/models'));
        modelsLoaded = true;
      } catch (_) { /* 模型清单拿不到不影响余额显示 */ }
    }
  }

  let drawerTrigger = null;
  function openDrawer(event) {
    if (drawer.hidden) drawerTrigger = event?.currentTarget || document.activeElement;
    drawer.hidden = false;
    document.body.classList.add('credit-drawer-open');
    drawer.querySelector('.credit-drawer-body').scrollTop = 0;
    drawer.querySelector('.credit-drawer-close').focus({preventScroll: true});
    // 账号信息可能在这期间变过（切了页面、会话过期后重登），开抽屉时重画一次
    if (typeof paintAccount === 'function') paintAccount();
    // 备用账号列表也要刷新：别的标签页里可能刚加过一个账号
    if (typeof loadAccounts === 'function') loadAccounts();
    refresh();
  }
  function closeDrawer() {
    drawer.hidden = true;
    document.body.classList.remove('credit-drawer-open');
    if (drawerTrigger?.isConnected) drawerTrigger.focus({preventScroll: true});
    drawerTrigger = null;
    // 抽屉关掉就别再轮询支付状态了：用户看不见，白耗请求
    stopTopupPolling();
  }
  drawer.querySelectorAll('[data-credit-close]').forEach(el => {
    el.addEventListener('click', closeDrawer);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !drawer.hidden) closeDrawer();
  });
  if (badge) badge.addEventListener('click', openDrawer);
  if (manage) manage.addEventListener('click', openDrawer);
  // 齿轮入口：侧栏上的设置按钮。它和科研点徽标都打开同一个面板，
  // 区别只是用户当时想的是「看余额」还是「改设置」——没必要做成两个抽屉。
  const settingsEntry = document.getElementById('settings-entry');
  if (settingsEntry) settingsEntry.addEventListener('click', openDrawer);
  document.getElementById('credit-refresh').addEventListener('click', refresh);

  /* ===== 设置面板的账号区 =====
   *
   * 账号信息的唯一真相在 local-auth.js：它拿到 /api/auth/me 之后会写
   * #account-email 和 #admin-entry。设置面板不去重新请求一次 /api/auth/me
   * ——那会让「面板里显示 A、侧栏显示 B」这种不一致有可能发生，
   * 而且多一次请求就多一个失败点。
   *
   * 这里改成「读侧栏已有的那份 + 监听它的变化」。MutationObserver 是必要的：
   * 身份是异步确认的（fetch 回来才填），面板可能在它填之前就被打开了。
   */
  const accountEmailEl = document.getElementById('settings-account-email');
  const accountModeEl = document.getElementById('settings-account-mode');
  const accountAvatarEl = document.getElementById('settings-account-avatar');
  const accountTagEl = document.getElementById('settings-account-tag');
  const accountHintEl = document.getElementById('settings-account-hint');
  const signoutBtn = document.getElementById('settings-signout');
  const sidebarEmailEl = document.getElementById('account-email');
  const adminEntryEl = document.getElementById('admin-entry');

  function paintAccount() {
    if (!accountEmailEl) return;
    // 侧栏文案可能是 "a@b.com · 邮箱未验证" 这种拼接，拆开分别展示更清楚
    const raw = (sidebarEmailEl && sidebarEmailEl.textContent || '').trim();
    const [email, ...rest] = raw.split('·').map(s => s.trim());
    const note = rest.join('·').trim();

    if (!email) {
      accountEmailEl.textContent = '未登录';
      accountModeEl.textContent = '—';
      accountAvatarEl.textContent = '·';
      if (accountTagEl) accountTagEl.hidden = true;
      if (accountHintEl) accountHintEl.textContent = '';
      return;
    }

    accountEmailEl.textContent = email;
    accountEmailEl.title = email;
    // 头像取首字母。邮箱以数字或符号开头时首字母没意义，退回到 @ 前两个字符。
    // 转大写放在 JS 里而不是 CSS text-transform：后者只是视觉变换，
    // 读屏和 textContent 拿到的仍是原字符，两处对不上会很别扭。
    const letter = /^[a-zA-Z]/.test(email) ? email[0] : email.slice(0, 2);
    accountAvatarEl.textContent = (letter || '·').toUpperCase();
    accountModeEl.textContent = note || '已登录';

    const isAdmin = adminEntryEl && !adminEntryEl.hidden;
    if (accountTagEl) {
      accountTagEl.hidden = !isAdmin;
      accountTagEl.textContent = isAdmin ? '管理员' : '';
    }
    if (accountHintEl) {
      accountHintEl.textContent = isAdmin
        ? '管理员调用不消耗科研点；额度用完后仍可继续使用。'
        : '科研点用完可以接入自己的 TokenDance 密钥继续使用。';
    }
  }

  if (sidebarEmailEl) {
    new MutationObserver(paintAccount).observe(sidebarEmailEl, { childList: true, characterData: true, subtree: true });
  }
  if (adminEntryEl) {
    new MutationObserver(paintAccount).observe(adminEntryEl, { attributes: true, attributeFilter: ['hidden'] });
  }
  paintAccount();

  /* 退出登录
   *
   * 走 /api/auth/logout 回登录页。整页跳转而不是局部重绘：登录态改变后
   * 页面上的项目、对话、余额全部属于旧身份，留在原地很容易让人对着
   * 别人的数据操作。
   */
  async function leaveToLogin(message) {
    try {
      // CSRF 由 local-auth.js 的 fetch 包装自动带上，这里不用手写头
      const response = await fetch('/api/auth/logout', { method: 'POST' });
      if (!response.ok && response.status !== 401) throw new Error('logout failed');
    } catch (_) {
      // 退出失败也必须拦住后续操作，否则用户以为切了账号其实没切
      accountHintEl.textContent = '退出未成功，请刷新页面后重试。';
      return;
    }
    try { sessionStorage.setItem('sra.logout.notice', message); } catch (_) {}
    location.replace('/');
  }

  if (signoutBtn) {
    signoutBtn.addEventListener('click', () => leaveToLogin('已退出。'));
  }

  /* ===== 多账号：列表拉取 / 切换 / 添加 / 移除 =====
   *
   * 令牌全部由服务端用 httpOnly cookie 保管，这里只拿邮箱。
   * 前端一个令牌都看不到，所以就算页面被 XSS，也偷不到别的账号。
   */
  const accountsListEl = document.getElementById('settings-accounts-list');
  const addFormEl = document.getElementById('settings-add-form');
  const addEmailEl = document.getElementById('settings-add-email');
  const addPasswordEl = document.getElementById('settings-add-password');
  const addSubmitEl = document.getElementById('settings-add-submit');
  const addAccountBtn = document.getElementById('settings-add-account');
  const addCancelBtn = document.getElementById('settings-add-cancel');
  const addGotoRegisterEl = document.getElementById('settings-add-goto-register');

  // 当前环境是否允许在本地账号库开号。由 /api/auth/accounts 的 can_register
  // 下发，默认 false——宁可少显示一个入口，也不要在线上摆一个必然报错的按钮。
  let canRegister = false;

  function accountInitial(email) {
    const letter = /^[a-zA-Z]/.test(email) ? email[0] : email.slice(0, 2);
    return (letter || '·').toUpperCase();
  }

  function renderAccounts(data) {
    if (!accountsListEl) return;
    accountsListEl.textContent = '';
    const others = (data && Array.isArray(data.others)) ? data.others : [];
    // 没有其它账号时整块隐藏：空容器会在面板里留一条突兀的空白
    accountsListEl.hidden = !others.length;
    others.forEach(account => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'settings-account-row';
      row.title = `切换到 ${account.email}`;

      const avatar = document.createElement('span');
      avatar.className = 'settings-account-row-avatar';
      avatar.textContent = accountInitial(account.email);
      avatar.setAttribute('aria-hidden', 'true');

      const email = document.createElement('span');
      email.className = 'settings-account-row-email';
      email.textContent = account.email;

      const hint = document.createElement('span');
      hint.className = 'settings-account-row-hint';
      hint.textContent = account.is_admin ? '管理员' : '切换';

      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'settings-account-row-remove';
      remove.textContent = '×';
      remove.title = `不再保留 ${account.email}`;
      remove.setAttribute('aria-label', `从列表移除 ${account.email}`);
      // 移除是行内另一个动作，必须拦住冒泡，否则点叉会连带切过去
      remove.addEventListener('click', event => {
        event.stopPropagation();
        forgetAccount(account.email);
      });

      row.append(avatar, email, hint, remove);
      row.addEventListener('click', () => switchTo(account.email));
      accountsListEl.appendChild(row);
    });
  }

  async function loadAccounts() {
    if (!accountsListEl) return;
    try {
      const data = await api('/api/auth/accounts');
      canRegister = data && data.can_register === true;
      // 两种环境都要验证码，区别只在「码从哪来」：
      //   email  → 云端发邮件，用户去邮箱抄（线上）
      //   inline → 本机签发，码直接显示在弹窗上（本地没有邮件通道）
      // 由服务端下发而不是前端按 mode 猜：猜错会让用户对着一个永远收不到
      // 邮件的地址干等，或者让「获取验证码」指向一个 404 的端点。
      if (data && (data.mode === 'accounts' || data.mode === 'cloud')) {
        registerMode = data.mode;
        // 验证码那一行两种环境都要显示。
        registerNeedsCode = true;
        registerCodeChannel = data.code_channel === 'inline' ? 'inline' : 'email';
      }
      renderAccounts(data);
      syncAddSwitch();
    } catch (_) {
      // 拿不到就当作「只有当前一个账号」，不打扰用户
      accountsListEl.hidden = true;
    }
  }
  function switchTo(email) {
    if (accountHintEl) accountHintEl.textContent = `正在切换到 ${email}…`;
    // 切换涉及整站数据（项目、对话、余额全部换人），必须整页重载。
    // 只重绘局部的话，旧账号的列表和对话还留在 DOM 里，
    // 用户会对着别人的数据操作——这是真实发生过的担心，所以选择最笨但最安全的做法。
    api('/api/auth/accounts/switch', {
      method: 'POST',
      body: JSON.stringify({ email }),
    }).then(() => {
      location.reload();
    }).catch(error => {
      if (accountHintEl) {
        accountHintEl.textContent = error.message || '切换失败，请重试。';
      }
      loadAccounts();
    });
  }

  async function forgetAccount(email) {
    try {
      await api('/api/auth/accounts/forget', {
        method: 'POST',
        body: JSON.stringify({ email }),
      });
    } catch (_) { /* 移除失败不阻塞，列表会重新拉一次显示真实状态 */ }
    loadAccounts();
  }

  function syncAddSwitch() {
    // 不允许注册的环境里整行藏掉：留一句「还没有账号？」却没有下文，
    // 用户会以为页面坏了。
    //
    // 注意 cloud 模式（线上）这里也要显示：那个环境的 can_register 是
    // false（不让在服务器上开本地账号库），但注册走的是云端验证码流程，
    // 完全可用。所以判据是「本机能开号 或 云端码系可用」。
    const row = document.getElementById('settings-add-switch');
    if (!row) return;
    row.hidden = !(canRegister || registerMode === 'cloud');
  }

  function openAddForm() {
    if (!addFormEl) return;
    addFormEl.hidden = false;
    // 焦点移进去，省一次点击；手机上也能直接弹出键盘
    if (addEmailEl) addEmailEl.focus({ preventScroll: true });
    if (addAccountBtn) addAccountBtn.hidden = true;
    // 打开时已知状态可能是旧的（别的标签页登录过新账号），顺手刷一次
    loadAccounts();
  }

  function closeAddForm() {
    if (!addFormEl) return;
    addFormEl.hidden = true;
    if (addEmailEl) addEmailEl.value = '';
    if (addPasswordEl) addPasswordEl.value = '';
    if (accountHintEl) accountHintEl.textContent = '';
    if (addAccountBtn) addAccountBtn.hidden = false;
  }

  if (addAccountBtn) addAccountBtn.addEventListener('click', openAddForm);
  if (addCancelBtn) addCancelBtn.addEventListener('click', closeAddForm);

  // 「立即注册」不再把同一个表单切成注册视图，而是开一个独立弹窗。
  // 顺手把设置抽屉的遮罩往上压一层（z-index 由 CSS 处理），
  // 免得两个浮层互相盖住对方的按钮。
  if (addGotoRegisterEl) {
    addGotoRegisterEl.addEventListener('click', openRegisterDialog);
  }

  if (addFormEl) {
    addFormEl.addEventListener('submit', async event => {
      event.preventDefault();
      const email = (addEmailEl?.value || '').trim();
      const password = addPasswordEl?.value || '';
      if (!email || !password) {
        if (accountHintEl) accountHintEl.textContent = '请填写邮箱和密码。';
        return;
      }
      if (accountHintEl) accountHintEl.textContent = '';
      if (addSubmitEl) { addSubmitEl.disabled = true; addSubmitEl.textContent = '正在添加…'; }
      try {
        await api('/api/auth/accounts/add', {
          method: 'POST',
          body: JSON.stringify({ email, password }),
        });
        // 成功后服务端已把新账号设为当前，整页重载让全站数据跟着换
        location.reload();
      } catch (error) {
        if (accountHintEl) {
          accountHintEl.textContent = error.message || '添加失败，请核对密码。';
        }
        if (addSubmitEl) { addSubmitEl.disabled = false; addSubmitEl.textContent = '添加并切换'; }
      }
    });
  }

  /* ===== 注册新账号（独立弹窗） =====
   *
   * 为什么不复用设置抽屉里那个内联表单：注册要「邮箱 + 验证码 + 密码 +
   * 确认密码」四行，验证码那行还得摆一个按钮。设置抽屉只有三百多像素宽，
   * 四行挤进去每行都被压得很窄，验证码那行根本放不下。
   *
   * 弹窗的字段名和登录页的注册视图完全一致（email / code / password /
   * confirm_password），所以在 cloud 模式下它提交的就是登录页那一套
   * 验证码注册流程；accounts 模式没有邮件通道，验证码整行隐藏。
   */
  const regDialogEl = document.getElementById('account-register-dialog');
  const regFormEl = document.getElementById('register-dialog-form');
  const regEmailEl = document.getElementById('register-dialog-email');
  const regCodeEl = document.getElementById('register-dialog-code');
  const regCodeFieldEl = document.getElementById('register-dialog-code-field');
  const regSendEl = document.getElementById('register-dialog-send');
  const regPasswordEl = document.getElementById('register-dialog-password');
  const regConfirmEl = document.getElementById('register-dialog-confirm');
  const regSubmitEl = document.getElementById('register-dialog-submit');
  const regMessageEl = document.getElementById('register-dialog-message');

  // 注册要不要过验证码。两种环境**都要**——本机原先跳过，等于本地永远
  // 测不到线上那条注册路。现在只有「码从哪来」不同。
  let registerNeedsCode = true;
  // 码的来源：'email'（线上，去邮箱抄）/ 'inline'（本机，直接显示在弹窗上）。
  let registerCodeChannel = 'email';
  let registerMode = 'cloud';
  // 发码拿到的 verification_id。它是验码的凭据，不是邮箱，刷新即失效——
  // 所以只放在内存里，不落到 localStorage。
  let registerVerificationId = '';
  let registerCooldown = 0;
  let registerCooldownTimer = null;

  function regMessage(text, kind) {
    if (!regMessageEl) return;
    regMessageEl.textContent = text || '';
    regMessageEl.classList.toggle('is-error', kind === 'error');
    regMessageEl.classList.toggle('is-ok', kind === 'ok');
  }

  function resetRegisterCooldown() {
    if (registerCooldownTimer) { clearInterval(registerCooldownTimer); registerCooldownTimer = null; }
    registerCooldown = 0;
    if (regSendEl) {
      regSendEl.disabled = false;
      regSendEl.textContent = '获取验证码';
    }
  }

  function startRegisterCooldown() {
    if (!regSendEl) return;
    registerCooldown = 60;
    regSendEl.disabled = true;
    regSendEl.textContent = registerCooldown + ' 秒后重发';
    registerCooldownTimer = setInterval(() => {
      registerCooldown -= 1;
      if (registerCooldown <= 0) {
        clearInterval(registerCooldownTimer);
        registerCooldownTimer = null;
        registerCooldown = 0;
        regSendEl.disabled = false;
        regSendEl.textContent = '获取验证码';
        return;
      }
      regSendEl.textContent = registerCooldown + ' 秒后重发';
    }, 1000);
  }

  function openRegisterDialog() {
    if (!regDialogEl) return;
    regDialogEl.hidden = false;
    // 记账体和滚动锁：弹窗开着时底下的设置抽屉不该跟着滚。
    // 关闭时按原值恢复，不能无条件写回 ''——那会把页面自己的 overflow
    // 设置抹掉（聊天页在移动端是锁住的）。
    regDialogEl.dataset.prevOverflow = document.body.style.overflow || '';
    document.body.style.overflow = 'hidden';
    regMessage('');
    // 打开时把上个账号的邮箱带进去：用户刚从「添加账号」切过来，
    // 那个邮箱往往就是他想注册的那一个。
    if (regEmailEl && !regEmailEl.value && addEmailEl) {
      regEmailEl.value = (addEmailEl.value || '').trim();
    }
    // 验证码行两种环境都要显示，差别只在码从哪来。放在这里而不是初始化时
    // 一次定死，是因为 /api/auth/accounts 可能比首次打开更晚返回。
    if (regCodeFieldEl) regCodeFieldEl.hidden = !registerNeedsCode;
    const hint = regDialogEl.querySelector('.register-dialog-head p');
    if (hint) hint.textContent = registerCodeChannel === 'inline'
      ? '点击获取验证码，验证码会显示在此窗口。'
      : '验证码将发送到你的邮箱。';
    hideInlineCode();
    if (regSubmitEl) { regSubmitEl.disabled = false; regSubmitEl.textContent = '注册并切换'; }
    if (regEmailEl) regEmailEl.focus({ preventScroll: true });
  }

  function closeRegisterDialog() {
    if (!regDialogEl || regDialogEl.hidden) return;
    regDialogEl.hidden = true;
    document.body.style.overflow = regDialogEl.dataset.prevOverflow || '';
    // 清掉凭据：verification_id 一次一用，留着只会让下一次注册拿着过期的 id
    // 去验码，报出来的错跟真实原因完全无关。
    registerVerificationId = '';
    if (regEmailEl) regEmailEl.value = '';
    if (regCodeEl) regCodeEl.value = '';
    if (regPasswordEl) regPasswordEl.value = '';
    if (regConfirmEl) regConfirmEl.value = '';
    // 内联显示的验证码也必须清掉：它是可用的凭据，留在 DOM 里，
    // 任何能读到这个页面的人都能拿它去注册那个邮箱。
    hideInlineCode();
    regMessage('');
    resetRegisterCooldown();
  }

  function bindRegisterDialog() {
    if (!regDialogEl) return;
    regDialogEl.querySelectorAll('[data-register-close]').forEach(el => {
      el.addEventListener('click', closeRegisterDialog);
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !regDialogEl.hidden) closeRegisterDialog();
    });
    // 两个眼睛按钮：和登录页同一套 data-password-toggle 语义，但作用域
    // 限定在弹窗内，避免动到登录页那批同名按钮。
    regDialogEl.querySelectorAll('[data-register-password-toggle]').forEach(button => {
      button.addEventListener('click', () => {
        const target = document.getElementById(button.dataset.registerPasswordToggle);
        if (!target) return;
        const visible = button.getAttribute('aria-pressed') !== 'true';
        target.type = visible ? 'text' : 'password';
        const label = (visible ? '隐藏' : '显示') + (button.dataset.passwordName || '密码');
        button.setAttribute('aria-pressed', String(visible));
        button.setAttribute('aria-label', label);
        button.title = label;
      });
    });
  }

  if (regSendEl) {
    regSendEl.addEventListener('click', async () => {
      if (registerCooldown > 0) return;
      const email = (regEmailEl?.value || '').trim();
      if (!email) { regMessage('请先填写邮箱。', 'error'); regEmailEl?.focus(); return; }
      regSendEl.disabled = true;
      regSendEl.textContent = '发送中…';
      regMessage(registerCodeChannel === 'inline' ? '正在生成验证码…' : '正在发送验证码…');
      try {
        const data = await api('/api/auth/send-code', {
          method: 'POST',
          body: JSON.stringify({ email, purpose: 'login' }),
        });
        registerVerificationId = data.verification_id || '';
        // 邮箱已注册时上游也会发码（防止枚举账号），但这里要提前说清楚，
        // 不然用户填完密码才发现「这个邮箱已经有了」，白走一遍流程。
        if (data.existing_user) {
          regMessage('这个邮箱已经注册过了。关掉弹窗，在上一栏输入密码直接添加即可。', 'error');
          regSendEl.disabled = false;
          regSendEl.textContent = '获取验证码';
          return;
        }
        // 本机没有邮件通道，码是服务端随响应带回来的，必须显示出来——
        // 不显示的话用户无从得知这串数字是什么，注册会卡死在这一步。
        if (data.code) {
          showInlineCode(data.code);
          regMessage(data.message || '验证码已生成，请填入下面输入框。', 'ok');
          if (regCodeEl) regCodeEl.focus();
        } else {
          regMessage(data.message || '验证码已发送，请查收邮箱。', 'ok');
          if (regCodeEl) regCodeEl.focus();
        }
        startRegisterCooldown();
      } catch (error) {
        regMessage(error.message || '验证码发送失败，请稍后重试。', 'error');
        regSendEl.disabled = false;
        regSendEl.textContent = '获取验证码';
      }
    });
  }

  /* 把本机验证码显示在弹窗上。
   *
   * 单独一块区域而不是塞进消息行：消息行是「一句话反馈」，随时会被
   * 下一次操作覆盖掉；验证码要能一直看着抄，两者生命周期不同。
   * 同时给一个「填入」按钮，省掉手抄 6 位数字出错再对半天的来回。
   */
  function showInlineCode(code) {
    const box = document.getElementById('register-dialog-inline-code');
    const valueEl = document.getElementById('register-dialog-inline-value');
    if (!box || !valueEl) return;
    valueEl.textContent = code;
    box.hidden = false;
  }

  function hideInlineCode() {
    const box = document.getElementById('register-dialog-inline-code');
    const valueEl = document.getElementById('register-dialog-inline-value');
    if (box) box.hidden = true;
    if (valueEl) valueEl.textContent = '';
  }

  // 「填入」按钮：本机验证码就摆在屏幕上，还让用户手抄 6 位数字是没必要的
  // 出错来源（抄错一位就要排查半天，其实只是看花了眼）。
  const regInlineFillEl = document.getElementById('register-dialog-inline-fill');
  if (regInlineFillEl) {
    regInlineFillEl.addEventListener('click', () => {
      const valueEl = document.getElementById('register-dialog-inline-value');
      const code = (valueEl?.textContent || '').trim();
      if (!code || !regCodeEl) return;
      regCodeEl.value = code;
      regCodeEl.focus();
    });
  }

  if (regFormEl) {
    regFormEl.addEventListener('submit', async event => {
      event.preventDefault();
      const email = (regEmailEl?.value || '').trim();
      const password = regPasswordEl?.value || '';
      const confirm = regConfirmEl?.value || '';
      const code = (regCodeEl?.value || '').trim();
      if (!email) { regMessage('请填写邮箱。', 'error'); regEmailEl?.focus(); return; }
      if (registerNeedsCode && !registerVerificationId) {
        regMessage('请先点击「获取验证码」。', 'error');
        return;
      }
      if (registerNeedsCode && !/^\d{4,8}$/.test(code)) {
        // 文案按码的来源分：本机的码就显示在按钮下面，说「邮件里的」
        // 会让用户去翻一个根本不会有的邮箱。
        regMessage(registerCodeChannel === 'inline'
          ? '请填写上方显示的验证码。'
          : '请填写邮件里的验证码。', 'error');
        regCodeEl?.focus();
        return;
      }
      if (password.length < 8) {
        regMessage('密码至少 8 位。', 'error');
        regPasswordEl?.focus();
        return;
      }
      // 前端先比一次是为了少打一趟网络；真正的一致性判断在服务端，
      // 因为前端校验随时可以被绕过。
      if (password !== confirm) { regMessage('两次输入的密码不一致。', 'error'); return; }
      regMessage('');
      if (regSubmitEl) { regSubmitEl.disabled = true; regSubmitEl.textContent = '正在注册…'; }
      try {
        await api('/api/auth/accounts/register', {
          method: 'POST',
          body: JSON.stringify({
            email, password, confirm_password: confirm,
            verification_id: registerVerificationId, code,
          }),
        });
        // 服务端已把新账号设为当前，整页重载让全站数据（项目/对话/余额）跟着换
        location.reload();
      } catch (error) {
        regMessage(error.message || '注册失败，请稍后重试。', 'error');
        if (regSubmitEl) { regSubmitEl.disabled = false; regSubmitEl.textContent = '注册并切换'; }
      }
    });
  }

  bindRegisterDialog();

  ownKeySave.addEventListener('click', async () => {
    const key = ownKeyInput.value.trim();
    ownKeyMessage.textContent = '';
    if (!key) { ownKeyMessage.textContent = '请先粘贴密钥。'; return; }
    ownKeySave.disabled = true;
    ownKeySave.textContent = '保存中…';
    try {
      await api('/api/credits/key', { method: 'POST', body: JSON.stringify({ key }) });
      ownKeyMessage.textContent = '已保存。之后的调用会走你自己的账户。';
      await refresh();
    } catch (error) {
      ownKeyMessage.textContent = error.message;
    } finally {
      ownKeySave.disabled = false;
      ownKeySave.textContent = '保存';
    }
  });

  /* 用 TokenDance 授权（OAuth S256 PKCE）
   *
   * 比粘贴 key 好在两点：用户不用手抄一长串密钥，而且可以自己
   * 在授权页设定有效期和消费限额——万一泄露，损失有上限。
   *
   * code_verifier 由服务端生成并暂存，前端只拿到授权页地址，
   * 所以这里做的是"跳过去"，不是"自己换 key"。
   */
  ownKeyOauth.addEventListener('click', async () => {
    ownKeyMessage.textContent = '';
    ownKeyOauth.disabled = true;
    const original = ownKeyOauth.textContent;
    ownKeyOauth.textContent = '正在准备授权…';
    try {
      const data = await api('/api/credits/oauth/start', {
        method: 'POST',
        body: JSON.stringify({ key_name: 'Traily 研迹', expiration: 'never' }),
      });
      // 记住发起时的 state，回调页处理完回到这里时能提示得具体一点
      try { sessionStorage.setItem('sra.oauth.state', data.state); } catch (_) {}
      // 用整页跳转而不是弹窗：授权页需要用户在浏览器地址栏里看到
      // 确实是 tokendance.space，这是安全感的来源
      location.href = data.authorize_url;
    } catch (error) {
      ownKeyMessage.textContent = error.message;
      ownKeyOauth.disabled = false;
      ownKeyOauth.textContent = original;
    }
  });

  ownKeyReconcile.addEventListener('click', reconcile);
  ownKeyTopup.addEventListener('click', () => {
    ownKeyTopupPanel.hidden = !ownKeyTopupPanel.hidden;
    if (!ownKeyTopupPanel.hidden) {
      ownKeyTopupStatus.textContent = '';
      ownKeyTopupAmount.focus();
    }
  });
  ownKeyTopupCreate.addEventListener('click', createTopup);

  // 设置面板之外，公开一个读取所选模型的入口，供其他脚本调用
  /* ===== 自定义模型接口（任意 OpenAI 兼容端点） =====
   *
   * 三个操作对应后端三个端点，语义刻意分开：
   *   POST   /api/models/endpoint/probe  只测试，不保存
   *   POST   /api/models/endpoint        测试通过才保存
   *   DELETE /api/models/endpoint        移除
   *
   * 「仅测试连通性」是必须有的：用户可能只想确认某个地址能不能用，
   * 还不打算换掉当前配置。如果只有「保存」一个按钮，他要么不敢试，
   * 要么试一次就把现有配置覆盖了。
   */
  const epStatus = document.getElementById('endpoint-status');
  const epBaseUrl = document.getElementById('ep-base-url');
  const epApiKey = document.getElementById('ep-api-key');
  const epModel = document.getElementById('ep-model');
  const epTools = document.getElementById('ep-tools');
  const epVision = document.getElementById('ep-vision');
  const epReasoning = document.getElementById('ep-reasoning');
  const epProtocol = document.getElementById('ep-protocol');
  const epProtocolHint = document.getElementById('ep-protocol-hint');
  const epSave = document.getElementById('ep-save');
  const epTest = document.getElementById('ep-test');
  const epRemove = document.getElementById('ep-remove');
  const epMessage = document.getElementById('ep-message');

  let endpointState = null;

  function epPayload() {
    return {
      base_url: epBaseUrl.value.trim(),
      api_key: epApiKey.value.trim(),
      model: epModel.value.trim(),
      label: '',
      tools: epTools.checked,
      vision: epVision.checked,
      reasoning: epReasoning.checked,
      protocol: epProtocol.value,
    };
  }

  function epNotify(text, kind) {
    if (!epMessage) return;
    epMessage.textContent = text || '';
    epMessage.className = 'credit-hint' + (kind ? ' is-' + kind : '');
  }

  function epSetBusy(busy, label) {
    [epSave, epTest, epRemove].forEach(btn => { if (btn) btn.disabled = busy; });
    if (epSave) epSave.textContent = busy && label === 'save' ? '测试中…' : '保存并测试';
    if (epTest) epTest.textContent = busy && label === 'test' ? '测试中…' : '仅测试连通性';
  }

  function paintEndpoint() {
    if (!epStatus) return;
    epStatus.textContent = '';
    if (endpointState) {
      const chip = document.createElement('span');
      chip.className = 'own-key-chip';
      chip.textContent = endpointState.label
        ? `已接入：${endpointState.label}`
        : `已接入：${endpointState.model || '自定义接口'}`;
      epStatus.append(chip);
      // 已保存时把地址和模型回填进输入框，用户想改某一项直接改，
      // 不用重新把整份配置再敲一遍。密钥不回填，只提示已保存。
      epBaseUrl.value = endpointState.base_url || '';
      epModel.value = endpointState.model || '';
      epTools.checked = !!endpointState.tools;
      epVision.checked = !!endpointState.vision;
      epReasoning.checked = !!endpointState.reasoning;
      epProtocol.value = endpointState.protocol || 'chat';
      epApiKey.value = '';
      epApiKey.placeholder = endpointState.masked
        ? `已保存 ${endpointState.masked}，填新值可覆盖`
        : '输入你的 API Key';
      epRemove.hidden = false;
    } else {
      epStatus.textContent = '当前未接入自定义接口。';
      epApiKey.placeholder = '输入你的 API Key';
      epRemove.hidden = true;
    }
    epProtocolHint.hidden = epProtocol.value !== 'responses';
    epProtocolHint.textContent = epProtocol.value === 'responses'
      ? '本系统尚未适配 Responses API 的请求结构，选它会在保存时被拒绝。'
      : '';
  }

  async function loadEndpoint() {
    if (!epStatus) return;
    try {
      const data = await api('/api/models/endpoint');
      endpointState = data.endpoint || null;
      paintEndpoint();
    } catch (_) {
      // 未登录时静默：登录页没有这个面板
    }
  }

  async function epRun(mode) {
    const body = epPayload();
    // 已保存过、只是改地址或模型时，key 输入框是空的（我们从不回填明文）。
    // 这时不该报"API Key 不能为空"，而是提示用户重新填——静默拿旧 key
    // 去测一个改了地址的配置，测出来的结果和实际保存的也会不一致。
    if (!body.api_key && endpointState) {
      epNotify('修改配置需要重新填写 API Key（已保存的密钥不会回显）。', 'error');
      epApiKey.focus();
      return;
    }
    if (!body.base_url) { epNotify('请填写接口地址。', 'error'); epBaseUrl.focus(); return; }
    if (!body.model) { epNotify('请填写模型名称。', 'error'); epModel.focus(); return; }
    if (!body.api_key) { epNotify('请填写 API Key。', 'error'); epApiKey.focus(); return; }

    epSetBusy(true, mode);
    epNotify(mode === 'save' ? '正在测试接口连通性…' : '正在测试…');
    try {
      if (mode === 'test') {
        const result = await api('/api/models/endpoint/probe', {
          method: 'POST', body: JSON.stringify(body),
        });
        epNotify(result.ok
          ? `连通正常 · ${result.latency_ms}ms · 实际请求 ${result.normalized_base_url}`
          : `测试未通过：${result.detail}`, result.ok ? 'ok' : 'error');
      } else {
        const result = await api('/api/models/endpoint', {
          method: 'POST', body: JSON.stringify(body),
        });
        endpointState = result.endpoint || null;
        epApiKey.value = '';
        paintEndpoint();
        epNotify(`已保存，连通正常（${result.probe?.latency_ms ?? '?'}ms）。之后的对话会走这个接口。`, 'ok');
        // 计费模式变了，徽章要立刻改口径（从「科研点 N」变成「自有接口」）
        await refresh();
      }
    } catch (error) {
      epNotify(error.message, 'error');
    } finally {
      epSetBusy(false);
    }
  }

  if (epSave) epSave.addEventListener('click', () => epRun('save'));
  if (epTest) epTest.addEventListener('click', () => epRun('test'));
  if (epRemove) {
    epRemove.addEventListener('click', async () => {
      if (!confirm('移除后对话会回退到 TokenDance 密钥或本站科研点，确定吗？')) return;
      epSetBusy(true);
      try {
        await api('/api/models/endpoint', { method: 'DELETE' });
        endpointState = null;
        epBaseUrl.value = '';
        epModel.value = '';
        epApiKey.value = '';
        epTools.checked = epVision.checked = epReasoning.checked = false;
        epProtocol.value = 'chat';
        paintEndpoint();
        epNotify('已移除自定义接口。', 'ok');
        await refresh();
      } catch (error) {
        epNotify(error.message, 'error');
      } finally {
        epSetBusy(false);
      }
    });
  }
  if (epProtocol) epProtocol.addEventListener('change', paintEndpoint);

  window.SRA_CREDITS = {
    refresh,
    open: openDrawer,
    selectedModel,
    // 带计费的对话入口：其他模块要调模型时统一走这里，不要直连 /api/chat
    chat: async (payload) => {
      const body = Object.assign({}, payload);
      if (!body.model) body.model = selectedModel();
      if (!body.session_id) body.session_id = sessionId();
      return api('/api/chat', { method: 'POST', body: JSON.stringify(body) });
    },
  };

  // 登录态变化后重新拉一次余额。
  // local-auth 在有 BroadcastChannel 时不写 localStorage，所以这里同时听自定义事件，
  // 否则换了账号徽章还显示上一个人的点数。
  window.addEventListener('sra-account-changed', event => {
    const user = event.detail || null;
    const signedIn = !!user && user.id !== 'local' && user.id !== 'public';
    badge.hidden = !signedIn;
    // 不再显示 manage（密钥按钮）：侧栏只留科研点数值得看一眼，密钥属于
    // 低频配置项，进设置面板改就够了。元素本身保留在 DOM 里是为了兼容
    // 旧测试和已有选择器，硬删会让那些地方在 document.getElementById 上拿到 null。
    manage.hidden = true;
    modelsLoaded = false;
    if (signedIn) refresh();
  });
  window.addEventListener('storage', event => {
    if (event.key && event.key.includes('account-event')) refresh();
  });

  // 兜底：本脚本可能在账号已就绪之后才执行（缓存、defer、二次挂载都可能造成），
  // 那样 sra-account-changed 已经过去了，徽章会一直停在「科研点 --」。
  // 所以这里主动看一次当前登录态，有账号就立刻拉余额。
  if (window.SRA_USER && window.SRA_USER.id
      && window.SRA_USER.id !== 'local' && window.SRA_USER.id !== 'public') {
    refresh();
    // 从 OAuth 回调页带回来的标记：提示授权已生效，并自动打开抽屉
    let justAuthorized = false;
    try {
      justAuthorized = sessionStorage.getItem('sra.oauth.done') === '1';
      if (justAuthorized) sessionStorage.removeItem('sra.oauth.done');
    } catch (_) { /* 隐私模式下 sessionStorage 可能不可用 */ }
    if (justAuthorized) {
      const hint = document.getElementById('own-key-message');
      if (hint) hint.textContent = '授权已生效，已切换为使用你自己的 TokenDance 账户。';
      openDrawer();
    }
  }
})();
