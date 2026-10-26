"""Create or update the private settings file that push_report.py and grn_mail.py read, then check both logins.

    python tools/setup_settings.py

Passwords are typed without being shown and are saved only in %USERPROFILE%\\.zepto_tracker.env on this PC.
Press Enter at any question to keep what is already saved.
"""
import base64, getpass, imaplib, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_report

DEFAULT_URL = "https://zepto-sale-tracker.onrender.com"
KEYS = ["ZEPTO_DASHBOARD_URL", "ZEPTO_DASHBOARD_PASSWORD", "GMAIL_USER", "GMAIL_APP_PASSWORD"]


def saved():
    vals = {}
    if os.path.exists(push_report.CONF):
        for line in open(push_report.CONF, encoding="utf-8"):
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    return vals


def check_dashboard(url, pw):
    req = urllib.request.Request(url.rstrip("/") + "/api/growth",
                                 headers={"Authorization": "Basic " + base64.b64encode(f"setup:{pw}".encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:   # the free Render plan takes about 30 seconds to wake up
            return r.status == 200, "dashboard login works"
    except urllib.error.HTTPError as e:
        return False, "the dashboard refused that password" if e.code in (401, 429) else f"the dashboard answered HTTP {e.code}"
    except Exception as e:
        return False, f"could not reach {url}: {e}"


def check_gmail(user, app_pw):
    try:
        m = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        m.login(user, app_pw)
        m.logout()
        return True, "Gmail login works"
    except Exception as e:
        return False, f"Gmail refused the login ({e}). Use an app password from https://myaccount.google.com/apppasswords"


def main():
    v = saved()
    url = input(f"Dashboard address [{v.get('ZEPTO_DASHBOARD_URL') or DEFAULT_URL}]: ").strip() or v.get("ZEPTO_DASHBOARD_URL") or DEFAULT_URL
    pw = getpass.getpass("Dashboard password (hidden" + ("; Enter keeps the saved one" if v.get("ZEPTO_DASHBOARD_PASSWORD") else "") + "): ").strip() \
        or v.get("ZEPTO_DASHBOARD_PASSWORD", "")
    user = input(f"Gmail address [{v.get('GMAIL_USER', '')}]: ").strip() or v.get("GMAIL_USER", "")
    app = getpass.getpass("Gmail app password, 16 letters (hidden" + ("; Enter keeps the saved one" if v.get("GMAIL_APP_PASSWORD") else "") + "): ").replace(" ", "") \
        or v.get("GMAIL_APP_PASSWORD", "")
    v.update({"ZEPTO_DASHBOARD_URL": url, "ZEPTO_DASHBOARD_PASSWORD": pw, "GMAIL_USER": user, "GMAIL_APP_PASSWORD": app})
    with open(push_report.CONF, "w", encoding="utf-8") as fh:
        fh.write("# Settings for tools/push_report.py and tools/grn_mail.py. Private: keep this file on this PC only.\n")
        for k in KEYS + [k for k in v if k not in KEYS]:
            if v.get(k):
                fh.write(f"{k}={v[k]}\n")
    print(f"Saved {push_report.CONF}")
    ok = True
    for label, (good, msg) in (("Dashboard", check_dashboard(url, pw) if pw else (False, "no password given")),
                               ("Gmail", check_gmail(user, app) if user and app else (False, "no Gmail address or app password given"))):
        print(f"  {label}: {'OK' if good else 'PROBLEM'} - {msg}")
        ok = ok and good
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
