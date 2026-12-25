/* 验证「设置 → 账号 → ＋ 添加账号」这条 UI 路径确实可用。
 *
 * 这次修的就是这个功能：后端 /api/auth/accounts/add 在 cloud 模式下会 404，
 * 而按钮不按模式隐藏。本脚本走 accounts 模式验证 UI 链路本身没坏
 * （cloud 分支由 tests/test_cloud_add_account.py 用 mock 云端覆盖）。
 *
 * 只点真实的按钮、填真实的输入框，不直接 fetch 接口——否则测的就不是
 * 「用户能不能用」而是「接口通不通」。
 */
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const base = 'http://127.0.0.1:8077';
const shots = path.resolve('docs/add-account-fix');

async function login(page, email, password) {
  await page.goto(base);
  // 三个视图（login/register/forgot）各有一个 input[name=email]，
  // 必须限定在可见的登录视图里，否则 strict mode 直接报「4 个元素」。
  const view = page.locator('.account-view[data-view="login"]');
  await view.locator('input[name=email]').fill(email);
  await view.locator('input[name=password]').fill(password);
  await view.getByRole('button', {name: '登录'}).click();
  await page.locator('.app').waitFor({state: 'visible'});
}

async function openSettingsAccount(page) {
  // 右上角齿轮按钮。抽屉本身是 #credit-drawer（历史 id，现在承载整个设置）。
  await page.locator('#settings-entry').click();
  await page.locator('#credit-drawer').waitFor({state: 'visible'});
}

(async () => {
  fs.mkdirSync(shots, {recursive: true});
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  const context = await browser.newContext({viewport: {width: 1280, height: 900}});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));

  try {
    await login(page, 'tester-a@example.com', 'browser acceptance A');
    await openSettingsAccount(page);

    // 关键断言 1：按钮存在且可见（线上这个按钮也是可见的，正是它点了 404）
    const addBtn = page.locator('#settings-add-account');
    await addBtn.waitFor({state: 'visible'});
    assert.equal(await addBtn.isVisible(), true, '「＋ 添加账号」按钮不可见');

    await addBtn.click();
    await page.locator('#settings-add-form').waitFor({state: 'visible'});

    // 关键断言 2：内联表单能填、能提交
    await page.locator('#settings-add-email').fill('tester-b@example.com');
    await page.locator('#settings-add-password').fill('browser acceptance B');

    // 关键断言 3：提交后不发生 404，而是真的换到了新账号
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().includes('/api/auth/accounts/add'), {timeout: 15000}),
      page.locator('#settings-add-submit').click(),
    ]);
    assert.equal(response.status(), 200,
      `添加账号返回 ${response.status()}，应该是 200`);

    await page.waitForLoadState('load');
    await page.waitForFunction(
      () => document.querySelector('#account-email')?.textContent?.includes('tester-b'),
      {timeout: 15000});
    console.log('✓ 已切换到 tester-b@example.com');

    // 关键断言 4：原账号还在切换列表里，没有把自己挤掉
    await openSettingsAccount(page);
    await page.locator('#settings-accounts-list').waitFor({state: 'visible'});
    const others = await page.locator('.settings-account-row-email').allTextContents();
    console.log('切换列表:', others);
    assert.ok(others.some(t => t.includes('tester-a')),
      `原账号 tester-a 不在切换列表里：${JSON.stringify(others)}`);

    await page.screenshot({path: path.join(shots, 'add-account-switched.png')});

    // 关键断言 5：能切回去
    await page.locator('.settings-account-row').filter({hasText: 'tester-a'}).click();
    await page.waitForFunction(
      () => document.querySelector('#account-email')?.textContent?.includes('tester-a'),
      {timeout: 15000});
    console.log('✓ 已切回 tester-a@example.com');

    // 只拦「本次改动引入」的错误。
    //
    // `NAVIGATION.shortcuts` 这条是**既有缺陷**，与账号功能无关：仅登录、
    // 不做任何账号操作也会报（已实测）。成因是 research-navigation.js 被
    // 标成 data-account-script 延迟加载，而 app.js 在模块顶层就注册了
    // 键盘监听并直接读 NAVIGATION.shortcuts，此时该全局尚未定义。
    // 结果是数字键 1-9 导航和帮助面板失效——不影响登录/注册/添加账号，
    // 但确实是个真 bug，已记进 DEVLOG 待办，不在本次修复范围。
    const unexpected = errors.filter(e => !/shortcuts/.test(e));
    assert.deepEqual(unexpected, [], '页面有 JS 错误: ' + unexpected.join('; '));
    if (errors.length) console.log('（已知既有问题，已忽略）', errors[0]);
    console.log('ALL OK');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error('FAILED:', error.message); process.exit(1); });
