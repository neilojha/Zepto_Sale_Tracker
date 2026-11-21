"""One-time helper: open Chrome on the Zepto Vendor Portal and log what the portal does while you sign in and download
a sales report, so the automatic fetcher (tools/zepto_fetch.py) can repeat the same steps.

    .venv\\Scripts\\python tools/zepto_record.py

A Chrome window opens on the login page. Sign in (email, password, emailed OTP), open the sales report, pick any
date range and download it once. Then close the Chrome window.

What is written, all on this PC only:
  data/zepto_record_log.jsonl   each portal request: address, status, and request/response bodies with every
                                password, OTP, token and cookie value replaced by "<hidden>"
  data/zepto_downloads/         the report you downloaded
The Chrome profile in %USERPROFILE%\\.zepto_tracker_browser keeps you signed in, so the scheduled job can reuse it.
"""
import json, os, re, sys, time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE = os.path.join(os.path.expanduser("~"), ".zepto_tracker_browser")
LOG = os.path.join(ROOT, "data", "zepto_record_log.jsonl")
DOWNLOADS = os.path.join(ROOT, "data", "zepto_downloads")
PORTAL = "https://brands.zepto.co.in/login"

SECRET_KEY = re.compile(r"pass|otp|token|secret|auth|session|cookie|jwt|refresh|captcha|signature|credential|pin\b", re.I)
JWT = re.compile(r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")
LONG_HEX = re.compile(r"\b[0-9a-f]{40,}\b", re.I)
SKIP_TYPES = {"image", "stylesheet", "font", "media", "script", "manifest", "other", "ping"}
NOISE = re.compile(r"google-analytics|googletagmanager|clarity\.ms|doubleclick|sentry|hotjar|facebook|mixpanel|amplitude|"
                   r"segment\.|awswaf|/token$|fonts\.g|gstatic", re.I)


OTP_LIKE = re.compile(r"^\d{4,8}$")


def scrub(obj, req=False):
    """Replace secret-looking values anywhere in a parsed JSON value. In a request (req=True) any 4-8 digit value is
    hidden too, because that may be an OTP sent under a neutral name such as "code"."""
    if isinstance(obj, dict):
        return {k: ("<hidden>" if (SECRET_KEY.search(str(k)) or (req and str(k).lower() == "code")) and obj[k] not in (None, "", [], {})
                    else scrub(v, req)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, req) for v in obj[:30]] + (["<... %d more>" % (len(obj) - 30)] if len(obj) > 30 else [])
    if req and isinstance(obj, (int, str)) and not isinstance(obj, bool) and OTP_LIKE.match(str(obj)):
        return "<digits>"
    if isinstance(obj, str):
        return LONG_HEX.sub("<hidden>", JWT.sub("<hidden>", obj))[:400]
    return obj


def scrub_text(text, limit, req=False):
    if text is None:
        return None
    try:
        return scrub(json.loads(text), req)
    except (ValueError, TypeError):
        pass
    if "=" in text and "&" in text and "\n" not in text:          # form-encoded body
        parts = []
        for kv in text.split("&"):
            k, _, v = kv.partition("=")
            parts.append(f"{k}=<hidden>" if SECRET_KEY.search(k) else kv)
        text = "&".join(parts)
    if req:
        text = re.sub(r"\b\d{4,8}\b", "<digits>", text)            # a bare OTP in a form or text body
    return LONG_HEX.sub("<hidden>", JWT.sub("<hidden>", text))[:limit]


def header_view(h):
    return {k: ("<hidden>" if SECRET_KEY.search(k) or k.lower() in ("x-api-key", "x-csrf-token") else v[:200]) for k, v in h.items()
            if not k.startswith(":")}


def main():
    from playwright.sync_api import sync_playwright
    os.makedirs(DOWNLOADS, exist_ok=True)
    out = open(LOG, "a", encoding="utf-8")
    out.write(json.dumps({"event": "start", "at": datetime.now().isoformat(timespec="seconds")}) + "\n")
    count = {"n": 0}

    def log(rec):
        out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        out.flush()
        count["n"] += 1

    def on_response(resp):
        req = resp.request
        if req.resource_type in SKIP_TYPES or NOISE.search(req.url) or req.method == "OPTIONS":
            return
        rec = {"t": round(time.time(), 2), "type": req.resource_type, "method": req.method, "url": req.url[:600], "status": resp.status,
               "req_headers": header_view(req.headers), "req_body": scrub_text(req.post_data, 3000, req=True),
               "resp_type": resp.headers.get("content-type", ""), "resp_headers": header_view(resp.headers)}
        if req.resource_type in ("xhr", "fetch") and "json" in rec["resp_type"]:
            try:
                rec["resp_body"] = scrub_text(resp.text(), 6000)
            except Exception as e:
                rec["resp_body"] = f"<unreadable: {e}>"
        elif "csv" in rec["resp_type"] or "spreadsheet" in rec["resp_type"] or "octet" in rec["resp_type"]:
            rec["resp_body"] = "<file>"
        log(rec)

    def on_download(dl):
        path = os.path.join(DOWNLOADS, dl.suggested_filename)
        dl.save_as(path)
        log({"event": "download", "url": dl.url[:600], "file": dl.suggested_filename, "saved": path})
        print(f"Saved the download: {path}")

    def on_page(page):
        page.on("response", on_response)
        page.on("download", on_download)
        page.on("framenavigated", lambda f: f == page.main_frame and log({"event": "navigated", "url": f.url[:600]}))

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, channel="chrome", headless=False, accept_downloads=True,
                                                   viewport=None, args=["--start-maximized"])
        ctx.on("page", on_page)
        for pg in ctx.pages:
            on_page(pg)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(PORTAL)
        print("Chrome is open on the Zepto Vendor Portal.\n"
              "1. Sign in (email, password, then the OTP from your email).\n"
              "2. Open the sales report, pick a date range and download it once.\n"
              "3. Close the Chrome window when the file has downloaded.")
        closed = {"v": False}
        ctx.on("close", lambda *_: closed.update(v=True))
        storage, last = {}, 0.0
        while not closed["v"]:
            pages = [pg for pg in ctx.pages if not pg.is_closed()]
            if not pages:
                break
            try:
                pages[-1].wait_for_timeout(500)                   # lets Playwright deliver the page events
                if time.time() - last > 5:                        # remember where the portal keeps its login, by name only
                    last = time.time()
                    storage = {"local_storage_keys": pages[-1].evaluate("Object.keys(localStorage)"),
                               "session_storage_keys": pages[-1].evaluate("Object.keys(sessionStorage)"),
                               "cookies": sorted({c["name"] + " @ " + c["domain"] for c in ctx.cookies() if "zepto" in c["domain"]})}
            except Exception:
                continue
        log({"event": "end", **storage})
        try:
            ctx.close()
        except Exception:
            pass
    print(f"Recorded {count['n']} portal requests in {LOG}. You can tell Claude it's done.")


if __name__ == "__main__":
    sys.exit(main())
