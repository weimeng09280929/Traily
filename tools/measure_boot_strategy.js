/* 量化首屏脚本加载的优化幅度。
 *
 * 做法：用真实的服务端响应时间和体积，模拟两种加载策略下
 * 「界面可交互」所需的时间，而不是靠猜。
 *
 * 三个变量决定结论：
 *   1. 并发上限——浏览器对同一 origin 的 HTTP/1.1 连接上限通常是 6，
 *      所以「并行」并不等于全部同时开始，而是排队分批；
 *   2. 单连接带宽——本机环回不受限，真实用户走公网时会变成瓶颈，
 *      所以这里按几档带宽分别算；
 *   3. RTT——每个请求都有一次往返，串行策略下 RTT 会被累加 N 次，
 *      这是串行慢的主因，也是并行收益最大的地方。
 *
 * 用法：node tools/measure_boot_strategy.js
 */
'use strict';

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '..', 'web', 'static');
const INDEX = path.join(STATIC, 'index.html');

// 从 index.html 里取出真实的脚本清单（顺序即页面里的声明顺序）
function readScripts() {
  const html = fs.readFileSync(INDEX, 'utf8');
  const pattern = /data-account-script[^>]*src="([^"]+)"/g;
  const out = [];
  let m;
  while ((m = pattern.exec(html)) !== null) out.push(m[1]);
  return out;
}

function sizeOf(url) {
  const rel = url.replace(/^\/static\//, '');
  const file = path.join(STATIC, rel);
  try {
    return fs.statSync(file).size;
  } catch (_) {
    return 0;
  }
}

/* 页面里带 defer 的同步脚本（qrcode.js、credits.js）。
 * 它们不在 data-account-script 清单里，但同样会占首屏带宽，
 * 所以单独统计：defer 让它们不阻塞 HTML 解析，却仍与首屏脚本争抢
 * 同一条管道，算进「优化前」的串行成本才不失真。 */
function readDeferScripts() {
  const html = fs.readFileSync(INDEX, 'utf8');
  const pattern = /<script[^>]*\bdefer\b[^>]*src="([^"]+)"/g;
  const out = [];
  let m;
  while ((m = pattern.exec(html)) !== null) out.push(m[1]);
  return out;
}

// 与 local-auth.js 的 DEFERRED / FIRST_SCREEN 保持一致
const DEFERRED = [/vendor\/mathjax\//];
const FIRST_SCREEN = [
  /\/static\/app\.js$/, /\/static\/conversation-home\.js$/,
  /\/static\/local-auth\.js$/, /\/static\/conversation-home\.css$/,
];

function classify(scripts) {
  return {
    first: scripts.filter(s => FIRST_SCREEN.some(re => re.test(s))),
    rest: scripts.filter(s => !DEFERRED.some(re => re.test(s))
      && !FIRST_SCREEN.some(re => re.test(s))),
    deferred: scripts.filter(s => DEFERRED.some(re => re.test(s))),
  };
}

/* 模拟串行：一个接一个，每个都付一次完整 RTT + 传输时间。 */
function serialMs(list, { rttMs, mbps }) {
  const bytesPerMs = (mbps * 1024 * 1024) / 8 / 1000;
  let total = 0;
  for (const url of list) {
    const size = sizeOf(url);
    total += rttMs + size / bytesPerMs;
  }
  return total;
}

/* 模拟并行：每批最多 concurrency 个同时跑，批内耗时取最慢那个。 */
function parallelMs(list, { rttMs, mbps, concurrency }) {
  const bytesPerMs = (mbps * 1024 * 1024) / 8 / 1000;
  const durations = list.map(url => rttMs + sizeOf(url) / bytesPerMs);
  durations.sort((a, b) => b - a); // 最长的先发，缩短尾延迟
  let total = 0;
  for (let i = 0; i < durations.length; i += concurrency) {
    const batch = durations.slice(i, i + concurrency);
    total += Math.max(...batch);
  }
  return total;
}

function fmt(ms) {
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`;
}

function main() {
  const scripts = readScripts();
  const deferScripts = readDeferScripts();
  // 串行基线要把 defer 脚本也算进去：改造前它们同样是普通 <script>，
  // 一样阻塞、一样串行。
  const serialBaseline = scripts.concat(deferScripts);
  const groups = classify(scripts);
  const allBytes = serialBaseline.reduce((n, u) => n + sizeOf(u), 0);
  const mathjax = scripts.filter(s => DEFERRED.some(re => re.test(s)));
  const mathjaxBytes = mathjax.reduce((n, u) => n + sizeOf(u), 0);

  console.log('脚本清单');
  console.log(`  总计 ${serialBaseline.length} 个，${(allBytes / 1024 / 1024).toFixed(2)} MB`
    + `（含 defer ${deferScripts.length} 个）`);
  console.log(`  其中 MathJax ${mathjax.length} 个，${(mathjaxBytes / 1024 / 1024).toFixed(2)} MB`
    + `（占 ${(mathjaxBytes / allBytes * 100).toFixed(0)}%）`);
  console.log(`  首屏关键 ${groups.first.length} 个 | 次要 ${groups.rest.length} 个`
    + ` | 延后 ${groups.deferred.length} 个 | defer ${deferScripts.length} 个`);
  console.log();

  // 三档网络：局域网/高速、常见家庭宽带、移动网络
  const nets = [
    { label: '局域网 50Mbps / RTT 5ms', rttMs: 5, mbps: 50 },
    { label: '家庭宽带 20Mbps / RTT 30ms', rttMs: 30, mbps: 20 },
    { label: '移动网络 5Mbps / RTT 80ms', rttMs: 80, mbps: 5 },
  ];
  const concurrency = 6; // 浏览器对同一 origin 的常见并发上限

  console.log(`优化前（串行：${serialBaseline.length} 个脚本一个接一个，总耗时是各脚本之和）`);
  console.log(`优化后（首屏 ${groups.first.length} 个并行，其余模块、defer 与 MathJax 后台加载）`);
  console.log();

  const rows = [];
  for (const net of nets) {
    const before = serialMs(serialBaseline, net);
    // 优化后：首屏那 4 个并行，等到它们到齐就解除「加载中」
    const after = parallelMs(groups.first, { ...net, concurrency });
    rows.push({ net: net.label, before, after, gain: before / after });
  }

  const pad = (s, n) => String(s).padEnd(n);
  console.log(pad('网络条件', 26) + pad('优化前', 12) + pad('优化后', 12) + '提速');
  console.log('-'.repeat(62));
  for (const r of rows) {
    console.log(pad(r.net, 26)
      + pad(fmt(r.before), 12)
      + pad(fmt(r.after), 12)
      + `${r.gain.toFixed(1)}×`);
  }
  console.log();

  // 说明数字的边界：这里算的是「脚本到齐」的墙钟时间，
  // 不含解析执行，也不含首屏渲染本身——那些在两种策略下相同。
  console.log('说明');
  console.log('  仅计脚本传输 + RTT，不含解析执行与渲染（两策略下相同）。');
  console.log(`  「优化后」只计首屏 ${groups.first.length} 个脚本到齐的时间；其余模块、`);
  console.log('  defer 脚本与 MathJax 在后台继续加载，不阻塞界面出现。');
}

main();
