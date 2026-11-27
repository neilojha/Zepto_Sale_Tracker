"""Checks that the MongoDB backend gives the dashboard exactly the same answers as the CSV backend.
Uses an in-memory mock MongoDB, so it needs no server:   python test_storage.py
"""
import os, io, json, re, shutil, tempfile
import mongomock
import pandas as pd
os.environ.pop("MONGODB_URI", None)
import serve
from storage import CsvStore, MongoStore
from migrate_to_mongo import migrate

ROOT = os.path.dirname(os.path.abspath(__file__))
csv = CsvStore(ROOT)
_tmp = tempfile.mkdtemp(); shutil.copytree(os.path.join(ROOT, "data"), os.path.join(_tmp, "data")); csv_copy = CsvStore(_tmp)  # throw-away copy for tests that write
mongo = MongoStore(client=mongomock.MongoClient())
assert migrate(csv, mongo), "migration check failed"


def run(store, fn, *a):
    serve.STORE = store
    return fn(*a)


def same(name, a, b):
    ok = json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)
    print(("PASS " if ok else "FAIL ") + name)
    assert ok, name


same("dashboard data (payload)", run(csv, serve.payload), run(mongo, serve.payload))
for kind in ("lines", "xlsx"):
    a, b = run(csv, serve.export_report, kind, "2026-09-05", "2026-09-11"), run(mongo, serve.export_report, kind, "2026-09-05", "2026-09-11")
    if kind == "lines":
        same("sales line export", a[0].decode("utf-8-sig"), b[0].decode("utf-8-sig"))
    else:
        xa, xb = pd.read_excel(io.BytesIO(a[0]), sheet_name=None), pd.read_excel(io.BytesIO(b[0]), sheet_name=None)
        same("Excel report (all 4 sheets)", {k: v.to_dict("records") for k, v in xa.items()}, {k: v.to_dict("records") for k, v in xb.items()})
ma, mb = run(csv, serve.export_master, "csv"), run(mongo, serve.export_master, "csv")
same("mapping sheet download", ma[0].decode("utf-8-sig"), mb[0].decode("utf-8-sig"))

# editing on Mongo: preview changes nothing, apply changes, backup + log are written, re-upload says no changes
serve.STORE = mongo
sku = next(s for s in serve.payload()["skus"] if sum(s["q"]) > 0 and s["lp"] != 100.0 and s["sp"] != 130.0 and s["cat"] != "Test Cat")
ups = [{"sku_id": sku["id"], "category": "Test Cat", "lp": 100, "sp": 130}]
prev = serve.save_master(ups, dry=True)
assert prev["saved"] == 1 and prev["counts"] == {"added": 0, "category": 1, "lp": 1, "sp": 1, "troas": 0, "utgt": 0}, prev
assert next(s for s in serve.payload()["skus"] if s["id"] == sku["id"])["cat"] == sku["cat"], "preview must not save"
print("PASS preview does not save")
logged_before = mongo.db.mapping_log.count_documents({})
serve.save_master(ups)
after = next(s for s in serve.payload()["skus"] if s["id"] == sku["id"])
assert (after["cat"], after["lp"], after["sp"]) == ("Test Cat", 100.0, 130.0), after
assert mongo.db.mapping_log.count_documents({}) - logged_before == 3, "3 changes should be logged"
assert mongo.db.master_backups.count_documents({}) == 1, "old price list should be backed up"
assert serve.save_master(ups, dry=True)["saved"] == 0
print("PASS edit saved, logged, backed up, repeat shows no changes")

