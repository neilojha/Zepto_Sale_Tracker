"""Read Zepto's GRN receipt emails from Gmail and send them to the live dashboard.

Zepto sends one email per GRN from procurement@zeptonow.com, subject "GrnCode<number> KWPL <supplier>", with a
GrnReceipt.pdf: warehouse, PO code (VIN PO), GRN code and date, and each SKU with expected and received quantity and
unit price. This script reads those PDFs, turns them into GRN report rows and uploads them exactly like the
"Upload GRN report" button. The dashboard links each receipt to its PO (by VIN PO, or by the open PO at that location
whose SKUs and quantities match). A vendor-portal GRN report uploaded later replaces these rows for the same GRN code.

    python tools/grn_mail.py                      check Gmail for receipts from the last 7 days, upload new ones
    python tools/grn_mail.py --days 30            look further back
    python tools/grn_mail.py --pdf a.pdf b.pdf    read saved receipt PDFs instead of Gmail
    python tools/grn_mail.py --dry-run            show what would be uploaded, upload nothing

Settings live in %USERPROFILE%\\.zepto_tracker.env, next to the dashboard address and password (see push_report.py):
    GMAIL_USER=you@ugaoo.com
    GMAIL_APP_PASSWORD=the 16-letter app password from https://myaccount.google.com/apppasswords
    GRN_MAIL_FROM=procurement@zeptonow.com        (optional; this is the default)
Receipts already uploaded are remembered in %USERPROFILE%\\.zepto_tracker_grn_mail.json.
Needs pdfplumber:  pip install -r tools/requirements.txt
"""
import argparse, csv, email, email.policy, imaplib, io, json, os, re, sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_report   # same settings file, same upload with retries

STATE = os.path.join(push_report.HOME, ".zepto_tracker_grn_mail.json")
FIELDS = ["GRN Code", "GRN Date", "VIN PO", "PO Created Date", "ASN Date", "To Store Name", "Vendor Name", "Product Name",
          "PO Quantity", "ASN Quantity", "GRN Quantity", "Cost Price", "Total Amount", "Invoice No"]


