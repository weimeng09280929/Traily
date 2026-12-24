/* 对话页内嵌的模型切换器。
 *
 * 单独一个文件，理由和 credits.js 一样：不往已经很长的 app.js / credits.js
 * 里塞。它只负责「在输入框上方就地换模型」，计费与钱包仍归 credits.js。
 *
 * 与既有实现的约定：
 *   - 选中的模型存在 localStorage 的 sra.selectedModel（credits.js 读同一个键）
 *   - 切换后派发 sra-model-changed，让 credits.js 的抽屉单选同步勾上
 *   - 反过来监听同一个事件，别人改了这边也要跟着变
 *
 * 只写一次存储、只派一次事件，避免两边互相触发形成回环。
 */
(() => {
  const root = document.getElementById('rg-model');
  const button = document.getElementById('rg-model-btn');
  const label = document.getElementById('rg-model-label');
  const menu = document.getElementById('rg-model-menu');
  if (!root || !button || !label || !menu) return;

  const MODEL_KEY = 'sra.selectedModel';
  const TIER_ORDER = ['flagship', 'balanced', 'fast'];
  // 「自动」的取值，与后端 tokendance_catalog.AUTO_MODEL_ID 保持一致
  const AUTO_ID = 'auto';

  let models = [];
  let defaultId = '';
  let autoMeta = null;   // 后端下发的「自动」文案，避免前端硬编码一份
  let open = false;
  let loaded = false;

  /* 没存过值 = 还没选过 = 用「自动」。
   *
   * 这里必须返回 AUTO_ID 而不是空串：空串在本文件里会让 isAuto() 为假、
   * 按钮显示成默认模型名，而设置抽屉里勾的却是「自动」——同一个新用户，
   * 两处显示两种状态，看着就像选择没生效。
   *
   * 真正发请求时 auto 会交给后端 resolve_auto 处理，不会被当成模型编号。 */
  const selectedId = () => localStorage.getItem(MODEL_KEY) || AUTO_ID;

  const isAuto = () => selectedId() === AUTO_ID;

  function currentModel() {
    const id = selectedId();
    if (id === AUTO_ID) return null;   // 自动不是一个真实模型，由 paintLabel 单独处理
    return models.find((m) => m.id === id)
      || models.find((m) => m.id === defaultId)
      || models[0]
      || null;
  }

  /* 按钮上只放名字。价格放到展开后的菜单里——收起来的时候塞一长串
     「x 点 / 1K token」会把输入条撑得很挤，手机上尤其难看。 */
  function paintLabel() {
    if (isAuto()) {
      label.textContent = (autoMeta && autoMeta.label) || '自动';
      root.dataset.tier = 'auto';
      button.disabled = !models.length;
      return;
    }
    const model = currentModel();
    label.textContent = model ? model.label : '默认模型';
    root.dataset.tier = model ? model.tier : '';
    // 模型没加载出来时不该让用户点开一个空菜单
    button.disabled = !models.length;
  }

  /* 「自动」项固定放在菜单最上面，和模型分组之间用分隔线隔开。
     它在视觉上必须明显不是「某一个模型」——否则用户会以为系统里真有个
     叫「自动」的模型，看到下方模型的单价与它对不上时会产生疑惑。 */
  function buildAutoItem() {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'rg-model-item rg-model-item-auto';
    item.setAttribute('role', 'option');
    item.setAttribute('aria-selected', isAuto() ? 'true' : 'false');
    if (isAuto()) item.classList.add('is-active');

    const name = document.createElement('span');
    name.className = 'rg-model-item-name';
    name.textContent = (autoMeta && autoMeta.label) || '自动';

    const note = document.createElement('span');
    note.className = 'rg-model-item-price';
    note.textContent = (autoMeta && autoMeta.note) || '基于任务调用最适配模型';

    item.append(name, note);
    item.addEventListener('click', () => {
      choose(AUTO_ID);
      close();
    });
    return item;
  }

  function paintMenu() {
    menu.textContent = '';
    if (!models.length) {
      const empty = document.createElement('div');
      empty.className = 'rg-model-empty';
      empty.textContent = '暂无可选模型';
      menu.appendChild(empty);
      return;
    }
    // 自动置顶：它是最省心的选项，不该埋在三十个模型名后面
    menu.appendChild(buildAutoItem());
    const divider = document.createElement('div');
    divider.className = 'rg-model-divider';
    menu.appendChild(divider);

    const active = currentModel();
    const byTier = new Map();
    models.forEach((m) => {
      if (!byTier.has(m.tier)) byTier.set(m.tier, []);
      byTier.get(m.tier).push(m);
    });
    TIER_ORDER.forEach((tier) => {
      const list = byTier.get(tier);
      if (!list) return;
      const group = document.createElement('div');
      group.className = 'rg-model-group';
      const title = document.createElement('div');
      title.className = 'rg-model-group-title';
      title.textContent = list[0].tier_label || tier;
      group.appendChild(title);

      list.forEach((model) => {
        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'rg-model-item';
        item.setAttribute('role', 'option');
        const isActive = active && active.id === model.id;
        item.setAttribute('aria-selected', isActive ? 'true' : 'false');
        if (isActive) item.classList.add('is-active');

        const name = document.createElement('span');
        name.className = 'rg-model-item-name';
        name.textContent = model.label;

        const price = document.createElement('span');
        price.className = 'rg-model-item-price';
        // 单位用「1K token」不用「千 token」：小字号下「千」「干」难分。
        price.textContent = `${model.credits_per_k} 点 / 1K token`;

        item.append(name, price);
        item.addEventListener('click', () => {
          choose(model.id);
          close();
        });
        group.appendChild(item);
      });
      menu.appendChild(group);
    });
  }

  function choose(id) {
    const previous = selectedId();
    if (previous === id) return;
    localStorage.setItem(MODEL_KEY, id);
    paintLabel();
    // 重新画一次菜单，否则再打开时「自动」那行的 is-active 还是旧的
    if (open) paintMenu();
    // credits.js 的抽屉单选靠这个事件同步；它自己不会再派发回来。
    window.dispatchEvent(new CustomEvent('sra-model-changed', { detail: id }));
  }

  function openMenu() {
    if (open || !models.length) return;
    open = true;
    paintMenu();
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    root.classList.add('is-open');
    // 打开时把当前项滚进视野：模型多的时候当前选中的常常在下面
    const active = menu.querySelector('.rg-model-item.is-active');
    if (active && active.scrollIntoView) {
      active.scrollIntoView({ block: 'nearest' });
    }
  }

  function close() {
    if (!open) return;
    open = false;
    menu.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    root.classList.remove('is-open');
  }

  async function load() {
    if (loaded) return;
    try {
      const response = await fetch('/api/models', {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) return;
      const data = await response.json();
      models = Array.isArray(data.models) ? data.models : [];
      defaultId = data.default || '';
      autoMeta = data.auto || null;
      loaded = true;
      paintLabel();
      if (open) paintMenu();
    } catch (_) {
      // 模型清单拉不到就保持「默认模型」，不打断对话主流程
    }
  }

  button.addEventListener('click', (event) => {
    event.stopPropagation();
    open ? close() : openMenu();
  });

  document.addEventListener('click', (event) => {
    if (open && !root.contains(event.target)) close();
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && open) {
      close();
      button.focus();
    }
  });

  // credits.js 里换模型时，这边的按钮文字要跟着变
  window.addEventListener('sra-model-changed', paintLabel);

  // 首次进入对话页就开始预热，避免点开才发现是空的
  load();
})();
