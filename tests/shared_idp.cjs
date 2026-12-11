// 验证团队 IdP (OIDC + PKCE) 登录、WebRTC 串流中实时后台撤权、接手、IdP 退出登录与内部边界隔离。
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const {chromium} = require("playwright");

async function main() {
  const [proxyUrl, revokeToken, reportPath] = process.argv.slice(2);
  if (!proxyUrl || !revokeToken || !reportPath) {
    throw new Error("用法: node tests/shared_idp.cjs PROXY_URL REVOKE_TOKEN REPORT_JSON");
  }
  const browser = await chromium.launch({channel: "chrome", args: ["--no-proxy-server"]});
  const result = {url: proxyUrl, checks: [], ok: false};

  async function idpLogin(context, username) {
    const page = await context.newPage();
    await page.goto(proxyUrl);
    await page.locator("#idp-username").waitFor({timeout: 15000});
    await page.locator("#idp-username").fill(username);
    await page.locator("#idp-submit").click();
    await page.locator("#device").waitFor({state: "visible", timeout: 15000});
    assert.equal(await page.locator("#identity").textContent(), username);
    assert.equal(await page.locator("#logout").isVisible(), true);
    assert.equal(await page.locator("#login").isVisible(), false);
    return page;
  }

  async function acquireMedia(page) {
    await page.locator("#acquire").click();
    await page.waitForFunction(() => {
      const v = document.querySelector("video");
      const text = document.querySelector("#connection")?.textContent || "";
      return v && v.readyState >= 2 && text.includes("输入已就绪") && text.includes("已解码");
    }, null, {timeout: 45000});
  }

  try {
    // 1. Verify header spoofing & internal endpoint boundary isolation before login
    const unauthSession = await fetch(proxyUrl + "/session", {
      headers: {"X-CF-Verified-User": "admin"},
      redirect: "manual",
    });
    assert.equal(unauthSession.status, 401);
    const externalCtrl = await fetch(proxyUrl + "/auth/revoke", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-CF-Proxy-Control": "1"},
      body: JSON.stringify({user: "alpha"}),
      redirect: "manual",
    });
    assert.equal(externalCtrl.status, 403);
    result.checks.push("spoofed_header_rejected_401", "internal_control_path_blocked_403");

    // 2. Two isolated browser contexts sign in through OIDC + PKCE as alpha and bravo; third signs in as admin
    const ctxAlpha = await browser.newContext();
    const ctxBravo = await browser.newContext();
    const ctxAdmin = await browser.newContext();

    const pageAlpha = await idpLogin(ctxAlpha, "alpha");
    const pageBravo = await idpLogin(ctxBravo, "bravo");
    const pageAdmin = await idpLogin(ctxAdmin, "admin");
    assert.equal(await pageAlpha.locator("#admin").isVisible(), false);
    assert.equal(await pageAdmin.locator("#admin").isVisible(), true);
    assert(Array.isArray(await pageAdmin.evaluate(() => rpc("files"))));
    await assert.rejects(() => pageAlpha.evaluate(() => rpc("files")));
    result.checks.push("oidc_pkce_login_and_role_mapping");

    // 3. Alpha acquires live Android 16 WebRTC video + input channel; Bravo queues up
    const tAcquire = performance.now();
    await acquireMedia(pageAlpha);
    result.alphaFirstMediaMs = Math.round(performance.now() - tAcquire);

    await pageBravo.locator("#enqueue").click();
    await pageBravo.waitForFunction(() => rpc("status").then(s => s.position === 1));
    result.checks.push("alpha_live_webrtc_and_bravo_queued");

    // 4. Trigger real-time IdP backchannel revocation of alpha mid-stream!
    const tRevoke = performance.now();
    const revResp = await fetch(proxyUrl + "/auth/backchannel-revoke", {
      method: "POST",
      headers: {
        "Authorization": "Bearer " + revokeToken,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({user: "alpha", reason: "team_offboarding"}),
    });
    assert.equal(revResp.status, 200);
    const revJson = await revResp.json();
    assert.equal(revJson.ok, true);

    // Alpha's active WebSocket + WebRTC stream must terminate immediately without exposing local token form!
    await pageAlpha.waitForFunction(() => {
      const devHidden = document.querySelector("#device").hidden;
      const loginHidden = document.querySelector("#login").hidden;
      const vidCleared = document.querySelector("video").srcObject === null;
      const msg = document.querySelector("#message")?.textContent || "";
      return devHidden && loginHidden && vidCleared && msg.length > 0;
    }, null, {timeout: 10000});
    result.revocationTearDownMs = Math.round(performance.now() - tRevoke);

    // Alpha's revoked cookie can no longer access /session (returns 401)
    const alphaPostRevokeStatus = await pageAlpha.evaluate(async () => {
      const r = await fetch("/session", {redirect: "manual"});
      return r.status;
    });
    assert.equal(alphaPostRevokeStatus, 401);
    result.checks.push("mid_stream_revocation_killed_ws_webrtc_and_cookie");

    // 5. Bravo at queue head immediately sees device released and acquires live WebRTC video + input!
    await pageBravo.waitForFunction(() => rpc("status").then(s => !s.owner && s.position === 1));
    await acquireMedia(pageBravo);
    assert.equal((await pageBravo.evaluate(() => rpc("status"))).mine, true);
    result.checks.push("handoff_to_bravo_after_alpha_revocation");

    // 6. Bravo clicks #logout -> redirected through /auth/logout to IdP end_session_endpoint (#idp-ended), releasing lease!
    await pageBravo.locator("#logout").click();
    await pageBravo.locator("#idp-ended").waitFor({timeout: 15000});
    await pageAdmin.waitForFunction(() => rpc("status").then(s => !s.owner && s.waiting === 0));
    result.checks.push("idp_logout_released_lease_and_cleared_session");

    result.ok = true;
  } catch (err) {
    result.error = err.message;
    throw err;
  } finally {
    await browser.close();
    await fs.writeFile(reportPath, JSON.stringify(result, null, 2) + "\n", {flag: "wx"});
  }
}

main().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
