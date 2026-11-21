"""Upload a Zepto GRN report (or PO dump) to the live dashboard, the same as the upload buttons on the POs tab.

    python tools/push_report.py GRN_xxx.csv [more files ...]        a GRN report
    python tools/push_report.py --kind po PO_xxx.csv                 a PO dump

The dashboard address and password come from environment variables or from a private file in your user folder,
%USERPROFILE%\\.zepto_tracker.env, with lines like:
    ZEPTO_DASHBOARD_URL=https://zepto-sale-tracker.onrender.com
    ZEPTO_DASHBOARD_PASSWORD=the dashboard password
so the password is never stored in this repository. A file whose contents were already uploaded is skipped (use
--force to send it again); the list is kept in %USERPROFILE%\\.zepto_tracker_uploaded.txt.
The scheduled GRN-from-Gmail task runs this script for each new GRN attachment.
"""
import argparse, base64, hashlib, json, os, sys, time, urllib.error, urllib.request

HOME = os.environ.get("ZEPTO_TRACKER_HOME") or os.path.expanduser("~")   # ZEPTO_TRACKER_HOME lets a test use its own folder
CONF = os.path.join(HOME, ".zepto_tracker.env")
SEEN = os.path.join(HOME, ".zepto_tracker_uploaded.txt")
ROUTES = {"grn": "/api/grn/upload", "po": "/api/po/upload"}


def config():
    vals = {}
    if os.path.exists(CONF):
        for line in open(CONF, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    url = os.environ.get("ZEPTO_DASHBOARD_URL") or vals.get("ZEPTO_DASHBOARD_URL") or "https://zepto-sale-tracker.onrender.com"
    pw = os.environ.get("ZEPTO_DASHBOARD_PASSWORD") or vals.get("ZEPTO_DASHBOARD_PASSWORD")
    if not pw:
        sys.exit(f"No dashboard password. Put ZEPTO_DASHBOARD_PASSWORD=... in {CONF}, or set it as an environment variable.")
    return url.rstrip("/"), pw


def uploaded():
    return set(open(SEEN, encoding="utf-8").read().split()) if os.path.exists(SEEN) else set()


def upload(url, pw, body, kind, tries=4, query=""):
    """query: extra URL parameters, e.g. "source=mail" for PO lines read from Zepto's PO emails."""
    auth = base64.b64encode(f"report-bot:{pw}".encode()).decode()
    req = urllib.request.Request(url + ROUTES[kind] + (f"?{query}" if query else ""), data=body, method="POST",
                                 headers={"Authorization": "Basic " + auth, "Content-Type": "application/octet-stream"})
    err = ""
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:   # the free Render plan takes about 30 seconds to wake up
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 429):
                sys.exit(f"The dashboard refused the password (HTTP {e.code}). Check ZEPTO_DASHBOARD_PASSWORD in {CONF}.")
            err = e.read().decode(errors="replace")[:300]
            if e.code < 500:                                       # a problem with the file itself: retrying will not help
                try:
                    return json.loads(err)
                except ValueError:
                    return {"ok": False, "error": err}
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            err = str(e)
        time.sleep(15 * (i + 1))
    return {"ok": False, "error": err or "no response"}


def main():
    ap = argparse.ArgumentParser(description="Upload a Zepto GRN report or PO dump to the live dashboard.")
    ap.add_argument("files", nargs="+", help="CSV or XLSX files to upload")
    ap.add_argument("--kind", choices=sorted(ROUTES), default="grn", help="grn (default) or po")
    ap.add_argument("--force", action="store_true", help="upload even if the same file was uploaded before")
    a = ap.parse_args()
    url, pw = config()
    done, ok = uploaded(), True
    for path in a.files:
        body = open(path, "rb").read()
        digest = hashlib.sha256(body).hexdigest()
        name = os.path.basename(path)
        if digest in done and not a.force:
            print(json.dumps({"file": name, "skipped": "already uploaded"}))
            continue
        r = upload(url, pw, body, a.kind)
        print(json.dumps({"file": name, **r}))
        if r.get("ok"):
            with open(SEEN, "a", encoding="utf-8") as fh:
                fh.write(digest + "\n")
        else:
            ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