# uploading a day twice replaces it, a new day adds it
raw = pd.read_csv(csv.sales)
day = raw[raw["Sales Date"] == raw["Sales Date"].iloc[0]]
before = len(mongo.facts().rows)
serve.merge_upload(day.to_csv(index=False).encode())
serve.merge_upload(day.to_csv(index=False).encode())
assert len(mongo.facts().rows) == before, "re-uploading a day must not duplicate it"
new = day.copy(); new["Sales Date"] = "01-12-2030"
serve.merge_upload(new.to_csv(index=False).encode())
assert mongo.facts().days[-1] == "2030-12-01" and len(mongo.facts().rows) > before
print("PASS re-upload replaces, new day adds")
# every upload re-adds what it stored and compares it with the file; an export taken soon after the day is flagged
r = serve.merge_upload(new.to_csv(index=False).encode(), "SALES_OVERVIEW_x_2030-12-02T06_00_00Z.csv")
assert r["mismatches"] == [] and r["days"] == 1 and r["provisional"] == ["2030-12-01"], r
assert "2030-12-01" in serve.payload()["provisional"]
r = serve.merge_upload(new.to_csv(index=False).encode(), "SALES_OVERVIEW_x_2030-12-05T06_00_00Z.csv")
assert r["provisional"] == [] and "2030-12-01" not in serve.payload()["provisional"], r
print("PASS upload checks totals against the file and tracks days Zepto may still change")


# ---- Google Sheet backup: settings live in storage, and each upload's rows go to the sheet's web app
import sheets
class FakeSheet:
    """Stands in for the Apps Script web app: keeps each tab's rows and applies writes the way tools/sheet_backup.gs does."""
    def __init__(self):
        self.tabs, self.calls, self.fail = {}, [], None
    def __call__(self, url, body):
        self.calls.append(body)
        assert url == "https://script.google.com/macros/s/x/exec" and body["token"] == "t0k"
        if self.fail:
            raise sheets.SheetError(self.fail)
        res = []
        for w in body["writes"]:
            rows = self.tabs.setdefault(w["tab"], [])
            at, deleted = w.get("at", 0), 0
            if w.get("clear"):
                deleted, at, rows[:] = len(rows), 0, []
            elif w.get("keys"):
                hit = [i for i, r in enumerate(rows) if r[w["key_col"]] in set(w["keys"])]
                runs = sum(1 for j, i in enumerate(hit) if j == 0 or hit[j - 1] != i - 1)
                first = hit[0] if hit else None
                rows[:] = [r for i, r in enumerate(rows) if i not in set(hit)]
                deleted = len(hit)
                if runs == 1:
                    at = first + 2
            start = at if 1 < at <= len(rows) + 1 else len(rows) + 2      # sheet row numbers: the heading is row 1
            rows[start - 2:start - 2] = w["rows"]
            res.append(dict(tab=w["tab"], deleted=deleted, written=len(w["rows"]), next=start + len(w["rows"]), rows=len(rows)))
        return dict(ok=True, results=res)

for store, label in ((csv_copy, "CSV"), (mongo, "MongoDB")):
    assert store.setting("sheet_backup") is None and store.setting("nope", 7) == 7
    store.set_setting("sheet_backup", {"url": "https://script.google.com/macros/s/x/exec", "token": "t0k"})
    assert run(store, serve.sheet_conf) == {"url": "https://script.google.com/macros/s/x/exec", "token": "t0k"}
    store.set_setting("sheet_backup", None)
    assert store.setting("sheet_backup") is None and run(store, serve.sheet_conf) is None
    print(f"PASS {label} store: settings (set, read, remove)")

