#!/usr/bin/env python3
"""使用本机 Chrome (Playwright) 验证团队 IdP (OIDC + PKCE) 登录、WebRTC 实时撤权断流、接手、退出登录与边界隔离。"""
from __future__ import annotations
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright


def raw_http(url: str, *, method: str = "GET", headers: dict | None = None, payload: dict | None = None):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")


def main():
    if len(sys.argv) != 4:
        raise SystemExit("用法: shared_idp_browser.py PROXY_URL REVOKE_TOKEN REPORT_JSON")
    proxy_url, revoke_token, report_arg = sys.argv[1:4]
    report_path = Path(report_arg)
    if report_path.exists():
        raise FileExistsError(report_path)

    result = {"url": proxy_url, "checks": [], "ok": False}

    # 1. Spoofed header & internal control endpoint boundary checks
    code_unauth, _ = raw_http(proxy_url + "/session", headers={"X-CF-Verified-User": "admin"})
    assert code_unauth == 401, f"expected 401 on spoofed /session, got {code_unauth}"
    code_ctrl, _ = raw_http(
        proxy_url + "/auth/revoke",
        method="POST",
        headers={"X-CF-Proxy-Control": "1"},
        payload={"user": "alpha"},
    )
    assert code_ctrl == 403, f"expected 403 on external /auth/revoke, got {code_ctrl}"
    result["checks"].extend(["spoofed_header_rejected_401", "internal_control_path_blocked_403"])

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server"])
        try:
            def idp_login(username: str):
                ctx = browser.new_context()
                page = ctx.new_page()
                page.goto(proxy_url)
                page.locator("#idp-username").wait_for(timeout=15000)
                page.locator("#idp-username").fill(username)
                page.locator("#idp-submit").click()
                page.locator("#device").wait_for(state="visible", timeout=15000)
                assert page.locator("#identity").text_content() == username
                assert page.locator("#logout").is_visible() is True
                assert page.locator("#login").is_visible() is False
                return ctx, page

            def acquire_media(page):
                page.locator("#acquire").click()
                page.wait_for_function(
                    """() => {
                        const v = document.querySelector("video");
                        const text = document.querySelector("#connection")?.textContent || "";
                        return v && v.readyState >= 2 && text.includes("输入已就绪") && text.includes("已解码");
                    }""",
                    timeout=45000,
                )

            ctx_alpha, page_alpha = idp_login("alpha")
            ctx_bravo, page_bravo = idp_login("bravo")
            ctx_admin, page_admin = idp_login("admin")

            assert page_alpha.locator("#admin").is_visible() is False
            assert page_admin.locator("#admin").is_visible() is True
            assert isinstance(page_admin.evaluate("() => rpc('files')"), list)
            alpha_files_denied = page_alpha.evaluate("() => rpc('files').then(() => false, () => true)")
            assert alpha_files_denied is True
            result["checks"].append("oidc_pkce_login_and_role_mapping")

            # 2. Alpha acquires live Android 16 WebRTC video + input channel; Bravo queues
            t0 = time.monotonic()
            acquire_media(page_alpha)
            result["alphaFirstMediaMs"] = round((time.monotonic() - t0) * 1000)

            page_bravo.locator("#enqueue").click()
            page_bravo.wait_for_function("() => rpc('status').then(s => s.position === 1)", timeout=10000)
            result["checks"].append("alpha_live_webrtc_and_bravo_queued")

            # 3. Real-time IdP backchannel revocation of alpha while actively streaming WebRTC!
            t_rev = time.monotonic()
            code_rev, body_rev = raw_http(
                proxy_url + "/auth/backchannel-revoke",
                method="POST",
                headers={"Authorization": f"Bearer {revoke_token}"},
                payload={"user": "alpha", "reason": "team_offboarding"},
            )
            assert code_rev == 200 and json.loads(body_rev)["ok"] is True, (code_rev, body_rev)

            page_alpha.wait_for_function(
                """() => {
                    const devHidden = document.querySelector("#device").hidden;
                    const loginHidden = document.querySelector("#login").hidden;
                    const vidCleared = document.querySelector("video").srcObject === null;
                    const msg = document.querySelector("#message")?.textContent || "";
                    return devHidden && loginHidden && vidCleared && msg.length > 0;
                }""",
                timeout=10000,
            )
            result["revocationTearDownMs"] = round((time.monotonic() - t_rev) * 1000)

            alpha_post_status = page_alpha.evaluate(
                "async () => (await fetch('/session', {redirect: 'manual'})).status"
            )
            assert alpha_post_status == 401, alpha_post_status
            result["checks"].append("mid_stream_revocation_killed_ws_webrtc_and_cookie")

            # 4. Bravo immediately sees device free and acquires live WebRTC video + input!
            page_bravo.wait_for_function(
                "() => rpc('status').then(s => !s.owner && s.position === 1)", timeout=10000
            )
            acquire_media(page_bravo)
            assert page_bravo.evaluate("() => rpc('status').then(s => s.mine)") is True
            result["checks"].append("handoff_to_bravo_after_alpha_revocation")

            # 5. Bravo clicks #logout -> redirected through /auth/logout to IdP end_session_endpoint!
            page_bravo.locator("#logout").click()
            page_bravo.locator("#idp-ended").wait_for(timeout=15000)
            page_admin.wait_for_function(
                "() => rpc('status').then(s => !s.owner && s.waiting === 0)", timeout=10000
            )
            result["checks"].append("idp_logout_released_lease_and_cleared_session")
            result["ok"] = True
        except Exception as exc:
            result["error"] = str(exc)
            raise
        finally:
            browser.close()
            report_path.parent.mkdir(parents=True, exist_ok=True)
            with report_path.open("x", encoding="utf-8") as out:
                json.dump(result, out, ensure_ascii=False, indent=2)
                out.write("\n")


if __name__ == "__main__":
    main()
