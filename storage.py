"""Storage for the Zepto Sale Tracker.

Two interchangeable backends with the same methods:
  CsvStore    plain files in data/ (what you use on your own computer)
  MongoStore  MongoDB collections (what the live dashboard uses)

Everything the dashboard needs from storage is:
  facts()        days, SKU names, cities and the non-zero sales lines
  master()       the price/category list (one row per SKU)
  hist()         July/August monthly units from the old workbook
  save_master()  write the price list, back up the old one, log the changes
  merge_upload() add a daily sales CSV, replacing any dates it contains
  day_sources()  for each sales day, the export file it last came from (to spot days Zepto may still correct)
  setting()      small named settings kept with the data, such as where the Google Sheet backup goes
"""
import os, io, json, datetime, threading, uuid
import pandas as pd

COLS = ["Sales Date", "SKU Name", "SKU ID", "City", "Quantity", "GMV"]
EXTRA = {"Brand Name", "Manufacturer ID", "Manufacturer Name", "SKU Category"}
MASTER_COLS = ["sku_id", "name", "category", "lp", "sp", "sp_source", "deleted", "target_roas", "unit_target"]
LOG_COLS = ["when", "sku_id", "name", "field", "old", "new"]
ROW_COLS = COLS + ["dt"]
ADS_COLS = ["date", "sku_id", "product_name", "campaign", "spend", "sales", "reported_roas", "impressions", "clicks", "orders", "atc", "status", "level"]
ADS_NUM = ("spend", "sales", "reported_roas", "impressions", "clicks", "orders", "atc")
INV_COLS = ["date", "sku_id", "product_name", "location", "stock", "inbound"]
INV_NUM = ("stock", "inbound")
LISTING_COLS = ["sku_id", "product_name", "status", "updated"]
# Zepto Product Performance metrics per SKU and snapshot date. Kept as text so a blank (no figure) stays blank, not 0.
PERF_COLS = ["date", "sku_id", "product_name", "availability", "view_to_order", "wow", "mom", "contribution", "gmv", "qty"]
# Zepto purchase order lines (one row per PO and SKU), with what was shipped (ASN) and received (GRN) against each.
# store_code is Zepto's warehouse code (GUR003M): GRN receipts name the warehouse differently but their VIN PO starts with it.
# source is "mail" for POs read from Zepto's PO emails, "portal" (or blank, older uploads) for the vendor portal's PO dump.
PO_COLS = ["po_number", "po_date", "expiry_date", "status", "location", "vendor", "sku_id", "sku_code", "ean", "product_name",
           "mrp", "landing_cost", "qty", "asn_qty", "grn_qty", "amount", "store_code", "source"]
PO_NUM = ("mrp", "landing_cost", "qty", "asn_qty", "grn_qty", "amount")
# Zepto GRN report: one row per received PO line, with the GRN date and code. Matched to PO lines by PO number and SKU.
GRN_COLS = ["grn_code", "grn_date", "po_number", "po_date", "expiry_date", "location", "sku_id", "product_name",
            "po_qty", "asn_qty", "grn_qty", "asn_date", "cost_price", "amount", "vendor", "vin_po"]
GRN_NUM = ("po_qty", "asn_qty", "grn_qty", "cost_price", "amount")
ACT_COLS = ["id", "week_start", "sku_id", "product_name", "issue_type", "root_cause", "proposed_action", "expected_impact",
            "owner", "due_date", "status", "actual_impact", "learning", "created"]


def _shape(df, cols, num=()):
    for c in cols:
        if c not in df.columns:
            df[c] = 0.0 if c in num else ""
    for c in num:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    for c in cols:
        if c not in num:
            df[c] = df[c].fillna("").astype(str)
    return df[cols]


class Facts:
    """days: sorted ISO dates. names: Series sku_id -> latest name. cities: list. rows: non-zero sales lines."""
    def __init__(self, days, names, cities, rows):
        self.days, self.names, self.cities, self.rows = days, names, cities, rows


