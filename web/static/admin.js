/* 管理后台前端。所有权限判定都在服务端，这里的隐藏只是不让普通用户看到死按钮。 */
(function () {
  'use strict';

  var csrf = '';
  var current = null;        // 当前操作的目标用户
  var currentPanel = 'users';

  // ---------- 基础 ----------

  function $(id) { return document.getElementById(id); }

  function toast(message, isError) {
    var el = $('toast');
    el.textContent = message;
    el.className = 'toast' + (isError ? ' error' : '');
    el.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { el.hidden = true; }, 3200);
  }

  /* 统一请求：自动带 CSRF、自动把错误 detail 抛出来。
     管理接口失败时用户最想知道「为什么没成功」，所以不吞错误信息。 */
  async function api(path, options) {
    var opts = options || {};
    var headers = Object.assign({ 'Accept': 'application/json' }, opts.headers || {});
    if (opts.body) headers['Content-Type'] = 'application/json';
    if (csrf) headers['X-SRA-CSRF'] = csrf;
    var response = await fetch(path, {
      method: opts.method || 'GET',
      headers: headers,
      credentials: 'same-origin',
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    var data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok) {
      var detail = (data && data.detail) || ('请求失败（' + response.status + '）');
      if (typeof detail !== 'string') detail = JSON.stringify(detail);
      throw new Error(detail);
    }
    return data;
  }

  function fmtTime(seconds) {
    if (!seconds) return '—';
    var d = new Date(seconds * 1000);
    if (isNaN(d)) return '—';
    return d.toLocaleString('zh-CN', {
      hour12: false, month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit',
    });
  }

  function fmtNum(n) {
    return (n == null ? 0 : n).toLocaleString('zh-CN');
  }

  function fmtCny(n) {
    if (typeof n !== 'number' || !isFinite(n)) return '—';
    return n >= 1 ? '¥' + n.toFixed(2) : '¥' + n.toFixed(4);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  // ---------- 概览 ----------

  async function loadOverview() {
    try {
      var data = await api('/api/admin/overview');
      $('stat-users').textContent = fmtNum(data.users);
      $('stat-balance').textContent = fmtCny(data.total_balance_cny);
      $('stat-spent').textContent = fmtCny(data.total_spent_cny);
      $('stat-projects').textContent = fmtNum(data.projects);
    } catch (error) {
      toast(error.message, true);
    }
  }

  // ---------- 用户列表 ----------

  async function loadUsers() {
    var query = $('user-search').value.trim();
    try {
      var data = await api('/api/admin/users?q=' + encodeURIComponent(query) + '&limit=200');
      var body = $('user-rows');
      body.textContent = '';
      $('user-empty').hidden = data.items.length > 0;

      data.items.forEach(function (user) {
        var tr = document.createElement('tr');

        var tdEmail = el('td', 'email', user.email);
        if (user.is_admin) tdEmail.appendChild(el('span', 'tag tag-admin', '管理员'));
        tr.appendChild(tdEmail);

        tr.appendChild(el('td', 'num', fmtNum(user.balance)));
        tr.appendChild(el('td', 'num', fmtNum(user.spent)));
        tr.appendChild(el('td', 'num', fmtNum(user.project_count)));

        var tdState = document.createElement('td');
        tdState.appendChild(el('span', user.disabled ? 'tag tag-disabled' : 'tag tag-normal',
          user.disabled ? '已禁用' : '正常'));
        tr.appendChild(tdState);

        var tdActions = document.createElement('td');
        var wrap = el('div', 'row-actions');

        var grantBtn = el('button', 'primary', '发放点数');
        grantBtn.type = 'button';
        grantBtn.addEventListener('click', function () { openGrant(user); });
        wrap.appendChild(grantBtn);

        var detailBtn = el('button', null, '详情');
        detailBtn.type = 'button';
        detailBtn.addEventListener('click', function () { openDetail(user.email); });
        wrap.appendChild(detailBtn);

        tdActions.appendChild(wrap);
        tr.appendChild(tdActions);
        body.appendChild(tr);
      });
    } catch (error) {
      toast(error.message, true);
    }
  }

  // ---------- 发放科研点 ----------

  function openGrant(user) {
    current = user;
    $('grant-target').textContent = user.email + ' · 当前 ' + fmtNum(user.balance) + ' 点';
    $('grant-amount').value = '';
    $('grant-reason').value = '';
    $('grant-hint').textContent = '';
    $('grant-hint').className = 'dialog-hint';
    $('grant-dialog').showModal();
  }

  $('quick-amounts').addEventListener('click', function (event) {
    var btn = event.target.closest('button[data-amount]');
    if (!btn) return;
    var field = $('grant-amount');
    var delta = parseInt(btn.dataset.amount, 10);
    var base = parseInt(field.value, 10);
    // 快捷按钮是「在现有输入上累加」，方便连点几次 1000
    field.value = isNaN(base) ? delta : base + delta;
  });

  $('grant-cancel').addEventListener('click', function () { $('grant-dialog').close(); });

  $('grant-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    if (!current) return;
    var amount = parseInt($('grant-amount').value, 10);
    var reason = $('grant-reason').value.trim();
    if (isNaN(amount) || amount === 0) {
      $('grant-hint').textContent = '数量必须是正整数（发放）或负整数（扣回）';
      $('grant-hint').className = 'dialog-hint error';
      return;
    }
    if (!reason) {
      $('grant-hint').textContent = '请填写原因，审计日志需要它';
      $('grant-hint').className = 'dialog-hint error';
      return;
    }
    try {
      var data = await api('/api/admin/grant', {
        method: 'POST',
        body: { email: current.email, amount: amount, reason: reason },
      });
      $('grant-dialog').close();
      toast(current.email + ' 余额 ' + fmtNum(data.balance) + ' 点');
      await Promise.all([loadUsers(), loadOverview()]);
    } catch (error) {
      $('grant-hint').textContent = error.message;
      $('grant-hint').className = 'dialog-hint error';
    }
  });

  // ---------- 用户详情 ----------

  async function openDetail(email) {
    try {
      var data = await api('/api/admin/users/' + encodeURIComponent(email));
      current = data.user;
      $('detail-email').textContent = data.user.email;
      $('detail-meta').textContent =
        '余额 ' + fmtNum(data.user.balance) + ' 点（' + fmtCny(data.user.balance_cny) + '） · 累计已用 ' +
        fmtNum(data.spent) + ' 点 · 注册于 ' + fmtTime(data.user.created_at);
      $('detail-hint').textContent = '';

      var ledgerBox = $('detail-ledger');
      ledgerBox.textContent = '';
      if (!data.ledger.length) {
        ledgerBox.appendChild(el('div', 'mini-empty', '还没有流水'));
      } else {
        data.ledger.forEach(function (row) {
          var line = el('div', 'mini-row');
          var label = row.reason === 'call' ? (row.model || '模型调用')
            : row.reason === 'initial' ? '初始发放'
            : row.reason.indexOf('admin_grant:') === 0 ? '人工调整 · ' + row.reason.slice(12)
            : row.reason;
          line.appendChild(el('span', null, fmtTime(row.created_at) + ' · ' + label));
          line.appendChild(el('span', null, (row.delta > 0 ? '+' : '') + fmtNum(row.delta)));
          ledgerBox.appendChild(line);
        });
      }

      var projectBox = $('detail-projects');
      projectBox.textContent = '';
      if (!data.projects.length) {
        projectBox.appendChild(el('div', 'mini-empty', '没有项目'));
      } else {
        data.projects.forEach(function (pid) {
          projectBox.appendChild(el('div', 'mini-row', pid));
        });
      }

      // 按钮文案跟随当前状态，避免管理员点错方向
      $('detail-toggle-disable').textContent = data.user.disabled ? '启用账号' : '禁用账号';
      $('detail-toggle-disable').className = data.user.disabled ? '' : 'danger';
      $('detail-toggle-admin').textContent = data.user.is_admin ? '撤销管理员' : '授予管理员';

      $('detail-dialog').showModal();
    } catch (error) {
      toast(error.message, true);
    }
  }

  $('detail-close').addEventListener('click', function () { $('detail-dialog').close(); });

  $('detail-toggle-disable').addEventListener('click', async function () {
    if (!current) return;
    var disabling = !current.disabled;
    if (disabling && !confirm('禁用后该账号无法登录，现有会话会全部失效。确定吗？')) return;
    try {
      await api('/api/admin/users/' + encodeURIComponent(current.email) + '/disable', {
        method: 'POST', body: { disabled: disabling },
      });
      toast(current.email + (disabling ? ' 已禁用' : ' 已启用'));
      $('detail-dialog').close();
      await loadUsers();
    } catch (error) {
      $('detail-hint').textContent = error.message;
      $('detail-hint').className = 'dialog-hint error';
    }
  });

  $('detail-toggle-admin').addEventListener('click', async function () {
    if (!current) return;
    var revoking = current.is_admin;
    if (revoking && !confirm('撤销后该账号将无法进入管理后台。确定吗？')) return;
    try {
      await api('/api/admin/users/' + encodeURIComponent(current.email) + '/admin', {
        method: 'POST', body: { disabled: revoking },
      });
      toast(current.email + (revoking ? ' 已撤销管理员' : ' 已授予管理员'));
      $('detail-dialog').close();
      await loadUsers();
    } catch (error) {
      $('detail-hint').textContent = error.message;
      $('detail-hint').className = 'dialog-hint error';
    }
  });

  $('detail-reset-password').addEventListener('click', async function () {
    if (!current) return;
    var password = prompt('输入新密码（至少 8 位，不能是常见弱密码）');
    if (!password) return;
    try {
      await api('/api/admin/users/' + encodeURIComponent(current.email) + '/password', {
        method: 'POST', body: { password: password },
      });
      toast('密码已重置，该用户需要重新登录');
      $('detail-dialog').close();
    } catch (error) {
      $('detail-hint').textContent = error.message;
      $('detail-hint').className = 'dialog-hint error';
    }
  });

  // ---------- 全站流水 ----------

  async function loadLedger() {
    try {
      var data = await api('/api/admin/ledger?limit=100');
      var body = $('ledger-rows');
      body.textContent = '';
      $('ledger-empty').hidden = data.items.length > 0;
      data.items.forEach(function (row) {
        var tr = document.createElement('tr');
        tr.appendChild(el('td', 'time-cell', fmtTime(row.created_at)));
        tr.appendChild(el('td', null, row.email || '（已删除账号）'));
        var tdDelta = el('td', 'num');
        tdDelta.appendChild(el('span', 'ledger-delta ' + (row.delta > 0 ? 'plus' : 'minus'),
          (row.delta > 0 ? '+' : '') + fmtNum(row.delta)));
        tr.appendChild(tdDelta);
        tr.appendChild(el('td', 'ledger-reason', row.reason || ''));
        tr.appendChild(el('td', 'ledger-reason', row.model || '—'));
        body.appendChild(tr);
      });
    } catch (error) {
      toast(error.message, true);
    }
  }

  // ---------- 审计日志 ----------

  var ACTION_LABELS = {
    'credits.grant': '调整科研点',
    'user.disable': '禁用账号',
    'user.enable': '启用账号',
    'user.password_reset': '重置密码',
    'user.grant_admin': '授予管理员',
    'user.revoke_admin': '撤销管理员',
  };

  async function loadAudit() {
    try {
      var data = await api('/api/admin/audit?limit=100');
      var body = $('audit-rows');
      body.textContent = '';
      $('audit-empty').hidden = data.items.length > 0;
      data.items.forEach(function (row) {
        var tr = document.createElement('tr');
        tr.appendChild(el('td', 'time-cell', fmtTime(row.created_at)));
        tr.appendChild(el('td', null, row.actor_email || row.actor_id));
        tr.appendChild(el('td', null, ACTION_LABELS[row.action] || row.action));
        tr.appendChild(el('td', null, row.target_email || '—'));
        tr.appendChild(el('td', 'ledger-reason', row.detail || '—'));
        var change = row.before_state && row.after_state
          ? row.before_state + ' → ' + row.after_state
          : '—';
        tr.appendChild(el('td', 'num', change));
        body.appendChild(tr);
      });
    } catch (error) {
      toast(error.message, true);
    }
  }

  // ---------- 面板切换 ----------

  function showPanel(name) {
    currentPanel = name;
    ['users', 'ledger', 'audit'].forEach(function (key) {
      $('panel-' + key).hidden = key !== name;
    });
    document.querySelectorAll('.admin-nav .nav-button').forEach(function (btn) {
      btn.classList.toggle('active', btn.dataset.panel === name);
    });
    if (name === 'users') loadUsers();
    else if (name === 'ledger') loadLedger();
    else loadAudit();
  }

  document.querySelectorAll('.admin-nav .nav-button').forEach(function (btn) {
    btn.addEventListener('click', function () { showPanel(btn.dataset.panel); });
  });

  // 搜索防抖：每敲一个字就发请求既浪费也会让列表闪烁
  var searchTimer = null;
  $('user-search').addEventListener('input', function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadUsers, 260);
  });
  $('user-refresh').addEventListener('click', function () {
    loadUsers();
    loadOverview();
  });

  // ---------- 启动 ----------

  (async function boot() {
    try {
      var me = await fetch('/api/auth/me', { credentials: 'same-origin' });
      if (me.status === 401) { location.href = '/login'; return; }
      var data = await me.json();
      csrf = data.csrf_token || window.SRA_CSRF || '';
      if (!data.user || !data.user.is_admin) {
        // 前端拦一道只是为了避免普通用户看到空面板；服务端每个接口都会再校验。
        document.querySelector('main').innerHTML =
          '<div class="card"><h2>需要管理员权限</h2>' +
          '<p class="page-intro">这个页面只对管理员开放。如果你认为这是误判，请联系站点维护者。</p>' +
          '<a class="button-link" href="/workspace">返回工作台</a></div>';
        return;
      }
      $('admin-who').textContent = data.user.email;
      await loadOverview();
      await loadUsers();
    } catch (error) {
      toast(error.message, true);
    }
  })();
})();
