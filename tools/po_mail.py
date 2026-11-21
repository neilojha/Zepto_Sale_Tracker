"""Read Zepto's purchase order emails from Gmail and send the POs to the live dashboard.

Zepto's buyers email every PO they raise ("Ugaoo Purchase order as on <date>" for the mother hubs, "Ugaoo DSD Purchase
order <city>" for dark stores), with one PDF per PO, usually inside a .zip. Each PDF has the PO number, PO date, expiry,
the warehouse and its store code, and every line: Zepto SKU ID, EAN, quantity and unit cost. This script reads those PDFs
and uploads them as PO dump rows with source=mail.

A PO read from email only fills in what the dashboard does not have from the vendor portal: once a portal PO dump with
that PO has been uploaded (it carries status, ASN and GRN), the email copy never replaces it. A revised PO emailed later
replaces the earlier emailed copy.

    python tools/po_mail.py                      check Gmail for PO emails from the last 7 days, upload new ones
    python tools/po_mail.py --days 30            look further back
    python tools/po_mail.py --pdf a.pdf b.zip    read saved PO PDFs (or zips of them) instead of Gmail
    python tools/po_mail.py --dry-run            show what would be uploaded, upload nothing

Uses the same settings file as grn_mail.py (GMAIL_USER, GMAIL_APP_PASSWORD, dashboard address and password).
PO_MAIL_QUERY overrides the Gmail search. Emails already uploaded are remembered in %USERPROFILE%\\.zepto_tracker_po_mail.json.
"""
import argparse, csv, email, email.policy, imaplib, io, json, os, re, sys, zipfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_report
from grn_mail import settings as gmail_settings

STATE = os.path.join(push_report.HOME, ".zepto_tracker_po_mail.json")
QUERY = "from:(zepto.com OR zeptonow.com) subject:(purchase order) has:attachment newer_than:{days}d"   # no double quotes: IMAP wraps it in them
FIELDS = ["PO No.", "PO Date", "PO Expiry Date", "Status", "Del Location", "Store Code", "Vendor Name", "SKU", "Item Code",
          "EAN", "SKU Desc", "MRP", "Landing Cost", "Qty", "Total Amount"]
MAX_ZIP_MEMBER = 20 * 1024 * 1024      # a PO PDF is well under 1 MB; refuse anything absurd inside a zip


def _cells(row):
    return [re.sub(r"\s*\n\s*", "\n", c).strip() for c in row if c not in (None, "")]


def _num(s):
    return float(re.sub(r"[^0-9.]", "", s or "") or 0)


def read_po(data):
    """PO lines (dicts with FIELDS keys) from one Zepto PO PDF (bytes). Empty if it is not a PO."""
    import pdfplumber
    head, lines, ship = {}, [], ""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            for t in page.extract_tables():
                for row in t:
                    c = _cells(row)
                    if not c:
                        continue
                    if c[0].isdigit() and len(c) >= 10 and re.fullmatch(r"\d{8,14}", c[5].replace(" ", "")):
                        sku = re.sub(r"[\s|]", "", c[3]).lower()
                        lines.append({"SKU": sku, "Item Code": c[1], "SKU Desc": re.sub(r"\s*\n\s*", " ", c[2]),
                                      "EAN": c[5], "Qty": _num(c[6]), "MRP": _num(c[7]), "Landing Cost": _num(c[8]),
                                      "Total Amount": _num(c[-1])})
                        continue
                    for i in range(0, len(c) - 1):          # "Label:" followed by its value, possibly two pairs per row
                        if c[i].endswith(":") and not c[i + 1].endswith(":"):
                            head.setdefault(c[i][:-1].strip().lower(), c[i + 1])
                    if c[0] == "Address:" and len(c) >= 4:  # billing | shipping: the shipping one is the warehouse
                        ship = c[3]
                    elif c[0] == "Address:" and len(c) >= 2 and not ship:
                        ship = c[1]
    po = head.get("po no", "").strip()
    if not (po and lines):
        return []
    store, code = "", ""
    for ln in ship.split("\n"):
        m = re.search(r"^(.*?)\s*\(([A-Z]{2,5}\d{2,4}[A-Z]?)\)\s*$", ln.strip())
        if m:
            store, code = m.group(1).strip(), m.group(2)
            break
    meta = {"PO No.": po, "PO Date": head.get("po date", ""), "PO Expiry Date": head.get("po expiry date", ""),
            "Status": "CREATED", "Del Location": store, "Store Code": code, "Vendor Name": head.get("name", "")}
    return [{**meta, **ln} for ln in lines]


def pdfs_in(name, data):
    """(file name, pdf bytes) for a PDF, or for each PDF inside a zip."""
    if data[:4] == b"%PDF" or name.lower().endswith(".pdf"):
        yield name, data
    elif data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                if info.filename.lower().endswith(".pdf") and 0 < info.file_size <= MAX_ZIP_MEMBER:
                    yield os.path.basename(info.filename), z.read(info)


