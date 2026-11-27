// 用隔离的浏览器会话验证主动退出、排队取消、控制权和媒体释放。
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const {chromium} = require("playwright");
const {lanChromeArgs} = require("./lan_chrome.cjs");

async function main() {
  const [url, keys, report, cert] = process.argv.slice(2);
  const local = new URL(url).hostname === "127.0.0.1" && new URL(url).protocol === "http:";
  const args = local ? ["--no-proxy-server"] : await lanChromeArgs(url, cert);
  const credentials = await fs.readFile(keys, "utf8");
  const tokens = keys.endsWith(".token") ? {alpha:credentials.trim()} : JSON.parse(credentials);
  const browser = await chromium.launch({channel:"chrome", args});
  const result = {url, checks:[], ok:false};
  async function login(page, name) {
    await page.locator("input[name=token]").fill(tokens[name]);
    await page.getByRole("button", {name:"登录", exact:true}).click();
    await page.locator("#logout").waitFor();
    assert.equal(await page.locator("#identity").textContent(), name);
    assert.equal(await page.locator("#admin").isVisible(), name === "admin");
  }
  async function logout(page) {
    await Promise.all([page.waitForEvent("load"), page.locator("#logout").click()]);
    await page.locator("#login").waitFor();
    assert.equal(await page.locator("#device").isVisible(), false);
    assert.equal(await page.locator("#identity").textContent(), "");
    assert.equal(await page.locator("#diagnostic").textContent(), "");
    assert.equal(await page.locator("#saved option").count(), 0);
    assert.equal(await page.locator("video").evaluate(v => v.srcObject), null);
    assert.equal(await page.evaluate(() => rpc("status").then(() => true, () => false)), false);
  }
  async function acquire(page) {
    await page.locator("#acquire").click();
    await page.waitForFunction(() => document.querySelector("video").readyState >= 2 &&
      document.querySelector("#connection").textContent.includes("输入已就绪"), null, {timeout:45000});
  }
  try {
    const owner = await browser.newPage();
    const next = await browser.newPage();
    await Promise.all([owner.goto(url), next.goto(url)]);
    assert.equal(await owner.locator("#device").isVisible(), false);
    await login(owner, "alpha");
    const initial = await owner.evaluate(() => rpc("status"));
    assert.equal(initial.owner, "");
    assert.equal(initial.waiting, 0);
    assert.equal(await owner.evaluate(() => rpc("files").then(() => true, () => false)), false);
    if (tokens.admin) {
      await login(next, "admin");
      assert(Array.isArray(await next.evaluate(() => rpc("files"))));
      await logout(next);
      result.checks.push("admin_files_and_logout");
    }
    const waiter = tokens.bravo ? "bravo" : "alpha";
    await login(next, waiter);
    await acquire(owner);
    if (tokens.bravo) {
      await next.locator("#enqueue").click();
      await next.waitForFunction(() => rpc("status").then(s => s.position === 1));
      await logout(next);
      await owner.waitForFunction(() => rpc("status").then(s => s.waiting === 0 && s.mine));
      await login(next, waiter);
      result.checks.push("queued_session_removed");
    }
    const started = performance.now();
    await logout(owner);
    await next.waitForFunction(() => rpc("status").then(s => !s.owner));
    result.releaseObservedMs = Math.round(performance.now() - started);
    await acquire(next);
    assert.equal((await next.evaluate(() => rpc("status"))).mine, true);
    await logout(next);
    result.checks.push("anonymous_device_hidden", "user_files_denied", "active_viewer_logout",
                       "next_session_received_video_and_input_channel");
    result.ok = true;
  } catch (error) {
    result.error = error.message;
    throw error;
  } finally {
    await browser.close();
    await fs.writeFile(report, JSON.stringify(result, null, 2) + "\n", {flag:"wx"});
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