def _fix_master(df):
    """Older files have no 'deleted' column; treat those SKUs as not deleted."""
    for c in MASTER_COLS:
        if c not in df.columns:
            df[c] = 0 if c in ("deleted", "target_roas", "unit_target") else ""
    df["deleted"] = pd.to_numeric(df["deleted"], errors="coerce").fillna(0).astype(int)
    for c in ("target_roas", "unit_target"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    return df[MASTER_COLS]


def _clean_upload(raw_df):
    missing = [c for c in COLS if c not in raw_df.columns]
    if missing:
        raise ValueError("Missing columns: " + ", ".join(missing))
    new = raw_df[[c for c in raw_df.columns if c in set(COLS) | EXTRA]].copy()
    new["Sales Date"] = new["Sales Date"].astype(str)
    for s in set(new["Sales Date"]):
        pd.to_datetime(s, format="%d-%m-%Y")  # raises if the date format is wrong
    return new


def _upsert_many(coll, items, replace=False):
    """items: [(filter, document)]. One round trip with bulk_write; falls back to single writes only for the
    in-memory test double, which is older than the driver."""
    if not items:
        return
    try:
        from pymongo import UpdateOne, ReplaceOne
        op = ReplaceOne if replace else UpdateOne
        coll.bulk_write([op(f, d, upsert=True) for f, d in items], ordered=False)
    except TypeError as e:
        if "sort" not in str(e):
            raise
        for f, d in items:
            coll.replace_one(f, d, upsert=True) if replace else coll.update_one(f, d, upsert=True)


def _sort_dates(dates):
    return sorted(dates, key=lambda s: pd.to_datetime(s, format="%d-%m-%Y"))


# --------------------------------------------------------------------------------------- CSV files
class CsvStore:
    kind = "csv"

    def __init__(self, root):
        d = os.environ.get("DATA_DIR") or os.path.join(root, "data")
        self.ads_f, self.inv_f, self.act_f = (os.path.join(d, n) for n in ("ads_all.csv", "inventory_all.csv", "actions.csv"))
        self.listing_f, self.perf_f = os.path.join(d, "listing.csv"), os.path.join(d, "perf_all.csv")
        self.po_f, self.grn_f = os.path.join(d, "po_all.csv"), os.path.join(d, "grn_all.csv")
        self.sales, self.master_f, self.hist_f = (os.path.join(d, n) for n in ("sales_all.csv", "master_prices.csv", "monthly_history.csv"))
        self.log_f, self.backups = os.path.join(d, "mapping_log.csv"), os.path.join(d, "backups")
        self.lock = threading.Lock()

    @staticmethod
    def _atomic(df, path):
        tmp = path + ".tmp"
        df.to_csv(tmp, index=False)
        os.replace(tmp, path)  # swap in, so a crash mid-write cannot damage the saved file

    def ping(self):
        return os.path.exists(self.sales)

    def facts(self):
        d = pd.read_csv(self.sales)[COLS]
        d["dt"] = pd.to_datetime(d["Sales Date"], format="%d-%m-%Y")
        d[["Quantity", "GMV"]] = d[["Quantity", "GMV"]].fillna(0)
        names = d.sort_values("dt").groupby("SKU ID")["SKU Name"].last()
        days = [pd.Timestamp(x).strftime("%Y-%m-%d") for x in sorted(d.dt.unique())]
        rows = d[(d.Quantity > 0) | (d.GMV > 0)].reset_index(drop=True)
        rows["Quantity"] = rows["Quantity"].astype(int)  # whole units, same as the MongoDB backend
        return Facts(days, names, sorted(d["City"].dropna().unique()), rows)

    def master(self):
        return _fix_master(pd.read_csv(self.master_f) if os.path.exists(self.master_f) else pd.DataFrame(columns=MASTER_COLS))

    def hist(self):
        out = {}
        if os.path.exists(self.hist_f):
            h = pd.read_csv(self.hist_f)
            for col in h.columns[1:]:
                out[col] = {r["SKU ID"]: int(r[col]) for _, r in h.iterrows()}
        return out

    def save_master(self, df, log):
        os.makedirs(self.backups, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.master().to_csv(os.path.join(self.backups, f"master_prices_{stamp}.csv"), index=False)
        for old in sorted(os.listdir(self.backups))[:-50]:
            os.remove(os.path.join(self.backups, old))
        self._atomic(df, self.master_f)
        prev = pd.read_csv(self.log_f) if os.path.exists(self.log_f) else pd.DataFrame(columns=LOG_COLS)
        self._atomic(pd.concat([prev, pd.DataFrame(log, columns=LOG_COLS)], ignore_index=True), self.log_f)

    # ---- advertising, inventory snapshots and the action tracker
    def _tbl(self, path, cols, num=()):
        df = pd.read_csv(path, dtype=str, keep_default_na=False) if os.path.exists(path) else pd.DataFrame(columns=cols)
        return _shape(df, cols, num)

    def ads(self):
        df = self._tbl(self.ads_f, ADS_COLS, ADS_NUM)
        df["level"] = df["level"].replace("", "sku")
        return df

    def inventory(self):
        return self._tbl(self.inv_f, INV_COLS, INV_NUM)

    def _merge_dated(self, path, cols, num, new):
        new = _shape(new.copy(), cols, num)
        dates = sorted(set(new["date"]))
        with self.lock:
            kept = self._tbl(path, cols, num)
            kept = kept[~kept["date"].isin(dates)]
            self._atomic(pd.concat([kept, new], ignore_index=True), path)
        return dates

    def merge_ads(self, new):
        new = _shape(new.copy(), ADS_COLS, ADS_NUM)
        with self.lock:
            kept = self.ads()
            drop = pd.Series(False, index=kept.index)
            for lv, g in new.groupby("level"):
                drop |= (kept["level"] == lv) & kept["date"].isin(set(g["date"]))
            self._atomic(pd.concat([kept[~drop], new], ignore_index=True), self.ads_f)
        return sorted(set(new["date"]))

    def merge_inventory(self, new):
        return self._merge_dated(self.inv_f, INV_COLS, INV_NUM, new)

    def perf(self):
        return self._tbl(self.perf_f, PERF_COLS)

    def merge_perf(self, new):
        return self._merge_dated(self.perf_f, PERF_COLS, (), new)

    def _merge_keyed(self, path, cols, num, new, key):
        """Rows whose key (PO number, GRN code) is in the upload are replaced by the upload; all other rows are kept."""
        new = _shape(new.copy(), cols, num)
        with self.lock:
            kept = self._tbl(path, cols, num)
            kept = kept[~kept[key].isin(set(new[key]))]
            self._atomic(pd.concat([kept, new], ignore_index=True), path)
        return sorted(set(new[key]))

    def po(self):
        return self._tbl(self.po_f, PO_COLS, PO_NUM)

    def merge_po(self, new):
        """Every PO in the upload replaces that PO's old lines (status, ASN and GRN move on); other POs are kept."""
        return self._merge_keyed(self.po_f, PO_COLS, PO_NUM, new, "po_number")

    def grn(self):
        return self._tbl(self.grn_f, GRN_COLS, GRN_NUM)

    def merge_grn(self, new):
        return self._merge_keyed(self.grn_f, GRN_COLS, GRN_NUM, new, "grn_code")

    def listing(self):
        return self._tbl(self.listing_f, LISTING_COLS)

    def merge_listing(self, new):
        """Continue / Discontinue status per SKU. Uploaded SKUs overwrite their old status; the rest are kept."""
        new = _shape(new.copy(), LISTING_COLS)
        with self.lock:
            kept = self.listing()
            kept = kept[~kept["sku_id"].isin(set(new["sku_id"]))]
            self._atomic(pd.concat([kept, new], ignore_index=True), self.listing_f)

    def actions(self):
        return self._tbl(self.act_f, ACT_COLS)

    def save_action(self, row):
        with self.lock:
            df = self._tbl(self.act_f, ACT_COLS)
            df = df[df["id"] != row["id"]]
            self._atomic(pd.concat([df, _shape(pd.DataFrame([row]), ACT_COLS)], ignore_index=True), self.act_f)

    def delete_action(self, aid):
        with self.lock:
            df = self._tbl(self.act_f, ACT_COLS)
            self._atomic(df[df["id"] != aid], self.act_f)

    def merge_upload(self, raw_df):
        new = _clean_upload(raw_df)
        dates = set(new["Sales Date"])
        with self.lock:
            old = pd.read_csv(self.sales)
            kept = old[~old["Sales Date"].astype(str).isin(dates)]
            self._atomic(pd.concat([kept, new], ignore_index=True), self.sales)
        return _sort_dates(dates)

    def day_sources(self):
        p = os.path.join(os.path.dirname(self.sales), "day_sources.json")
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}

    def set_day_sources(self, upd):
        """upd: {YYYY-MM-DD: {"exported": ISO time or "", "file": name, "uploaded_at": ISO time}}"""
        p = os.path.join(os.path.dirname(self.sales), "day_sources.json")
        with self.lock:
            d = self.day_sources()
            d.update(upd)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(d, fh, indent=1, sort_keys=True)
            os.replace(tmp, p)

    def setting(self, key, default=None):
        p = os.path.join(os.path.dirname(self.sales), "settings.json")
        return (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}).get(key, default)

    def set_setting(self, key, value):
        """value: anything JSON can hold; None removes the setting"""
        p = os.path.join(os.path.dirname(self.sales), "settings.json")
        with self.lock:
            d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
            if value is None:
                d.pop(key, None)
            else:
                d[key] = value
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(d, fh, indent=1, sort_keys=True)
            os.replace(tmp, p)