def settings():
    vals = {}
    if os.path.exists(push_report.CONF):
        for line in open(push_report.CONF, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    get = lambda k, d="": os.environ.get(k) or vals.get(k) or d
    return get("GMAIL_USER"), get("GMAIL_APP_PASSWORD").replace(" ", ""), get("GRN_MAIL_FROM", "procurement@zeptonow.com")


# ---------------------------------------------------------------- reading a GrnReceipt.pdf
def _iso(s):
    s = re.sub(r"\s+", "", s or "")
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


LABEL_WORDS = {"po", "no", "asn", "inbound", "grn", "invoice", "challan", "date", "create", "vendor", "name", "tinno", "address"}
LABEL_START = {"po", "asn", "inbound", "grn", "invoice", "challan", "vendor"}


def _header(page, cell):
    """Label/value pairs from one header box of the receipt, read by position. Labels wrap ('Invoice' / 'No:') and so do
    values ('GrnCode630139' / '99', '24-10-' / '2026'): a wrapped code or date is joined without a space, text with one."""
    words = page.crop(cell).extract_words()
    key = lambda w: re.sub(r"[^a-z]", "", w["text"].lower())
    is_label = lambda w: key(w) in LABEL_WORDS and not re.search(r"\d", w["text"])
    values = [w for w in words if not is_label(w)]
    if not values:
        return {}
    v1 = min(w["x0"] for w in values)                                       # first value column
    right_labels = [w for w in words if is_label(w) and w["x0"] > v1]
    l2 = min((w["x0"] for w in right_labels), default=1e9)                  # second label column, if the box has one
    v2 = min((w["x0"] for w in values if w["x0"] > l2), default=1e9)        # second value column
    starts = sorted({round(w["top"]) for w in words if is_label(w) and key(w) in LABEL_START and w["x0"] < v1})
    out = {}
    for i, top in enumerate(starts):
        end = starts[i + 1] - 2 if i + 1 < len(starts) else 1e9
        band = [w for w in words if top - 3 <= w["top"] < end]
        for lab_lo, lab_hi, val_lo, val_hi in ((0, v1, v1, l2), (l2, v2, v2, 1e9)):
            lab = [w for w in band if lab_lo - 2 <= w["x0"] < lab_hi - 2 and is_label(w)]
            val = [w for w in band if val_lo - 2 <= w["x0"] < val_hi - 2 and not is_label(w)]
            if not lab:
                continue
            name = "".join(key(w) for w in sorted(lab, key=lambda w: (round(w["top"]), w["x0"])))
            lines = {}
            for w in sorted(val, key=lambda w: (round(w["top"]), w["x0"])):
                lines.setdefault(round(w["top"]), []).append(w["text"])
            text = ""
            for toks in (v for _, v in sorted(lines.items())):
                glue = "" if (text.endswith("-") or (text and " " not in text and len(toks) == 1)) else " "
                text = (text + glue + " ".join(toks)) if text else " ".join(toks)
            out[name] = text.strip()
    return out


def _sku(cell):
    """A wrapped SKU name: 'Feng-' / 'Shui' joins to 'Feng-Shui'; other line breaks become spaces."""
    parts = [p.strip() for p in (cell or "").split("\n") if p.strip()]
    s = ""
    for p in parts:
        s += p if (s.endswith("-") and not s.endswith(" -")) else ((" " if s else "") + p)
    return s


def read_receipt(data, subject=""):
    """GRN rows from one GrnReceipt.pdf (bytes). Falls back to the email subject for the GRN code."""
    import pdfplumber
    head, lines = {}, []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        first = pdf.pages[0]
        tables = first.find_tables()
        top = tables[0].bbox[1] if tables else 80
        location = (first.crop((0, 0, first.width, top)).extract_text() or "").strip().split("\n")[0].strip()
        if tables and tables[0].rows and len(tables[0].rows[0].cells) >= 2:
            for cell in tables[0].rows[0].cells:
                if cell:
                    head.update(_header(first, cell))
        for page in pdf.pages:
            for t in page.extract_tables():
                hdr = [re.sub(r"[^a-z]", "", (c or "").lower()) for c in t[0]] if t else []
                if "sku" not in hdr or not any(h.startswith("recv") for h in hdr):
                    continue
                ix = lambda pre: next(i for i, h in enumerate(hdr) if h.startswith(pre))
                isku, iexp, irec, iprice = ix("sku"), ix("exp"), ix("recv"), ix("unit")
                itot = len(hdr) - 1 - hdr[::-1].index(next(h for h in hdr[::-1] if h.startswith("total")))
                for r in t[1:]:
                    if not (r[0] or "").strip().isdigit():
                        continue
                    num = lambda v: float(re.sub(r"[^0-9.]", "", v or "") or 0)
                    lines.append({"Product Name": _sku(r[isku]), "exp": num(r[iexp]), "recv": num(r[irec]), "price": num(r[iprice]), "total": num(r[itot])})
    code = head.get("grnno", "")
    m = re.search(r"GrnCode\d+", code) or re.search(r"GrnCode\d+", subject or "")
    vendor = head.get("vendorname", "")
    if not vendor and subject:
        vendor = re.sub(r"^\s*GrnCode\d+\s+\w+\s+", "", subject).strip()
    meta = {"GRN Code": m.group(0) if m else "", "GRN Date": _iso(head.get("grndate", "")), "VIN PO": head.get("pono", ""),
            "PO Created Date": _iso(head.get("podate", "")), "ASN Date": _iso(head.get("asndate", "")), "To Store Name": location,
            "Vendor Name": vendor, "Invoice No": head.get("invoiceno", "")}
    return meta, [{**meta, "Product Name": l["Product Name"], "PO Quantity": l["exp"], "ASN Quantity": l["exp"],
                   "GRN Quantity": l["recv"], "Cost Price": l["price"], "Total Amount": l["total"]} for l in lines]


# ---------------------------------------------------------------- Gmail
def pdfs_in_message(raw, fallback_id=""):
    """(message id, subject, pdf bytes) for each PDF attached to one raw email."""
    em = email.message_from_bytes(raw, policy=email.policy.default)
    subject, mid = str(em.get("Subject", "")), str(em.get("Message-ID", "") or fallback_id)
    for part in em.iter_attachments():
        if (part.get_filename() or "").lower().endswith(".pdf") or part.get_content_type() == "application/pdf":
            yield mid, subject, part.get_payload(decode=True)


def gmail_receipts(user, app_pw, sender, days):
    """(message id, subject, pdf bytes) for GRN receipt emails in the last `days` days. Reads only; nothing is marked read."""
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        m.login(user, app_pw)
    except imaplib.IMAP4.error as e:
        sys.exit(f"Gmail refused the login for {user}: {e}. Check GMAIL_USER and GMAIL_APP_PASSWORD in {push_report.CONF} "
                 "(an app password from myaccount.google.com/apppasswords, not your normal password).")
    try:
        if m.select('"[Gmail]/All Mail"', readonly=True)[0] != "OK":
            m.select("INBOX", readonly=True)
        # Gmail matches whole words, so subject:GrnCode misses "GrnCode63015339": search by sender and PDF, then check the subject
        query = f'from:{sender} filename:pdf newer_than:{days}d'
        typ, data = m.uid("SEARCH", "X-GM-RAW", f'"{query}"')
        if typ != "OK":   # not a Gmail server: plain IMAP search
            since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
            typ, data = m.uid("SEARCH", None, f'(FROM "{sender}" SUBJECT "GrnCode" SINCE {since})')
        for uid in (data[0] or b"").split():
            typ, msg = m.uid("FETCH", uid, "(BODY.PEEK[])")
            if typ != "OK" or not msg or not isinstance(msg[0], tuple):
                continue
            for mid, subject, pdf in pdfs_in_message(msg[0][1], uid.decode()):
                if re.search(r"GrnCode\d+", subject):
                    yield mid, subject, pdf
    finally:
        try:
            m.logout()
        except Exception:
            pass


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Send Zepto GRN receipt emails (or saved receipt PDFs) to the live dashboard.")
    ap.add_argument("--pdf", nargs="+", help="read these saved GrnReceipt PDFs instead of Gmail")
    ap.add_argument("--days", type=int, default=7, help="how far back to look in Gmail (default 7 days)")
    ap.add_argument("--dry-run", action="store_true", help="show the rows, upload nothing")
    ap.add_argument("--force", action="store_true", help="upload receipts even if they were uploaded before")
    a = ap.parse_args()
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    if a.pdf:
        found = [(os.path.abspath(p), "", open(p, "rb").read()) for p in a.pdf]
    else:
        user, app_pw, sender = settings()
        if not (user and app_pw):
            sys.exit(f"Gmail is not set up. Add GMAIL_USER and GMAIL_APP_PASSWORD to {push_report.CONF}.")
        found = list(gmail_receipts(user, app_pw, sender, a.days))
    rows, keys, problems = [], [], []
    for key, subject, data in found:
        if key in state and not a.force:
            continue
        try:
            meta, lines = read_receipt(data, subject)
        except Exception as e:   # a damaged or different PDF must not stop the others
            problems.append({"receipt": subject or key, "error": f"could not read the PDF: {e}"})
            continue
        if not (meta["GRN Code"] and meta["GRN Date"] and lines and (meta["VIN PO"] or meta["GRN Code"])):
            problems.append({"receipt": subject or key, "error": "no GRN code, GRN date or SKU lines found in the PDF"})
            continue
        rows += lines
        keys.append((key, meta["GRN Code"]))
        print(json.dumps({"receipt": meta["GRN Code"], "date": meta["GRN Date"], "vin_po": meta["VIN PO"], "location": meta["To Store Name"],
                          "lines": len(lines), "received": sum(l["GRN Quantity"] for l in lines)}))
    for p in problems:
        print(json.dumps(p))
    if not rows:
        print(json.dumps({"uploaded": 0, "checked": len(found), "note": "no new receipts"}))
        sys.exit(1 if problems else 0)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    if a.dry_run:
        print(buf.getvalue())
        return
    url, pw = push_report.config()
    r = push_report.upload(url, pw, buf.getvalue().encode("utf-8-sig"), "grn")
    print(json.dumps({"uploaded": len(keys) if r.get("ok") else 0, **r}))
    if r.get("ok"):
        for key, code in keys:
            state[key] = {"grn": code, "at": datetime.now().isoformat(timespec="seconds")}
        with open(STATE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1)
    sys.exit(0 if r.get("ok") and not problems else 1)


if __name__ == "__main__":
    main()
