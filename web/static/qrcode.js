/* 极简二维码渲染器（纯前端，无外部依赖）。
 *
 * 为什么自己写而不是引 qrcode.js
 * -----------------------------
 * 整个前端是零构建的静态资源，站点还要能在内网/离线环境跑。为了一个
 * 支付二维码去引一个 npm 包 + CDN 地址，等于给"能不能打开页面"加了一个
 * 外部依赖。这里只实现**字节模式（byte mode）+ 纠错级别 M + 版本 1–10**，
 * 覆盖 URL 长度到 213 字节，充值二维码（几百字符以内）完全够用。
 *
 * 只做编码不做美化：不变量是「能被微信/支付宝扫出来」，
 * 所以掩码评分、格式信息、版本信息都按规范实现，不做"简化版"。
 */
(() => {
  'use strict';

  // 纠错级别 M 的分块结构，按版本 1..10。
  // 每项 = [每块纠错码字数, [[块数, 每块数据码字数], ...]]
  // v8 起出现**混合分块**（同一版本里两种块的数据长度不同），
  // 早期版本用扁平列表写死会在 v8 上把 39 个码字的块当成 38，编码整段错位。
  const ECC_M = {
    1: [10, [[1, 16]]],
    2: [16, [[1, 28]]],
    3: [26, [[1, 44]]],
    4: [18, [[2, 32]]],
    5: [24, [[2, 43]]],
    6: [16, [[4, 27]]],
    7: [18, [[4, 31]]],
    8: [22, [[2, 38], [2, 39]]],
    9: [22, [[3, 36], [2, 37]]],
    10: [26, [[4, 43], [1, 44]]],
  };
  // 各版本总码字数（含纠错）
  const TOTAL_CODEWORDS = {
    1: 26, 2: 44, 3: 70, 4: 100, 5: 134,
    6: 172, 7: 196, 8: 242, 9: 292, 10: 346,
  };

  // ===== GF(256) 运算（Reed-Solomon 需要）=====
  const EXP = new Uint8Array(512);
  const LOG = new Uint8Array(256);
  (function initGf() {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      EXP[i] = x;
      LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d; // 生成多项式 x^8+x^4+x^3+x^2+1
    }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return EXP[LOG[a] + LOG[b]];
  }

  function rsGenerator(degree) {
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      // 乘以 (x - α^i)
      const next = new Array(poly.length + 1).fill(0);
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], EXP[i]);
      }
      poly = next;
    }
    return poly;
  }

  function rsRemainder(data, degree) {
    const gen = rsGenerator(degree);
    const result = new Array(degree).fill(0);
    for (const byte of data) {
      const factor = byte ^ result[0];
      result.shift();
      result.push(0);
      for (let i = 0; i < degree; i++) {
        result[i] ^= gfMul(gen[i + 1], factor);
      }
    }
    return result;
  }

  // ===== 位流 =====
  class BitBuffer {
    constructor() { this.bits = []; }
    put(value, length) {
      for (let i = length - 1; i >= 0; i--) this.bits.push((value >>> i) & 1);
    }
    get length() { return this.bits.length; }
  }

  // 展开成「每块数据码字数」的扁平列表，v1–v7 每块等长，v8+ 可能两种长度
  function blockSizes(version) {
    const sizes = [];
    for (const [count, size] of ECC_M[version][1]) {
      for (let i = 0; i < count; i++) sizes.push(size);
    }
    return sizes;
  }

  function totalDataCodewords(version) {
    return blockSizes(version).reduce((a, b) => a + b, 0);
  }

  function chooseVersion(byteLength) {
    for (let v = 1; v <= 10; v++) {
      // 头部 = 4 位模式指示符 + 8 位字符计数；字节模式按整字节算容量，
      // 所以可用字节数 = (总数据位数 - 12) / 8 向下取整。
      const capacity = Math.floor((totalDataCodewords(v) * 8 - 4 - 8) / 8);
      if (byteLength <= capacity) return v;
    }
    return 0;
  }

  function buildCodewords(text, version) {
    const bytes = new TextEncoder().encode(text);
    const totalData = totalDataCodewords(version);
    const buffer = new BitBuffer();
    buffer.put(0x4, 4);              // 字节模式指示符
    buffer.put(bytes.length, 8);     // 字符计数
    for (const b of bytes) buffer.put(b, 8);

    // 终止符（最多 4 个 0），随后补零到字节边界
    const capacityBits = totalData * 8;
    const terminator = Math.min(4, capacityBits - buffer.length);
    buffer.put(0, terminator);
    while (buffer.length % 8 !== 0) buffer.bits.push(0);

    const dataBytes = [];
    for (let i = 0; i < buffer.length; i += 8) {
      let byte = 0;
      for (let j = 0; j < 8; j++) byte = (byte << 1) | buffer.bits[i + j];
      dataBytes.push(byte);
    }
    // 填充码字 0xEC / 0x11 交替
    const pads = [0xEC, 0x11];
    let padIndex = 0;
    while (dataBytes.length < totalData) {
      dataBytes.push(pads[padIndex++ % 2]);
    }

    // 分块计算纠错码，再按块交织
    const sizes = blockSizes(version);
    const eccPerBlock = ECC_M[version][0];
    const blocks = [];
    let offset = 0;
    for (const size of sizes) {
      const blockData = dataBytes.slice(offset, offset + size);
      offset += size;
      blocks.push({ data: blockData, ecc: rsRemainder(blockData, eccPerBlock) });
    }

    const result = [];
    const maxDataLen = Math.max(...blocks.map(b => b.data.length));
    for (let i = 0; i < maxDataLen; i++) {
      for (const block of blocks) {
        if (i < block.data.length) result.push(block.data[i]);
      }
    }
    for (let i = 0; i < eccPerBlock; i++) {
      for (const block of blocks) result.push(block.ecc[i]);
    }
    return result;
  }

  // ===== 矩阵布局 =====
  function makeMatrix(version) {
    const size = version * 4 + 17;
    const modules = Array.from({ length: size }, () => new Array(size).fill(false));
    const reserved = Array.from({ length: size }, () => new Array(size).fill(false));

    function setFn(x, y, dark) {
      modules[y][x] = dark;
      reserved[y][x] = true;
    }

    // 定位图形（三个角）
    function finder(cx, cy) {
      for (let dy = -4; dy <= 4; dy++) {
        for (let dx = -4; dx <= 4; dx++) {
          const x = cx + dx, y = cy + dy;
          if (x < 0 || y < 0 || x >= size || y >= size) continue;
          const dist = Math.max(Math.abs(dx), Math.abs(dy));
          setFn(x, y, dist !== 2 && dist !== 4);
        }
      }
    }
    finder(3, 3); finder(size - 4, 3); finder(3, size - 4);

    // 定时图形
    for (let i = 8; i < size - 8; i++) {
      setFn(i, 6, i % 2 === 0);
      setFn(6, i, i % 2 === 0);
    }

    // 校正图形（版本 2 起）
    if (version >= 2) {
      const align = alignmentPositions(version);
      for (const ax of align) {
        for (const ay of align) {
          // 跳过与定位图形重叠的三个角
          if ((ax === 6 && ay === 6) || (ax === 6 && ay === size - 7)
              || (ax === size - 7 && ay === 6)) continue;
          for (let dy = -2; dy <= 2; dy++) {
            for (let dx = -2; dx <= 2; dx++) {
              const dist = Math.max(Math.abs(dx), Math.abs(dy));
              setFn(ax + dx, ay + dy, dist !== 1);
            }
          }
        }
      }
    }

    // 预留格式信息区（先占位，稍后写真实值）
    for (let i = 0; i < 9; i++) {
      if (!reserved[8][i]) setFn(i, 8, false);
      if (!reserved[i][8]) setFn(8, i, false);
    }
    for (let i = 0; i < 8; i++) {
      setFn(size - 1 - i, 8, false);
      setFn(8, size - 1 - i, false);
    }
    setFn(8, size - 8, true); // 固定暗模块

    // 版本信息（版本 7 起）
    if (version >= 7) {
      let rem = version;
      for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
      const bits = (version << 12) | rem;
      for (let i = 0; i < 18; i++) {
        const bit = ((bits >>> i) & 1) === 1;
        const a = size - 11 + (i % 3), b = Math.floor(i / 3);
        setFn(a, b, bit);
        setFn(b, a, bit);
      }
    }
    return { size, modules, reserved };
  }

  function alignmentPositions(version) {
    if (version === 1) return [];
    const size = version * 4 + 17;
    const count = Math.floor(version / 7) + 2;
    const step = Math.ceil((version * 4 + 4) / (count * 2 - 2)) * 2;
    const result = [6];
    for (let pos = size - 7; result.length < count; pos -= step) result.splice(1, 0, pos);
    return result.sort((a, b) => a - b);
  }

  function maskPattern(index, x, y) {
    switch (index) {
      case 0: return (x + y) % 2 === 0;
      case 1: return y % 2 === 0;
      case 2: return x % 3 === 0;
      case 3: return (x + y) % 3 === 0;
      case 4: return (Math.floor(y / 2) + Math.floor(x / 3)) % 2 === 0;
      case 5: return ((x * y) % 2) + ((x * y) % 3) === 0;
      case 6: return (((x * y) % 2) + ((x * y) % 3)) % 2 === 0;
      default: return (((x + y) % 2) + ((x * y) % 3)) % 2 === 0;
    }
  }

  function placeData(version, codewords, maskIndex) {
    const { size, modules, reserved } = makeMatrix(version);
    let bitIndex = 0;
    let upward = true;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5; // 跳过竖排定时图形所在列
      for (let vert = 0; vert < size; vert++) {
        const y = upward ? size - 1 - vert : vert;
        for (let col = 0; col < 2; col++) {
          const x = right - col;
          if (reserved[y][x]) continue;
          let dark = false;
          if (bitIndex < codewords.length * 8) {
            dark = ((codewords[bitIndex >>> 3] >>> (7 - (bitIndex & 7))) & 1) === 1;
          }
          bitIndex++;
          if (maskPattern(maskIndex, x, y)) dark = !dark;
          modules[y][x] = dark;
        }
      }
      upward = !upward;
    }
    return { size, modules };
  }

  function drawFormat(modules, size, maskIndex) {
    // 纠错级别 M 的编码是 00
    const data = (0 << 3) | maskIndex;
    let rem = data;
    for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    const bits = ((data << 10) | rem) ^ 0x5412;
    const bit = i => ((bits >>> i) & 1) === 1;

    // 第一份：绕左上角定位图形，沿第 8 列向上、再沿第 8 行向左。
    // 注意坐标是 (列, 行)：写成 (行, 列) 会让格式区整体错位，
    // 扫出来的结果仍然是"能识别但解码出错"，比直接报错更难查。
    for (let i = 0; i <= 5; i++) modules[i][8] = bit(i);
    modules[7][8] = bit(6);
    modules[8][8] = bit(7);
    modules[8][7] = bit(8);
    for (let i = 9; i < 15; i++) modules[8][14 - i] = bit(i);

    // 第二份：右上角一行 + 左下角一列
    for (let i = 0; i < 8; i++) modules[8][size - 1 - i] = bit(i);
    for (let i = 8; i < 15; i++) modules[size - 15 + i][8] = bit(i);

    modules[size - 8][8] = true; // 固定暗模块，任何版本都必须是暗的
  }

  function penalty(modules, size) {
    let score = 0;
    // 规则 1：同色连续 5 个以上
    for (let y = 0; y < size; y++) {
      let run = 1;
      for (let x = 1; x < size; x++) {
        if (modules[y][x] === modules[y][x - 1]) {
          run++;
        } else {
          if (run >= 5) score += 3 + (run - 5);
          run = 1;
        }
      }
      if (run >= 5) score += 3 + (run - 5);
    }
    for (let x = 0; x < size; x++) {
      let run = 1;
      for (let y = 1; y < size; y++) {
        if (modules[y][x] === modules[y - 1][x]) {
          run++;
        } else {
          if (run >= 5) score += 3 + (run - 5);
          run = 1;
        }
      }
      if (run >= 5) score += 3 + (run - 5);
    }
    // 规则 2：2x2 同色块
    for (let y = 0; y < size - 1; y++) {
      for (let x = 0; x < size - 1; x++) {
        const c = modules[y][x];
        if (c === modules[y][x + 1] && c === modules[y + 1][x] && c === modules[y + 1][x + 1]) {
          score += 3;
        }
      }
    }
    // 规则 3：类定位图形（1:1:3:1:1）——影响扫码识别率，必须计入
    const pattern1 = [true, false, true, true, true, false, true, false, false, false, false];
    const pattern2 = [false, false, false, false, true, false, true, true, true, false, true];
    function matches(line, start, pattern) {
      for (let i = 0; i < 11; i++) if (line[start + i] !== pattern[i]) return false;
      return true;
    }
    for (let y = 0; y < size; y++) {
      const line = modules[y];
      for (let x = 0; x <= size - 11; x++) {
        if (matches(line, x, pattern1) || matches(line, x, pattern2)) score += 40;
      }
    }
    for (let x = 0; x < size; x++) {
      const line = modules.map(row => row[x]);
      for (let y = 0; y <= size - 11; y++) {
        if (matches(line, y, pattern1) || matches(line, y, pattern2)) score += 40;
      }
    }
    // 规则 4：暗模块比例偏离 50%
    let dark = 0;
    for (const row of modules) for (const cell of row) if (cell) dark++;
    const ratio = Math.abs((dark * 100) / (size * size) - 50);
    score += Math.floor(ratio / 5) * 10;
    return score;
  }

  function encode(text) {
    const bytes = new TextEncoder().encode(text);
    const version = chooseVersion(bytes.length);
    if (!version) throw new Error('内容过长，无法生成二维码（上限约 200 字节）');
    const codewords = buildCodewords(text, version);

    // 8 种掩码都试一遍，选罚分最低的——不评分也能扫，但边缘情况会失败
    let best = null;
    for (let mask = 0; mask < 8; mask++) {
      const { size, modules } = placeData(version, codewords, mask);
      drawFormat(modules, size, mask);
      const score = penalty(modules, size);
      if (!best || score < best.score) best = { score, size, modules };
    }
    return best;
  }

  function render(text, canvas, options = {}) {
    const result = encode(text);
    const { size, modules } = result;
    const scale = options.scale || 4;
    const quiet = options.quiet == null ? 4 : options.quiet;
    const total = (size + quiet * 2) * scale;
    canvas.width = total;
    canvas.height = total;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = options.background || '#ffffff';
    ctx.fillRect(0, 0, total, total);
    ctx.fillStyle = options.foreground || '#000000';
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        if (!modules[y][x]) continue;
        ctx.fillRect((x + quiet) * scale, (y + quiet) * scale, scale, scale);
      }
    }
    return { size, version: (size - 17) / 4 };
  }

  window.SRA_QR = { render, encode };
})();