# --------------------------------------------------------------------------------------- MongoDB
class MongoStore:
    """Collections: sales (non-zero lines), days, skus, meta, master, master_backups, monthly_history, mapping_log."""
    kind = "mongo"

    def __init__(self, uri=None, db="zepto_tracker", client=None):
        if client is None:
            from pymongo import MongoClient
            client = MongoClient(uri, serverSelectionTimeoutMS=8000, appname="zepto-sale-tracker")
        self.db = client[db]
        self.lock = threading.Lock()
        self._cache, self._cache_at = None, 0.0
        self.db.sales.create_index([("date", 1), ("sku_id", 1)])
        self.db.sales.create_index([("batch", 1)])
        self.db.master.create_index([("sku_id", 1)], unique=True)
        self.db.monthly_history.create_index([("month", 1), ("sku_id", 1)])
        self.db.mapping_log.create_index([("when", -1)])
        self.db.ads.create_index([("date", 1), ("sku_id", 1)])
        self.db.inventory.create_index([("date", 1), ("sku_id", 1)])
        self.db.actions.create_index([("id", 1)], unique=True)
        self.db.listing.create_index([("sku_id", 1)], unique=True)
        self.db.perf.create_index([("date", 1), ("sku_id", 1)])
        self.db.po.create_index([("po_number", 1)])
        self.db.grn.create_index([("grn_code", 1)])

    def ping(self):
        self.db.command("ping")
        return True

    def _drop_cache(self):
        self._cache = None

    def facts(self):
        import time
        if self._cache is not None and time.time() - self._cache_at < 60:  # short cache; any write clears it
            return self._cache
        rows = list(self.db.sales.find({}, {"_id": 0, "date": 1, "sku_id": 1, "sku_name": 1, "city": 1, "qty": 1, "gmv": 1}))
        df = pd.DataFrame(rows, columns=["date", "sku_id", "sku_name", "city", "qty", "gmv"])
        df["dt"] = pd.to_datetime(df["date"], format="%Y-%m-%d")
        df["Sales Date"] = df["dt"].dt.strftime("%d-%m-%Y")
        df = df.rename(columns={"sku_name": "SKU Name", "sku_id": "SKU ID", "city": "City", "qty": "Quantity", "gmv": "GMV"})[ROW_COLS]
        days = sorted(x["_id"] for x in self.db.days.find({}))
        names = pd.Series({x["_id"]: x["name"] for x in self.db.skus.find({})}, dtype=object)
        meta = self.db.meta.find_one({"_id": "cities"}) or {"list": []}
        self._cache, self._cache_at = Facts(days, names, sorted(meta["list"]), df), time.time()
        return self._cache

    def master(self):
        rows = list(self.db.master.find({}, {"_id": 0}))
        return _fix_master(pd.DataFrame(rows) if rows else pd.DataFrame(columns=MASTER_COLS))

    def hist(self):
        out = {}
        for x in self.db.monthly_history.find({}):
            out.setdefault(x["month"], {})[x["sku_id"]] = int(x["units"])
        return out

    def save_master(self, df, log):
        with self.lock:
            old = self.master()
            if len(old):
                self.db.master_backups.insert_one({"when": datetime.datetime.utcnow(), "rows": old.to_dict("records")})
                for stale in list(self.db.master_backups.find({}, {"_id": 1}).sort("when", -1).skip(50)):
                    self.db.master_backups.delete_one({"_id": stale["_id"]})
            _upsert_many(self.db.master, [({"sku_id": r["sku_id"]}, {k: (r[k].item() if hasattr(r[k], "item") else r[k]) for k in MASTER_COLS}) for r in df.to_dict("records")], replace=True)
            if log:
                self.db.mapping_log.insert_many([dict(zip(LOG_COLS, [str(x) for x in row])) for row in log])
            self._drop_cache()

    # ---- advertising, inventory snapshots and the action tracker
    def _rows(self, coll, cols, num=()):
        rows = list(coll.find({}, {"_id": 0, "batch": 0}))
        return _shape(pd.DataFrame(rows) if rows else pd.DataFrame(columns=cols), cols, num)

    def ads(self):
        df = self._rows(self.db.ads, ADS_COLS, ADS_NUM)
        df["level"] = df["level"].replace("", "sku")
        return df

    def inventory(self):
        return self._rows(self.db.inventory, INV_COLS, INV_NUM)

    def _merge_dated(self, coll, cols, num, new):
        new = _shape(new.copy(), cols, num)
        dates, batch = sorted(set(new["date"])), uuid.uuid4().hex
        docs = [dict(r, batch=batch) for r in new.to_dict("records")]
        with self.lock:
            for i in range(0, len(docs), 5000):
                coll.insert_many(docs[i:i + 5000])
            coll.delete_many({"date": {"$in": dates}, "batch": {"$ne": batch}})  # new rows are in, now drop the old ones
        return dates

    def merge_ads(self, new):
        new = _shape(new.copy(), ADS_COLS, ADS_NUM)
        batch = uuid.uuid4().hex
        docs = [dict(r, batch=batch) for r in new.to_dict("records")]
        with self.lock:
            for i in range(0, len(docs), 5000):
                self.db.ads.insert_many(docs[i:i + 5000])
            for lv, g in new.groupby("level"):  # new rows are in, now drop the old ones of the same kind for those dates
                self.db.ads.delete_many({"level": lv, "date": {"$in": sorted(set(g["date"]))}, "batch": {"$ne": batch}})
        return sorted(set(new["date"]))

    def merge_inventory(self, new):
        return self._merge_dated(self.db.inventory, INV_COLS, INV_NUM, new)

    def perf(self):
        return self._rows(self.db.perf, PERF_COLS)

    def merge_perf(self, new):
        return self._merge_dated(self.db.perf, PERF_COLS, (), new)

    def _merge_keyed(self, coll, cols, num, new, key):
        new = _shape(new.copy(), cols, num)
        keys, batch = sorted(set(new[key])), uuid.uuid4().hex
        docs = [dict(r, batch=batch) for r in new.to_dict("records")]
        with self.lock:
            for i in range(0, len(docs), 5000):
                coll.insert_many(docs[i:i + 5000])
            coll.delete_many({key: {"$in": keys}, "batch": {"$ne": batch}})  # new rows are in, now drop the old ones
        return keys

    def po(self):
        return self._rows(self.db.po, PO_COLS, PO_NUM)

    def merge_po(self, new):
        return self._merge_keyed(self.db.po, PO_COLS, PO_NUM, new, "po_number")

    def grn(self):
        return self._rows(self.db.grn, GRN_COLS, GRN_NUM)

    def merge_grn(self, new):
        return self._merge_keyed(self.db.grn, GRN_COLS, GRN_NUM, new, "grn_code")

    def listing(self):
        return self._rows(self.db.listing, LISTING_COLS)

    def merge_listing(self, new):
        new = _shape(new.copy(), LISTING_COLS)
        with self.lock:
            _upsert_many(self.db.listing, [({"sku_id": r["sku_id"]}, {c: r[c] for c in LISTING_COLS}) for r in new.to_dict("records")], replace=True)

    def actions(self):
        return self._rows(self.db.actions, ACT_COLS)

    def save_action(self, row):
        self.db.actions.replace_one({"id": row["id"]}, {c: str(row.get(c, "")) for c in ACT_COLS}, upsert=True)

    def delete_action(self, aid):
        self.db.actions.delete_one({"id": aid})

    def merge_upload(self, raw_df):
        new = _clean_upload(raw_df)
        new["iso"] = pd.to_datetime(new["Sales Date"], format="%d-%m-%Y").dt.strftime("%Y-%m-%d")
        new[["Quantity", "GMV"]] = new[["Quantity", "GMV"]].fillna(0)
        dates_iso = sorted(new["iso"].unique())
        batch = uuid.uuid4().hex
        nz = new[(new.Quantity > 0) | (new.GMV > 0)]
        docs = [dict(date=d, sku_id=k, sku_name=n, city=c, qty=int(q), gmv=float(g), batch=batch)
                for d, k, n, c, q, g in zip(nz["iso"], nz["SKU ID"], nz["SKU Name"], nz["City"], nz["Quantity"], nz["GMV"])]
        with self.lock:
            for i in range(0, len(docs), 5000):
                self.db.sales.insert_many(docs[i:i + 5000])
            # the new lines are in, now drop the old lines for those dates (so a failure never loses data)
            self.db.sales.delete_many({"date": {"$in": dates_iso}, "batch": {"$ne": batch}})
            _upsert_many(self.db.days, [({"_id": d}, {"$set": {"uploaded": datetime.datetime.utcnow()}}) for d in dates_iso])
            seen = {x["_id"]: x.get("last_seen", "") for x in self.db.skus.find({})}
            latest = new.sort_values("iso").groupby("SKU ID").agg(name=("SKU Name", "last"), last=("iso", "last"))
            _upsert_many(self.db.skus, [({"_id": k}, {"$set": {"name": r["name"], "last_seen": r["last"]}})
                                        for k, r in latest.iterrows() if k not in seen or r["last"] >= seen[k]])
            cities = [c for c in new["City"].dropna().unique()]
            if cities:
                self.db.meta.update_one({"_id": "cities"}, {"$addToSet": {"list": {"$each": cities}}}, upsert=True)
            self._drop_cache()
        return _sort_dates(set(new["Sales Date"]))

    def day_sources(self):
        """Days uploaded before export times were recorded fall back to their upload time: the export cannot be later.
        (The CSV store has no upload times, so its older days stay unknown.)"""
        out = {}
        for x in self.db.days.find({}):
            if x.get("uploaded_at"):
                out[x["_id"]] = {k: x.get(k, "") for k in ("exported", "file", "uploaded_at")}
            elif isinstance(x.get("uploaded"), datetime.datetime):
                t = x["uploaded"].replace(tzinfo=datetime.timezone.utc).isoformat(timespec="seconds")
                out[x["_id"]] = {"exported": t, "file": "", "uploaded_at": t}
        return out

    def set_day_sources(self, upd):
        _upsert_many(self.db.days, [({"_id": d}, {"$set": v}) for d, v in upd.items()])

    def setting(self, key, default=None):
        x = self.db.settings.find_one({"_id": key})
        return x["value"] if x else default

    def set_setting(self, key, value):
        if value is None:
            self.db.settings.delete_one({"_id": key})
        else:
            self.db.settings.replace_one({"_id": key}, {"_id": key, "value": value}, upsert=True)

    def load_history_rows(self, hist):
        """Used by the migration: hist is {month: {sku_id: units}}."""
        _upsert_many(self.db.monthly_history, [({"month": m, "sku_id": k}, {"$set": {"units": int(u)}}) for m, d in hist.items() for k, u in d.items()])

    def load_log_rows(self, log_df):
        if len(log_df):
            self.db.mapping_log.insert_many(log_df.astype(str).to_dict("records"))


def make_store(root):
    uri = os.environ.get("MONGODB_URI", "").strip()
    return MongoStore(uri, os.environ.get("MONGODB_DB", "zepto_tracker")) if uri else CsvStore(root)
