/* 设备级偏好需在首屏绘制和 local-auth.js 接管存储之前读取。
 * data-theme 始终为实际配色，跟随系统时也能复用手动主题的所有样式。 */
(function () {
  'use strict';

  var STORAGE_KEY = 'sra.theme';
  var THEMES = ['warm', 'white', 'green', 'classic', 'dark', 'system'];
  var DEFAULT_THEME = 'warm';
  var systemDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)');

  function isTheme(value) {
    return THEMES.indexOf(value) !== -1;
  }

  /* ---- 在原型被替换之前抓住原生读写 ----
   *
   * 必须放在 IIFE 顶部、任何其他代码之前执行：本文件是 <head> 里的同步脚本，
   * 而 local-auth.js 在 </body> 前才加载，所以此刻拿到的就是原生实现。
   * 即使某天加载顺序变了（比如有人给这里加了 defer），下面的探测会发现
   * 写入被吞掉，于是退化成「仅本次会话生效」——切换器仍然可用，
   * 只是刷新后回到默认值，而不是彻底失效。 */
  var nativeGet = null;
  var nativeSet = null;
  var persistent = false;

  (function captureNative() {
    try {
      var proto = Storage.prototype;
      var get = proto.getItem;
      var set = proto.setItem;
      var remove = proto.removeItem;

      // 探针：写进去、读回来、再删掉。走不通就说明拿到的不是能用的实现
      // （隐私模式、存储被策略禁用等），那就只在内存里记。
      var probeKey = '__sra_theme_probe__';
      set.call(window.localStorage, probeKey, '1');
      var readBack = get.call(window.localStorage, probeKey);
      remove.call(window.localStorage, probeKey);

      if (readBack === '1') {
        nativeGet = get;
        nativeSet = set;
        persistent = true;
      }
    } catch (_) {
      persistent = false;
    }
  })();

  // 存储不可用时，至少要保证本次会话内能切
  var memoryFallback = null;

  function readStored() {
    if (persistent) {
      try {
        var value = nativeGet.call(window.localStorage, STORAGE_KEY);
        if (isTheme(value)) return value;
        return null;
      } catch (_) { /* 落到下面的内存兜底 */ }
    }
    return isTheme(memoryFallback) ? memoryFallback : null;
  }

  function writeStored(value) {
    memoryFallback = value;
    if (!persistent) return;
    try {
      nativeSet.call(window.localStorage, STORAGE_KEY, value);
    } catch (_) {
      persistent = false;
    }
  }

  var preference = readStored() || DEFAULT_THEME;

  function currentTheme() {
    return preference;
  }

  function effectiveTheme() {
    if (preference !== 'system') return preference;
    return systemDark && systemDark.matches ? 'dark' : 'white';
  }

  function render() {
    var theme = effectiveTheme();
    document.documentElement.setAttribute('data-theme', theme);
    document.documentElement.style.colorScheme = theme === 'dark' ? 'dark' : 'light';
  }

  function notify() {
    render();
    window.dispatchEvent(new CustomEvent('sra-theme-changed', { detail: effectiveTheme() }));
  }

  function applyTheme(theme) {
    preference = isTheme(theme) ? theme : DEFAULT_THEME;
    writeStored(preference);
    notify();
    return preference;
  }

  render();
  function onSystemChange() {
    if (preference === 'system') notify();
  }
  if (systemDark) {
    if (systemDark.addEventListener) systemDark.addEventListener('change', onSystemChange);
    else if (systemDark.addListener) systemDark.addListener(onSystemChange);
  }
  function bindOptions() {
    var buttons = document.querySelectorAll('[data-theme-option]');
    if (!buttons.length) return;

    function paint() {
      var active = currentTheme();
      var hint = document.getElementById('theme-hint');
      if (hint) {
        var status = active === 'system'
          ? '随系统明暗自动切换，当前为' + (effectiveTheme() === 'dark' ? '暗色' : '纯白') + '。'
          : '切换后立即生效，偏好保存在本设备。';
        hint.textContent = persistent ? status : '浏览器存储不可用，本次选择仅在当前页面生效。';
      }
      Array.prototype.forEach.call(buttons, function (button) {
        var checked = button.getAttribute('data-theme-option') === active;
        button.setAttribute('aria-checked', checked ? 'true' : 'false');
        // 单选语义：tabindex 只留在当前选中项上，方向键切换才有意义
        button.tabIndex = checked ? 0 : -1;
      });
    }

    Array.prototype.forEach.call(buttons, function (button) {
      button.addEventListener('click', function () {
        applyTheme(button.getAttribute('data-theme-option'));
      });
    });

    var group = document.querySelector('[data-theme-group]');
    if (group) {
      group.addEventListener('keydown', function (event) {
        var index = THEMES.indexOf(currentTheme());
        var cols = getComputedStyle(group).gridTemplateColumns.split(' ').length;
        switch (event.key) {
          case 'ArrowLeft': index--; break;
          case 'ArrowRight': index++; break;
          case 'ArrowUp': index -= cols; break;
          case 'ArrowDown': index += cols; break;
          case 'Home': index = 0; break;
          case 'End': index = THEMES.length - 1; break;
          default: return;
        }
        event.preventDefault();
        var next = buttons[(index + THEMES.length) % THEMES.length];
        applyTheme(next.getAttribute('data-theme-option'));
        next.focus();
      });
    }

    window.addEventListener('sra-theme-changed', paint);
    paint();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindOptions);
  } else {
    bindOptions();
  }

  window.SRA_THEME = {
    get: currentTheme,
    effective: effectiveTheme,
    set: function (theme) { return applyTheme(theme); },
    themes: THEMES.slice(),
    // 存储是否真的写进了 localStorage（false = 仅本次会话有效），
    // 排查问题或以后做「重置外观」时可以看这个
    isPersistent: function () { return persistent; }
  };
})();
