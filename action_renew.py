#!/usr/bin/env python3
"""Lunes Host Multi-Account KeepAlive — Camoufox 版（解决 Turnstile 环境指纹被拒）。"""
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from camoufox.sync_api import Camoufox

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID")
SERVER_URL = os.environ.get("LUNES_SERVER_URL") or ""
LOGIN_URL = os.environ.get("LUNES_LOGIN_URL") or "https://betadash.lunes.host/login"
PROXY_RAW = os.environ.get("LUNES_PROXY") or os.environ.get("HTTP_PROXY") or "socks5://127.0.0.1:40000"
PHOTO_DIR = Path("screenshots")
PHOTO_DIR.mkdir(exist_ok=True)


def log(msg):
    print(msg, flush=True)


def send_tg(message: str, image_path=None):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return
    try:
        if image_path and Path(image_path).exists():
            with open(image_path, "rb") as f:
                requests.post(
                    f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                    data={"chat_id": TG_CHAT_ID, "caption": message, "parse_mode": "Markdown"},
                    files={"photo": f},
                    timeout=30,
                )
        else:
            requests.post(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "Markdown"},
                timeout=20,
            )
    except Exception as e:
        log(f"[Telegram] 发送失败: {e}")


def resolve_proxy():
    if not PROXY_RAW:
        return None
    try:
        u = urlparse(PROXY_RAW)
        host = u.hostname or "127.0.0.1"
        port = u.port or 1080
        sock = socket.create_connection((host, port), timeout=2)
        sock.close()
        proxy = {"server": f"{u.scheme}://{host}:{port}"}
        if u.username:
            proxy["username"] = u.username
        if u.password:
            proxy["password"] = u.password
        log(f"[代理] 使用代理: {proxy['server']}")
        return proxy
    except Exception as e:
        log(f"[代理] {PROXY_RAW} 不可用，改为直连: {e}")
        return None


TOKEN_CHECK_JS = """() => {
    const els = document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
    for (const el of els) { if (el.value && el.value.length > 20) return el.value.length; }
    return 0;
}"""

TS_BOX_JS = """() => {
    const els = [...document.querySelectorAll('.cf-turnstile, iframe')];
    for (const el of els) {
        const r = el.getBoundingClientRect();
        if (r.width >= 180 && r.width <= 460 && r.height >= 30 && r.height <= 130) {
            if (el.tagName === 'IFRAME' || String(el.className).includes('cf-turnstile')) {
                return { x: r.x, y: r.y, w: r.width, h: r.height };
            }
        }
    }
    return null;
}"""