serve.STORE = mongo
two = pd.concat([day.assign(**{"Sales Date": "30-11-2030"}), day.assign(**{"Sales Date": "01-12-2030"})], ignore_index=True)[list(serve.COLS)]
two["Brand Name"] = "Ugaoo"          # one of Zepto's extra columns; the others are missing from this file
sold = int(((pd.to_numeric(day["Quantity"], errors="coerce").fillna(0) > 0) | (pd.to_numeric(day["GMV"], errors="coerce").fillna(0) > 0)).sum())
assert sold > 0
assert serve.merge_upload(two.to_csv(index=False).encode(), "two.csv")["sheet"] is None, "no sheet set up: nothing is sent"
mongo.set_setting("sheet_backup", {"url": "https://script.google.com/macros/s/x/exec", "token": "t0k"})
fake = FakeSheet(); real_post, sheets._post = sheets._post, fake
try:
    r = serve.merge_upload(two.to_csv(index=False).encode(), "SALES_two.csv")["sheet"]
    assert {t["tab"]: t["written"] for t in r["tabs"]} == {"Sales": 2 * sold}, r
    w = fake.calls[0]["writes"][0]
    assert w["tab"] == "Sales" and w["header"] == list(serve.COLS) and w["keys"] == ["30-11-2030", "01-12-2030"] and "clear" not in w
    assert all(len(x) == 6 for x in w["rows"]) and w["rows"][0][0] == "30-11-2030" and isinstance(w["rows"][0][4], int)
    assert all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for x in w["rows"] for v in x), "plain JSON values only"
    assert [x[0] for x in fake.tabs["Sales"]] == ["30-11-2030"] * sold + ["01-12-2030"] * sold, "rows go up in date order"
    # the same days again: replaced where they were, not added twice; a day with no sales still clears its old rows
    serve.merge_upload(two.to_csv(index=False).encode(), "SALES_two_newer.csv")
    assert len(fake.tabs["Sales"]) == 2 * sold
    serve.merge_upload(two[two["Sales Date"] == "30-11-2030"].to_csv(index=False).encode(), "SALES_nov_only.csv")
    assert [x[0] for x in fake.tabs["Sales"]] == ["30-11-2030"] * sold + ["01-12-2030"] * sold, "a replaced day keeps its place"
    none = day.assign(**{"Sales Date": "30-11-2030", "Quantity": 0, "GMV": 0})
    serve.merge_upload(none.to_csv(index=False).encode(), "zero.csv")
    assert [x[0] for x in fake.tabs["Sales"]] == ["01-12-2030"] * sold
    # a write too big for one request carries on where the sheet says the last part ended
    sheets.MAX_ROWS, n0 = max(2, sold // 2), len(fake.calls)
    serve.merge_upload(two.to_csv(index=False).encode(), "SALES_split.csv")
    parts = [x for c in fake.calls[n0:] for x in c["writes"]]
    assert len(fake.calls) - n0 > 1 and "keys" in parts[0] and all("at" in x and "keys" not in x for x in parts[1:]), "later parts continue, they do not delete"
    assert all(sum(len(x["rows"]) for x in c["writes"]) <= sheets.MAX_ROWS for c in fake.calls[n0:])
    assert sorted(x[0] for x in fake.tabs["Sales"]) == sorted(["30-11-2030"] * sold + ["01-12-2030"] * sold)
    sheets.MAX_ROWS = 4000
    # the other tables: each is copied whole to its own tab, and a later copy replaces the earlier one
    mongo.save_action(dict(id="a1", sku_id="s1", product_name="Pot", issue_type="Stock"))
    mongo.save_action(dict(id="a2", sku_id="s2", product_name="Tray", issue_type="Price"))
    t = serve.sheet_backup_tables(["Actions", "Master (SKU list)"])
    assert [x["tab"] for x in t["tabs"]] == ["Actions", "Master (SKU list)"] and "Master (SKU list)" in fake.tabs, t
    assert len(fake.tabs["Actions"]) == 2 and fake.calls[-1]["writes"][0]["clear"] is True
    mongo.delete_action("a1")
    serve.sheet_backup_tables(["Actions"])
    assert len(fake.tabs["Actions"]) == 1 and fake.tabs["Actions"][0][0] == "a2"
    assert fake.calls[-1]["writes"][0]["header"] == list(sheets.TABLES["Actions"]["cols"])
    # a sheet that cannot be reached never fails the upload or the table copy
    fake.fail = "the sheet's web app could not be reached (timed out)."
    r = serve.merge_upload(two.to_csv(index=False).encode(), "SALES_two.csv")
    assert r["dates"] and r["sheet"] == {"error": fake.fail}, r
    assert serve.sheet_backup_tables(["PO"]) == {"error": fake.fail}
finally:
    sheets._post, sheets.MAX_ROWS = real_post, 4000
    mongo.set_setting("sheet_backup", None)
print("PASS Google Sheet backup: Sales by day, whole tables, split writes, failure only warns")
try:
    serve.merge_upload(b"a,b\n1,2\n"); raise SystemExit("bad file was accepted")
except ValueError as e:
    print("PASS bad file rejected:", e)

# ---- add / delete / restore SKUs, on both backends ----
def sku_flow(store, label):
    serve.STORE = store
    base = serve.payload()
    serve.add_sku("NEW-SKU-001", "Ugaoo Test Plant | Gifting", "Plant", 100, 130)
    p = serve.payload(); new = next(x for x in p["skus"] if x["id"] == "NEW-SKU-001")
    assert (new["name"], new["cat"], new["lp"], new["sp"], sum(new["q"])) == ("Test Plant", "Plant", 100.0, 130.0, 0), new
    assert len(p["skus"]) == len(base["skus"]) + 1
    for bad in (("NEW-SKU-001", "x", "", "", ""), ("", "x", "", "", ""), ("has space", "x", "", "", ""), ("NEW-SKU-002", "", "", "", ""), ("NEW-SKU-003", "x", "", "abc", "")):
        try:
            serve.add_sku(*bad); raise SystemExit(label + ": bad add accepted " + str(bad))
        except ValueError:
            pass
    sold = max(base["skus"], key=lambda x: sum(x["q"]))
    tot_before = sum(sum(x["q"]) for x in base["skus"]); city_before = sum(sum(c["q"]) for c in base["cities"])
    serve.set_deleted(sold["id"], True)
    p = serve.payload()
    assert sold["id"] not in {x["id"] for x in p["skus"]}
    assert sum(sum(x["q"]) for x in p["skus"]) == tot_before - sum(sold["q"]), "totals must drop by the deleted SKU's sales"
    assert sum(sum(c["q"]) for c in p["cities"]) == city_before - sum(sold["q"]), "city totals must drop too"
    assert next(d for d in p["deleted"] if d["id"] == sold["id"])["units"] == sum(sold["q"])
    assert sold["id"] not in serve.export_report("lines", "2026-08-01", "2026-12-31")[0].decode("utf-8-sig")
    assert sold["id"] not in serve.export_master("csv")[0].decode("utf-8-sig")
    assert serve.save_master([{"sku_id": sold["id"], "category": "X"}], dry=True)["skipped"] == [sold["id"]], "deleted SKU is skipped by edits"
    serve.set_deleted(sold["id"], False)
    p = serve.payload()
    assert sum(sum(x["q"]) for x in p["skus"]) == tot_before and sold["id"] not in [d["id"] for d in p["deleted"]] and sold["id"] in {x["id"] for x in p["skus"]}
    sheet = b"SKU ID,SKU Name,Category,LP,SP\nSHEET-NEW-1,Ugaoo Sheet Pot,Pot,50,70\nNO-NAME-1,,Pot,1,2\n"
    pv = serve.save_master(serve.sheet_to_updates(sheet), dry=True)
    assert pv["counts"]["added"] == 1 and pv["skipped"] == ["NO-NAME-1"], pv
    serve.save_master(serve.sheet_to_updates(sheet))
    assert next(x for x in serve.payload()["skus"] if x["id"] == "SHEET-NEW-1")["cat"] == "Pot"
    print("PASS " + label + ": add, delete (totals, exports, restore), add from sheet")
    return serve.payload()

mongo2 = MongoStore(client=mongomock.MongoClient())
migrate(csv_copy, mongo2)
pa, pb = sku_flow(csv_copy, "CSV store"), sku_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree after add/delete/restore", pa, pb)

# ---- advertising, inventory snapshots, action tracker, per-SKU targets: both backends ----
def growth_flow(store, label):
    serve.STORE = store
    ids = [x["id"] for x in serve.payload()["skus"] if sum(x["q"]) > 0][:2]
    ads = (f"Date,Zepto_SKU_ID,Campaign,Ad_Spend,Attributed_Sales,Reported_ROAS\n2026-10-07,{ids[0]},Brand,500,2500,5\n"
           f"2026-10-08,{ids[0]},Brand,600,1800,3\n2026-10-08,{ids[1]},Search,300,0,0\n2026-10-08,NOT-A-SKU,Search,50,10,0.2\n").encode()
    inv = f"SKU ID,Location,Sellable Stock,Inbound Units\n{ids[0]},Bengaluru,120,50\n{ids[0]},Mumbai,40,0\n{ids[1]},Bengaluru,0,200\n".encode()
    r = serve.upload_ads(ads); serve.upload_ads(ads)                       # uploading twice must not double count
    assert (r["rows"], r["unmatched"]) == (4, ["NOT-A-SKU"]), r
    serve.upload_inventory(inv, "2026-10-08"); serve.upload_inventory(inv, "2026-10-08")
    serve.upload_inventory(inv.replace(b"120", b"90"), "2026-10-09")       # a newer snapshot becomes "latest"
    g = serve.growth_payload()
    assert len(g["ads"]) == 4 and round(sum(x[3] for x in g["ads"]), 2) == 1450.0, g["ads"]
    assert g["invDates"] == ["2026-10-08", "2026-10-09"] and len(g["invLatest"]) == 3
    assert g["invHist"][ids[0]] == [160.0, 130.0], g["invHist"]
    a = serve.save_action({"week_start": "2026-10-05", "sku_id": ids[0], "issue_type": "Low stock", "proposed_action": "Raise PO", "status": "bogus"})
    assert a["status"] == "Open" and a["id"] and a["created"]
    b = serve.save_action({**a, "status": "Completed", "actual_impact": "1200"})
    assert b["id"] == a["id"] and b["created"] == a["created"] and len(store.actions()) == 1 and store.actions().iloc[0]["status"] == "Completed"
    store.delete_action(a["id"]); assert len(store.actions()) == 0
    u = [{"sku_id": ids[0], "troas": 4, "utgt": 150}]
    assert serve.save_master(u, dry=True)["counts"]["troas"] == 1
    serve.save_master(u)
    t = next(x for x in serve.payload()["skus"] if x["id"] == ids[0]); assert (t["troas"], t["utgt"]) == (4.0, 150.0), t
    assert serve.save_master(serve.sheet_to_updates(serve.export_master("csv")[0]), dry=True)["saved"] == 0
    print("PASS " + label + ": ads, inventory snapshots, actions, targets")
    return {"ads": g["ads"], "invDates": g["invDates"], "invLatest": sorted(g["invLatest"]), "invHist": g["invHist"]}

ga, gb = growth_flow(csv_copy, "CSV store"), growth_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree on ads and inventory", ga, gb)

# ---- Zepto's campaign-level ads report: no dates, no SKU IDs; spread over the period you give ----
def campaign_flow(store, label):
    serve.STORE = store
    head = "CampaignName,BrandID,BrandName,CampaignType,Atc,Clicks,Cpc,Cpm,Daily_budget,Impressions,New_to_brand_user_percentage,Orders,Other_skus,Revenue,Roas,Robas,Same_skus,Spend,Status,Unique_considerations,Unique_reach\n"
    rep = (head + "Alpha,x,Ugaoo,AUCTION_UP_SELL,10,100,10,500,1000,2000,0,20,5,4000,4,4,15,1000,ACTIVE,0,0\n"
                  "Beta,x,Ugaoo,AUCTION_UP_SELL,2,10,10,800,500,300,0,0,0,0,0,0,0,300,PAUSED,0,0\n").encode()
    try:
        serve.upload_ads(rep); raise SystemExit(label + ": a report with no dates and no period was accepted")
    except ValueError:
        pass
    try:
        serve.upload_ads(rep, "2026-10-08", "2026-10-02"); raise SystemExit(label + ": reversed period accepted")
    except ValueError:
        pass
    r = serve.upload_ads(rep, "2026-10-02", "2026-10-08")
    assert (r["level"], r["spread_days"], r["campaigns"], r["rows"]) == ("campaign", 7, 2, 14), r
    g = serve.growth_payload()
    ads = [x for x in g["ads"] if x[8] == "c"]
    assert len(ads) == 14 and abs(sum(x[3] for x in ads) - 1300) < 0.2 and abs(sum(x[4] for x in ads) - 4000) < 0.2, (len(ads), sum(x[3] for x in ads))
    assert abs(sum(x[6] for x in ads) - 110) < 0.2 and abs(sum(x[7] for x in ads) - 20) < 0.05, "clicks and orders are spread too"
    assert g["adsStatus"] == {"Alpha": "ACTIVE", "Beta": "PAUSED"}, g["adsStatus"]
    sid = next(x["id"] for x in serve.payload()["skus"] if sum(x["q"]) > 0)
    serve.upload_ads(f"Date,Zepto_SKU_ID,Campaign,Ad_Spend,Attributed_Sales\n2026-10-05,{sid},Alpha,50,200\n".encode())
    lv = store.ads().groupby("level").size().to_dict()
    assert lv.get("campaign") == 14 and lv.get("sku") >= 1, "a SKU-level upload must not wipe the campaign rows: " + str(lv)
    serve.upload_ads(rep, "2026-10-02", "2026-10-08")
    assert store.ads().groupby("level").size().to_dict() == lv, "re-uploading the same period must replace, not add"
    serve.upload_ads(rep, "2026-10-09", "2026-10-09")
    assert (store.ads()["level"] == "campaign").sum() == 16, "a different period adds its own days"
    print("PASS " + label + ": campaign-level ads report (spread, status, levels, replace)")
    return sorted((x[0], x[2], x[3], x[4]) for x in serve.growth_payload()["ads"] if x[8] == "c")

ca, cb = campaign_flow(csv_copy, "CSV store"), campaign_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree on campaign-level ads", ca, cb)

# ---- Zepto PO dump: one row per PO line; a newer dump replaces those POs (status, ASN, GRN move on) ----
def po_flow(store, label):
    serve.STORE = store
    sid = next(x["id"] for x in serve.payload()["skus"] if sum(x["q"]) > 0)
    head = "PO No.,PO Date,Status,Vendor Name,Del Location,SKU,SKU Desc,EAN,MRP/RSP,Qty,Landing Cost,Total Amount,ASN Quantity,GRN Quantity,PO Expiry Date\n"
    dump = (head + f"P1,01 Oct 2026 06:15 am,PENDING_ACKNOWLEDGEMENT,Ugaoo,MUM-SS,{sid.upper()},Thing - 1 pc,890,699,50,479.00,23950.00,0,0,07 Nov 2026 11:59 pm\n"
                   "P1,01 Oct 2026 06:15 am,PENDING_ACKNOWLEDGEMENT,Ugaoo,MUM-SS,NOT-A-SKU,Other - 1 pc,891,249,60,179.00,10740.00,0,0,07 Nov 2026 11:59 pm\n"
                   f"P2,03 Oct 2026 10:00 am,COMPLETED,Ugaoo,GUR-SS,{sid},Thing - 1 pc,890,699,70,479.00,33530.00,70,56,15 Nov 2026 11:59 pm\n").encode()
    r = serve.upload_po(dump); serve.upload_po(dump)                       # uploading twice must not double count
    assert (r["pos"], r["lines"], r["first"], r["last"], r["unmatched_count"]) == (2, 3, "2026-10-01", "2026-10-03", 1), r
    po = serve.growth_payload()["po"]
    assert len(po) == 3 and po[0][1] == "2026-10-01" and po[0][2] == "2026-11-07", po
    assert any(x[5] == sid for x in po if x[0] == "P1"), "upper-case SKU IDs in the dump must match the sales SKU IDs"
    serve.upload_po((head + f"P1,01 Oct 2026 06:15 am,PENDING_GRN,Ugaoo,MUM-SS,{sid},Thing - 1 pc,890,699,50,479.00,23950.00,50,0,07 Nov 2026 11:59 pm\n").encode())
    po = serve.growth_payload()["po"]
    p1 = [x for x in po if x[0] == "P1"]
    assert len(po) == 2 and p1[0][3] == "PENDING_GRN" and p1[0][8] == 50, "a newer dump replaces the whole PO and keeps the others: " + str(po)
    print("PASS " + label + ": PO dump (dates, SKU match, replace by PO)")
    return sorted(po)

oa, ob = po_flow(csv_copy, "CSV store"), po_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree on POs", oa, ob)

# ---- Zepto GRN report: one row per received PO line with its GRN date; a GRN code in a newer file replaces its rows ----
def grn_flow(store, label):
    serve.STORE = store
    sid = next(x["id"] for x in serve.payload()["skus"] if sum(x["q"]) > 0)
    head = "PO Code,PO Created Date,PO Expiry Date,To Store Name,SKU ID,Product Name,PO Quantity,ASN Quantity,GRN Quantity,ASN Date,GRN Date,GRN Code,Cost Price,Total Amount\n"
    rep = (head + f"P2,2026-10-03T00:00:00Z,2026-11-15T23:59:59Z,GUR-SS,{sid.upper()},Thing - 1 pc,70,70,60,2026-10-05T00:00:00Z,2026-10-06T00:00:00Z,G1,479,28740\n"
                  "P9,2026-09-20T00:00:00Z,2026-10-30T23:59:59Z,MUM-SS,NOT-A-SKU,Other - 1 pc,20,20,20,2026-09-25T00:00:00Z,2026-10-02T00:00:00Z,G2,179,3580\n").encode()
    r = serve.upload_grn(rep); serve.upload_grn(rep)                       # uploading twice must not double count
    assert (r["lines"], r["grns"], r["pos"], r["first"], r["last"], r["units"], r["unmatched_count"]) == (2, 2, 2, "2026-10-02", "2026-10-06", 80.0, 1), r
    g = serve.growth_payload()["grn"]
    assert len(g) == 2 and any(x[2] == "P2" and x[6] == sid and x[1] == "2026-10-06" and x[10] == 60 for x in g), g
    serve.upload_grn((head + f"P2,2026-10-03T00:00:00Z,2026-11-15T23:59:59Z,GUR-SS,{sid},Thing - 1 pc,70,70,65,2026-10-05T00:00:00Z,2026-10-07T00:00:00Z,G1,479,31135\n").encode())
    g = serve.growth_payload()["grn"]
    assert len(g) == 2 and next(x for x in g if x[0] == "G1")[10] == 65, "a newer GRN code replaces its rows and keeps the others: " + str(g)
    print("PASS " + label + ": GRN report (dates, SKU match, replace by GRN code)")
    return sorted(g)

ra, rb = grn_flow(csv_copy, "CSV store"), grn_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree on GRNs", ra, rb)

# ---- GRN receipt PDFs (tools/grn_mail.py): no PO number and no SKU ID, only Zepto's VIN PO, location and product names ----
def receipt_flow(store, label):
    serve.STORE = store
    skus = [x for x in serve.payload()["skus"] if sum(x["q"]) > 0][:2]
    names = {x["id"]: serve.STORE.facts().names[x["id"]] for x in skus}
    a, b = skus[0]["id"], skus[1]["id"]
    po = ("PO No.,PO Date,Status,Del Location,SKU,SKU Desc,Qty,ASN Quantity,GRN Quantity\n"
          f"PR1,22 Oct 2026 12:09 pm,PENDING_GRN,LOC-A,{a},x - 1 pc,29,29,0\nPR1,22 Oct 2026 12:09 pm,PENDING_GRN,LOC-A,{b},y - 1 pc,13,13,0\n"
          f"PR2,22 Oct 2026 07:08 pm,PENDING_GRN,LOC-A,{a},x - 1 pc,51,51,0\n").encode()
    serve.upload_po(po)
    head = "GRN Code,GRN Date,VIN PO,To Store Name,Product Name,PO Quantity,ASN Quantity,GRN Quantity,Cost Price\n"
    clean = lambda n: re.sub(r"\s*\d+(\.\d+)?\s*(PIECE|GRAM|KILOGRAM|MILLILITRE)\s*$", "", n)   # receipts carry no pack size
    rec = (head + f"GR1,2026-10-26,VIN1,LOC-A,{clean(names[a])},29,29,29,173\nGR1,2026-10-26,VIN1,LOC-A,{clean(names[b])},13,13,12,156\n").encode()
    r = serve.upload_grn(rec)
    assert r["receipts"] == {"GR1": {"po": "PR1", "how": "SKU match"}} and r["unmatched_count"] == 0, r
    g = [x for x in serve.growth_payload()["grn"] if x[0] == "GR1"]
    assert sorted((x[2], x[6], x[10]) for x in g) == sorted([("PR1", a, 29.0), ("PR1", b, 12.0)]), g
    # a later receipt for the same VIN PO links through it, even at a location with no matching PO
    serve.upload_grn((head + f"GR2,2026-10-27,VIN1,LOC-B,{clean(names[a])},5,5,5,173\n").encode())
    assert {x[2] for x in serve.growth_payload()["grn"] if x[0] == "GR2"} == {"PR1"}
    # nothing matches: the receipt keeps its VIN PO so the inward still counts
    r = serve.upload_grn((head + f"GR3,2026-10-27,VIN9,LOC-Z,{clean(names[b])},7,7,7,156\n").encode())
    assert r["receipts"]["GR3"]["po"] == "VIN9", r
    # one product name under two SKU IDs, on two open POs with the same quantity: the name finds the lines, the receipt's
    # PO date picks the PO raised closest before it, and the line takes that PO's SKU ID
    serve.upload_po(("PO No.,PO Date,Status,Del Location,SKU,SKU Desc,Qty,ASN Quantity,GRN Quantity\n"
                     "PS1,19 Oct 2026 10:00 am,PENDING_GRN,LOC-S,SEEDID-OLD,UGAOO Balsam Seeds (Green, Pack of 200) - 1 pc,94,94,0\n"
                     "PS2,25 Oct 2026 10:00 am,ASN_CREATED,LOC-S,SEEDID-NEW,UGAOO Balsam Seeds (Green- Pack of 200) - 1 pc,94,94,0\n").encode())
    shead = "GRN Code,GRN Date,VIN PO,PO Created Date,To Store Name,Product Name,PO Quantity,ASN Quantity,GRN Quantity,Cost Price\n"
    r = serve.upload_grn((shead + "GR4,2026-10-26,VINS,2026-10-25,LOC-S,UGAOO Balsam Seeds (Green- Pack of 200),94,94,94,80\n").encode())
    assert r["receipts"]["GR4"]["po"] == "PS2", r
    assert {(x[2], x[6]) for x in serve.growth_payload()["grn"] if x[0] == "GR4"} == {("PS2", "seedid-new")}
    print("PASS " + label + ": GRN receipts (SKU by name, PO by quantities, then by VIN PO, else kept)")
    return sorted(x[:11] for x in serve.growth_payload()["grn"] if x[0] in ("GR1", "GR2", "GR3", "GR4"))

xa, xb = receipt_flow(csv_copy, "CSV store"), receipt_flow(mongo2, "MongoDB store")
same("CSV and MongoDB agree on GRN receipts", xa, xb)
print("\nAll storage checks passed.")