def gmail_po_mails(user, app_pw, days, query=None, skip=()):
    """(message id, subject, [(file name, bytes)]) for PO emails, oldest first, leaving out message ids in `skip` without
    downloading them. Reads only; nothing is marked read."""
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        m.login(user, app_pw)
    except imaplib.IMAP4.error as e:
        sys.exit(f"Gmail refused the login for {user}: {e}. Check GMAIL_USER and GMAIL_APP_PASSWORD in {push_report.CONF}.")
    try:
        if m.select('"[Gmail]/All Mail"', readonly=True)[0] != "OK":
            m.select("INBOX", readonly=True)
        q = (query or QUERY).format(days=days)
        typ, data = m.uid("SEARCH", "X-GM-RAW", f'"{q}"')
        if typ != "OK":
            sys.exit("This mailbox does not support Gmail search; po_mail.py needs Gmail.")
        for uid in sorted((data[0] or b"").split(), key=int):     # oldest first, so a revised PO replaces the first copy
            if skip:
                typ, hdr = m.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                if typ == "OK" and hdr and isinstance(hdr[0], tuple):
                    mid = str(email.message_from_bytes(hdr[0][1], policy=email.policy.default).get("Message-ID", ""))
                    if mid and mid in skip:
                        continue
            typ, msg = m.uid("FETCH", uid, "(BODY.PEEK[])")
            if typ != "OK" or not msg or not isinstance(msg[0], tuple):
                continue
            em = email.message_from_bytes(msg[0][1], policy=email.policy.default)
            files = [(p.get_filename() or "", p.get_payload(decode=True)) for p in em.iter_attachments()]
            files = [(n, b) for n, b in files if b and (n.lower().endswith((".pdf", ".zip")) or b[:4] == b"%PDF")]
            if files:
                yield str(em.get("Message-ID", "") or uid.decode()), str(em.get("Subject", "")), files
    finally:
        try:
            m.logout()
        except Exception:
            pass


def server_takes_mail_pos(url, pw):
    """True when the dashboard knows source=mail (keeps portal POs safe from emailed copies). An older server would treat
    emailed POs as a portal dump and overwrite real status, ASN and GRN figures, so nothing is sent to it."""
    import base64, urllib.error, urllib.request
    auth = base64.b64encode(f"report-bot:{pw}".encode()).decode()
    req = urllib.request.Request(url + "/api/po/capabilities", headers={"Authorization": "Basic " + auth})
    for i in range(3):     # the free Render plan takes about 30 seconds to wake up
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return bool(json.loads(r.read()).get("mail_po"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError):
            pass
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send Zepto PO emails (or saved PO PDFs) to the live dashboard.")
    ap.add_argument("--pdf", nargs="+", help="read these saved PO PDFs or zips instead of Gmail")
    ap.add_argument("--days", type=int, default=7, help="how far back to look in Gmail (default 7 days)")
    ap.add_argument("--dry-run", action="store_true", help="show the rows, upload nothing")
    ap.add_argument("--force", action="store_true", help="upload emails even if they were uploaded before")
    a = ap.parse_args(argv)
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    if not a.dry_run:      # check the dashboard first, so a run that cannot upload does not download PO emails for nothing
        url, pw = push_report.config()
        if not server_takes_mail_pos(url, pw):
            print(json.dumps({"uploaded_emails": 0, "ok": False, "error": "The dashboard at this address runs an older version "
                              "that would let emailed POs overwrite portal PO data. Deploy the latest code, then this step starts working."}))
            return 1
    if a.pdf:
        found = [(os.path.abspath(p), os.path.basename(p), [(os.path.basename(p), open(p, "rb").read())]) for p in a.pdf]
    else:
        user, app_pw, _ = gmail_settings()
        if not (user and app_pw):
            sys.exit(f"Gmail is not set up. Add GMAIL_USER and GMAIL_APP_PASSWORD to {push_report.CONF}.")
        found = list(gmail_po_mails(user, app_pw, a.days, os.environ.get("PO_MAIL_QUERY"), () if a.force else set(state)))
    by_po, keys, problems = {}, [], []     # PO number -> its lines from the latest email that carried it (a revision wins)
    for key, subject, files in found:
        if key in state and not a.force:
            continue
        got = []
        for fname, data in files:
            try:
                for pname, pdf in pdfs_in(fname, data):
                    try:
                        got += read_po(pdf)
                    except Exception as e:      # one damaged PDF must not stop the others
                        problems.append({"email": subject, "file": pname, "error": f"could not read the PDF: {e}"})
            except zipfile.BadZipFile:
                problems.append({"email": subject, "file": fname, "error": "not a readable zip"})
        pos = sorted({r["PO No."] for r in got})
        print(json.dumps({"email": subject[:90], "pos": len(pos), "lines": len(got), "units": sum(r["Qty"] for r in got)}))
        for po in pos:
            by_po[po] = [r for r in got if r["PO No."] == po]
        keys.append((key, pos))
    for p in problems:
        print(json.dumps(p))
    rows = [r for lines in by_po.values() for r in lines]
    if not rows:
        print(json.dumps({"uploaded": 0, "checked": len(found), "note": "no new PO emails"}))
        return 1 if problems else 0
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    if a.dry_run:
        print(buf.getvalue()[:4000])
        return 0
    r = push_report.upload(url, pw, buf.getvalue().encode("utf-8-sig"), "po", query="source=mail")
    print(json.dumps({"uploaded_emails": len(keys) if r.get("ok") else 0, **r})[:2000])
    if r.get("ok"):
        for key, pos in keys:
            state[key] = {"pos": pos, "at": datetime.now().isoformat(timespec="seconds")}
        with open(STATE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1)
    return 0 if r.get("ok") and not problems else 1


if __name__ == "__main__":
    sys.exit(main())