def find_ts_boxes(page):
    """从 Playwright 帧树拿 Turnstile iframe 坐标（可穿透闭合 shadow DOM，DOM querySelector 抓不到）。"""
    boxes = []
    try:
        for f in page.frames:
            u = f.url or ""
            if "challenges.cloudflare.com" in u:
                try:
                    el = f.frame_element()
                    b = el.bounding_box() if el else None
                    if b and b["width"] >= 100 and b["height"] >= 20:
                        boxes.append({"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]})
                except Exception:
                    pass
    except Exception:
        pass
    if boxes:
        return boxes
    # 兜底：JS 主文档查询
    try:
        b = page.evaluate(TS_BOX_JS)
        if b:
            boxes.append(b)
    except Exception:
        pass
    return boxes


def has_turnstile(page) -> bool:
    return bool(find_ts_boxes(page))


def try_click_ts_frame(page):
    """在 Turnstile iframe 内直接点击复选框（若 DOM 可访问）；否则返回 False 走坐标点击。"""
    for f in page.frames:
        if "challenges.cloudflare.com" not in (f.url or ""):
            continue
        for sel in ('input[type="checkbox"]', '[role="checkbox"]', 'label'):
            try:
                loc = f.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=3000)
                    return True
            except Exception:
                continue
    return False


def solve_turnstile(page, timeout_s=65) -> bool:
    end = time.time() + timeout_s
    attempt = 0
    first_seen = None
    log("开始处理 Turnstile...")
    while time.time() < end:
        try:
            if page.evaluate(TOKEN_CHECK_JS) > 20:
                log("✅ Turnstile token 已生成")
                return True
            boxes = find_ts_boxes(page)
            if boxes:
                if first_seen is None:
                    first_seen = time.time()
                    time.sleep(2)  # 等组件进入可交互状态再点
                if time.time() - first_seen < 3:
                    time.sleep(0.5)
                    continue
                box = boxes[0]
                if attempt % 3 == 0 and try_click_ts_frame(page):
                    log("iframe 内点击复选框")
                else:
                    offset = 27 if attempt % 3 != 2 else min(95, box["w"] * 0.3)
                    x, y = box["x"] + offset, box["y"] + box["h"] / 2
                    page.mouse.move(x - 40, y + 18, steps=8)
                    time.sleep(0.15)
                    page.mouse.move(x, y, steps=5)
                    page.mouse.click(x, y)
                    log(f"点击 Turnstile ({int(x)},{int(y)}) 第 {attempt + 1} 次")
                attempt += 1
                for _ in range(8):
                    time.sleep(1)
                    if page.evaluate(TOKEN_CHECK_JS) > 20:
                        log("✅ Turnstile 验证通过")
                        return True
            else:
                log("暂未定位到可见的 Turnstile iframe，继续等待渲染...")
                time.sleep(2)
        except Exception as e:
            log(f"Turnstile 轮询异常: {e}")
            time.sleep(2)
    log("⚠️ Turnstile 验证超时")
    return False


def login_once(page, user, label):
    log(f"[{label}] 打开登录页...")
    try:
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        log(f"[{label}] goto 超时/异常: {e}")
    time.sleep(3)

    try:
        email_visible = page.locator('input[type="email"]').first.is_visible(timeout=3000)
    except Exception:
        email_visible = False

    if not email_visible and "/login" not in page.url:
        log(f"[{label}] 检测到已登录")
        return {"success": True, "alreadyLoggedIn": True}

    if has_turnstile(page):
        if not solve_turnstile(page, 65):
            return {"success": False, "retryable": True, "error": "Turnstile not solved"}

    log(f"[{label}] 填充表单...")
    try:
        page.locator('input[type="email"]').first.fill(user["username"], timeout=20000)
        page.locator('input[type="password"]').first.fill(user["password"], timeout=10000)
    except Exception as e:
        return {"success": False, "retryable": True, "error": f"表单填写失败: {e}"}
    time.sleep(0.5)

    login_resp = {"status": None, "location": ""}

    def on_resp(res):
        try:
            if "/login" in res.url and res.request.method == "POST":
                login_resp["status"] = res.status
                login_resp["location"] = res.headers.get("location", "") or ""
        except Exception:
            pass

    page.on("response", on_resp)
    try:
        try:
            page.locator('button[type="submit"]').first.click(timeout=15000)
        except Exception:
            page.evaluate("() => { const b = document.querySelector('button[type=\"submit\"]'); if (b) b.click(); }")
        # 等待跳离 /login 或 email 框消失
        end = time.time() + 45
        while time.time() < end:
            still_email = False
            try:
                still_email = page.locator('input[type="email"]').first.is_visible(timeout=1000)
            except Exception:
                pass
            if not still_email and "/login" not in page.url:
                break
            time.sleep(1)
        time.sleep(2.5)
    finally:
        page.remove_listener("response", on_resp)

    status = login_resp["status"]
    location = login_resp["location"]
    if status:
        log(f"[{label}] 登录响应: {status}" + (f" -> {location}" if location else ""))

    url = page.url
    try:
        still_email = page.locator('input[type="email"]').first.is_visible(timeout=1000)
    except Exception:
        still_email = False
    body_text = ""
    try:
        body_text = (page.evaluate("() => document.body.innerText") or "").strip()
        body_text = re.sub(r"\s+", " ", body_text)[:1500]
    except Exception:
        pass
    try:
        flash = " ".join(page.locator(".flash-message").all_inner_texts()).strip()
    except Exception:
        flash = ""

    if not still_email and "/login" not in url:
        return {"success": True, "status": status, "location": location}

    log(f"[{label}] 登录失败，页面文本: {(body_text[:300] or '(空)')}")
    if flash:
        log(f"[{label}] 提示信息: {flash}")

    m = re.search(r"(Incorrect information[^.]*\.|Complete the login verification[^.]*\.|Invalid[^.]*\.)", body_text, re.I)
    message = (flash or (m.group(1) if m else "")).strip()
    low = message.lower()
    bad_credentials = any(k in low for k in ("incorrect", "invalid", "ensure you have an account"))
    retryable = (not bad_credentials) and (
        status == 400
        or "complete the login verification" in low
        or "verification" in low
        or "/login" in location
        or "turnstile" in low
    )
    return {
        "success": False,
        "retryable": retryable,
        "error": message or body_text[:120] or f"Login failed (HTTP {status})",
    }


def process_account(browser, user):
    label = re.sub(r"[^a-zA-Z0-9_.-]", "_", user["username"])
    ss_path = str(PHOTO_DIR / f"{label}.png")
    page = browser.new_page()
    page.set_default_timeout(60000)
    try:
        log(f"\n=== 处理账号: {user['username']} ===")
        login_result = None
        for attempt in (1, 2, 3):
            login_result = login_once(page, user, label)
            if login_result["success"]:
                break
            log(f"[{label}] 第 {attempt} 次登录失败: {login_result.get('error')}")
            if not login_result.get("retryable"):
                break
            time.sleep(3)

        if not login_result or not login_result["success"]:
            try:
                page.screenshot(path=ss_path, full_page=False, timeout=15000)
            except Exception:
                ss_path = None
            return {"success": False, "screenshot": ss_path, "user": user["username"], "error": (login_result or {}).get("error", "login failed")}

        log(f"[{label}] 登录成功！跳转至保活面板: {SERVER_URL}")
        try:
            page.goto(SERVER_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            log(f"[{label}] 跳转面板超时/异常: {e}")
        time.sleep(15)

        try:
            page.screenshot(path=ss_path, full_page=False, timeout=20000)
            log(f"[{label}] 截图已保存")
        except Exception:
            pass

        session_lost = "/login" in page.url
        try:
            if page.locator('input[type="email"]').first.is_visible(timeout=1000):
                session_lost = True
        except Exception:
            pass
        if session_lost:
            log(f"[{label}] 跳转后会话丢失")
            return {"success": False, "screenshot": ss_path, "user": user["username"], "error": "Session lost after redirect"}

        log(f"[{label}] 保活成功 ✅")
        return {"success": True, "screenshot": ss_path, "user": user["username"]}
    except Exception as e:
        log(f"[{label}] 异常: {e}")
        try:
            page.screenshot(path=ss_path, full_page=False, timeout=15000)
        except Exception:
            pass
        return {"success": False, "screenshot": ss_path, "user": user["username"], "error": str(e)[:200]}
    finally:
        try:
            page.close()
        except Exception:
            pass


def main():
    try:
        raw = json.loads(os.environ.get("USERS_JSON") or "[]")
    except Exception as e:
        log(f"USERS_JSON 解析失败: {e}")
        return 1
    users = []
    for u in raw if isinstance(raw, list) else []:
        if not isinstance(u, dict):
            continue
        un = u.get("username") or u.get("email")
        pw = u.get("password")
        if un and pw:
            users.append({"username": str(un), "password": str(pw)})
    if not users:
        log("错误: USERS_JSON 为空")
        return 1
    if not SERVER_URL:
        log("错误: 缺少 LUNES_SERVER_URL")
        return 1

    log(f"共 {len(users)} 个账号，开始处理")
    proxy = resolve_proxy()
    kwargs = {"headless": False, "humanize": True, "geoip": True, "locale": "en-US", "i_know_what_im_doing": True}
    if proxy:
        kwargs["proxy"] = proxy

    results = []
    try:
        with Camoufox(**kwargs) as browser:
            for user in users:
                results.append(process_account(browser, user))
    except Exception as e:
        log(f"浏览器异常: {e}")
        return 1

    success_count = sum(1 for r in results if r["success"])
    msg = f"*Lunes Host 多账号打卡报告*\n成功: {success_count}/{len(results)}\n\n"
    for r in results:
        msg += f"{'✅' if r['success'] else '❌'} `{r['user']}`\n"
    send_tg(msg)

    for r in results:
        if not r["success"] and r.get("screenshot"):
            send_tg(f"❌ *失败详情*\n账号: `{r['user']}`\n原因: {r.get('error') or '未知'}", r["screenshot"])

    log("\n全部账号处理完成")
    return 0 if success_count == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
