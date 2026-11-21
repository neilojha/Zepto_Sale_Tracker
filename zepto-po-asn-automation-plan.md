# Zepto PO acknowledgement and ASN automation: plan

Ugaoo Agritech · 3 Nov 2026

This plan is based on four sources:
- a walkthrough of the live Zepto Vendor Portal (brands.zepto.co.in) on 3 Nov 2026, plus a reading of the portal's page code;
- public research;
- three independently drafted plans, scored by two judges;
- an adversarial review that raised 23 issues, all of which are folded in below.

**(unconfirmed)** marks anything not yet seen working. Check those items in Phase 0 before relying on them.

---

## 1. Recommendation

1. **Fix the backlog before building anything.** In the last 30 days, the portal shows 40 POs pending acknowledgement, 40 open to fulfil and 60 cancelled. Every open PO is still unacknowledged, and more POs were cancelled than fulfilled.
   - Find out why they were cancelled. Unacknowledged POs being auto-cancelled is one plausible reason **(unconfirmed)**.
   - Clear the current queue by hand this week (§3).
2. **Ask Zepto for real automation in week 1.** Zepto runs an **EDI API that it approves account by account**. Unicommerce's documentation says POs are fetched through it and ASNs are pushed automatically on manifest close. The portal code also contains a bulk ASN CSV upload, an `asn-automation` endpoint and a per-user "create ASN" permission, none of which is switched on for Ugaoo. Getting either of these switched on is the only route to genuine automation.
3. **Check Openleaf first.** Openleaf's website names Ugaoo as a customer and claims to pull POs "from vendor portals", book slots, generate invoices and handle GRN claims. Before building anything, find out:
   - whether Openleaf is in use;
   - whether it is what created the FRESH-hub ASNs in bulk on 31 Oct;
   - whether it connects through Zepto's EDI or by logging into the portal.
4. **Meanwhile, build "PO Desk", a local prep tool that never talks to Zepto.** A person downloads files from the portal. PO Desk then:
   - checks each PO against Ugaoo's own masters (price, MRP, EAN, GST);
   - produces an acknowledgement checklist and a ready-to-upload ASN pack;
   - keeps a PO → ASN → GRN ledger;
   - sends deadline and shortfall alerts.

   The human still does the clicks, in about 4–6 minutes per PO, with evidence behind every attestation.
5. **No portal robots and no token replay.** Zepto's API sits behind AWS WAF bot control. A script that reuses browser session or WAF tokens gets around that protection. Our own tooling blocked even a read-only attempt. Driving the portal UI with Playwright or RPA stays off unless Zepto clears it in writing.
6. **The value is in avoiding errors, not saving clicks.** The money is lost through:
   - false "I have verified the MRP and Cost price" attestations;
   - MRP cost-sheet fallbacks;
   - wrong invoice values;
   - expired or cancelled POs;
   - GRN shortfalls (for example, an ASN of 219 units against a GRN of 200, and payment follows GRN).
7. **Effort, realistically:**
   - **v1** (acknowledgement checklist, ASN CSV generator, shortfall sheet): about 8–10 dev-days.
   - **Full build** (ledger, ERP bridge, GRN reconciliation): about 30–40 dev-days including contingency, over 8–10 weeks.
   - **Plus:** about 5–8 ops-days to build the masters.

---

## 2. Ground rules

| We will not | Why |
|---|---|
| Call `fcc.zepto.co.in` or `brands.zepto.co.in` from code, reuse `Authorization` or `x-aws-waf-token` values, intercept requests or scrape | It gets around Zepto's AWS WAF bot control and risks the account. Enforce it in code: no HTTP client for Zepto domains, and a unit test that fails if `zepto.co.in` appears in code or config |
| Drive the portal with Playwright, Selenium or RPA | It needs Zepto's written clearance, and would likely still trip bot control |
| Store or share Zepto passwords | Each operator signs in by hand |
| Acknowledge a PO without a check report | The dialog makes Ugaoo attest to MRP and cost |
| Create an ASN on an unacknowledged PO | The button is enabled, but it is unknown whether Zepto accepts this |
| Generate invoices, IRNs or e-way bills | These stay in the ERP. PO Desk only checks that they exist and match |
| Hire a "Zepto automation" vendor on the strength of its marketing | First get written confirmation that it uses Zepto's EDI API, not your portal login |

---

## 3. Phase 0: the first 1–2 weeks (no code)

**A. Stop the bleeding (days 1–3)**
- **Find out why POs were cancelled.** Export **All PO** for 90 days. For each cancelled PO, note whether it was acknowledged, whether it had an ASN, and its age when it was cancelled.
- **Phone the KAM.** Ask for the acknowledgement SLA and the auto-cancel rules.
- **Clear the 40 pending POs by hand.** Use a two-person MRP and cost check against the current price list, and log each check in a sheet.
- **Acknowledge twice a day** (10:00 and 16:00) until the SLA is known.
- **Start with the earliest expiry.** The oldest pending POs expire on 30 Nov.

**B. Send the Zepto ticket.** An authorised signatory sends it, with the KAM copied. Log the reference and chase weekly. The questions are in §10.

**C. Find out who already touches Zepto, inside Ugaoo**
- **FRESH ASNs:** who created the bulk ASNs on the KW FRESH hubs at 1:36 pm on 31 Oct? Check the plants and dispatch team, and look for a creator field on the ASN detail page.
- **Dark-store ASNs:** who creates the CG-11125 ASNs (IDs starting DED…, for Dehradun dark stores)?
- **Acknowledgement order:** on the POs in that FRESH batch, did "PO Acknowledged" come before "ASN Created"? This partly answers whether Zepto accepts an ASN before acknowledgement.
- **Existing tools:** check Openleaf and Unicommerce contracts, and confirm how each connects to Zepto.
- **Ownership:** agree **one ASN owner per vendor code** before PO Desk packs anything for that code.

**D. Collect samples and run tests**
- **The PO list export:** is it line-level (EAN, cost, MRP)? If so, PO PDF parsing drops out.
- **10 PO PDFs** across vendor codes and raising entities (KIRA, CMGS, KWPL).
- **The ASN CSV template, plus a feasibility test:** the "Download Template" link sits in Step 2 of the Create ASN panel, and Step 1 needs an invoice PDF. Test on one real PO with a real invoice whether the template can be reached without completing Step 1. If it can't, PO Desk generates the CSV offline from a fingerprinted copy of the header.
- **The MRP cost-sheet template**, and any past fallbacks the team remembers.
- **Watch the first real acknowledgement:**
  - Does the dialog match what was read from the code?
  - Can several POs be ticked at once?
- **Multiple ASNs per PO:** does any PO in the ASN list have more than one ASN ID?

**E. Settle the money rules from data**
- **Invoice Value basis:** match 10 existing ASNs' Total Value against their ERP invoices to see whether Zepto expects the value with or without GST. Zepto's written answer then confirms it.
- **Vendor-code identity (finance):** verify the GSTIN, PAN, bank account and last remittance for each vendor code, using the Payments and Accounts Receivable pages. KK-31002 is spelled "UGAOO ARITECH" in Zepto's master. Check that it is not a stale or duplicate code before asking Zepto to change anything.

**F. Measure a baseline and decide go/no-go.** Measure minutes per PO today, and the last 90 days of:
- cancelled PO value;
- GRN shortfall value;
- fallback count.

Build only if the losses justify it.

**G. Review the existing projects.** I could not read `C:\bigbasket_automation` or `Documents\zepto-sales-tracker` in this session. See §11 for what to check in each.

**Exit criteria:**
- the cancellation causes are known;
- the backlog is cleared;
- the line-level data source is chosen;
- the template's reachability is known;
- the Invoice Value basis is inferred;
- the ASN owners are agreed;
- the go/no-go decision is taken.

---

## 4. PO Desk design

**What it is.** A Python tool on **one designated Windows PC**. It reads files and writes files, and sends nothing to Zepto. Match the stack and conventions of `C:\bigbasket_automation` once someone has reviewed it.

**Folders:**
- `C:\zepto_po_desk\inbox\YYYY-MM-DD\`: portal downloads;
- `invoices\`: ERP PDFs plus the register export;
- `masters\masters.xlsx`;
- `out\`: checklists, packs and digests;
- `data\podesk.db`: SQLite. Keep it out of OneDrive-synced folders, and back it up nightly with `.backup`.

**Operator interface.** Operators work through a double-click `.bat` menu and an xlsx **click sheet**, not a command line. Operators type ASN IDs and statuses into the click sheet, and the next ingest reads them back. The next day's ASN-list export fills in anything that was missed and flags conflicts.

**What PO Desk does**

| Step | What it does |
|---|---|
| Ingest | Reads the **All PO** export (date range of at least 60 days; checks that the range covers the oldest open PO in the ledger), PO PDFs, the ASN list and the ERP register. De-duplicates files by hash and versions PO snapshots. A PO missing from the export becomes UNKNOWN; only an explicit "Cancelled" counts as cancelled. Detects ASN quantity created by anyone else |
| Check | Runs the acknowledgement gate (§5), writes a checklist (GREEN/AMBER/RED) and a check report for each PO |
| Pack | Matches ERP invoices to POs, runs the ASN gate (§6), writes the ASN CSV, the renamed invoice PDF and the click sheet |
| Reconcile | Compares the ledger with the exports, and ASN quantity with GRN quantity |
| Digest | Sends the alerts in §8 |

**Masters (each with a named owner and effective dates)**
- **`sku_crosswalk`.**
  - **Key:** the Zepto SKU UUID, with EAN as an attribute. The loader warns about shared EANs rather than rejecting them.
  - **Fields:** internal SKU, case pack, HSN, GST rate and cess, and the document type (tax invoice or bill of supply, as the CA classifies each plant and plant-plus-planter SKU).
  - **Barcode:** a "printed barcode verified" date, from a one-time warehouse scan.
- **`price_master`.** Vendor code × SKU (× hub, if prices differ by hub), with cost before tax, MRP, an "MRP effective from" date and a finance approval reference.
- **`vendor_codes`.** A verified GSTIN, PAN and bank account; the allowed ship-from warehouses (only in that GSTIN's state); the invoice series; the ASN owner; the channel (`manual` / `bulk_csv` / `partner` / `api`); and Zepto's spelling of the vendor name.
- **`buyer_entities`.** Raising entity × state → buyer GSTIN, read from the PO PDFs.
- **`hubs`.** Location code, hub type (mother hub or dark store), state, transit days from each warehouse, GRN lag (start at 3 days), receiving window.
- **`settings`.** Tolerances, lead times, the Invoice Value basis, alert thresholds.

Seed the masters from Ugaoo's Zepto catalog/listing sheet and its product master, not by downloading hundreds of PO PDFs.

**Where each ASN field comes from**

| Portal field | Source | Check |
|---|---|---|
| PO No | Ledger | Acknowledged; seen open at the latest ingest |
| Invoice No | ERP register, matched by the PO reference (e-invoice `PORefr`) or a naming rule | Unique in the financial year; not on any live ASN |
| Invoice Value | ERP register | Matches the expected ASN value (PO cost × qty, on the agreed basis) within the larger of ₹1 and 0.1%; equals the PDF total |
| Delivery Date | Dispatch date + hub transit days | Between today and (expiry − GRN lag). Printed as `12/05/2026 (05 Dec 2026)` to avoid day/month mix-ups |
| Invoice PDF | ERP PDF renamed `<PO>_<InvNo>.pdf` | Digitally generated (not a scan); one invoice per file; contains the invoice number, PO number, total and the IRN/QR; each line prints EAN, HSN, MRP, unit cost and tax |
| ASN qty per EAN (CSV) | Warehouse-confirmed packed qty, mapped through the crosswalk | At most the unfulfilled qty; adds up to the invoice qty; total qty and value above 0; headers match the template's fingerprint |

---

## 5. Acknowledgement gate (G1)

**RED for data reasons.** These are Ugaoo's own data problems. Ops resolves them within 4 working hours, using the PO PDF and the masters:
- the vendor code, location or raising entity is not in the masters;
- the PO could not be parsed;
- an EAN or UUID is unmapped;
- two lines share an EAN. The ASN CSV is keyed on EAN, so such a PO can't be split.

**RED for commercial reasons.** These go to the KAM, asking for an amendment or cancellation, with a reason code:
- **MRP:** the PO MRP differs from the master MRP.
- **Cost:** the PO cost differs from the price master (default tolerance ±₹0.01 per line), or cost is not below MRP.
- **Tax rate:** HSN, GST rate or cess is wrong.
- **Tax type:** IGST versus CGST+SGST doesn't match the supplier GSTIN's state against the buyer GSTIN's state.
- **Bill-to/ship-to:** the buyer GSTIN's state differs from the hub's state. Keep it RED until the CA rules on it.
- **Expiry:** expiry is before today + lead time + transit + GRN lag.
- **Mixed GST:** the PO mixes taxable and non-GST lines. Keep it RED until Zepto says how to raise the ASN (§10).
- **Someone else:** the PO already has ASN quantity created outside PO Desk.

**AMBER: a named approver decides**
- The SKU's MRP changed in the last 90 days and the warehouse has not confirmed the printed MRP on the stock.
- The SKU's barcode has not been verified.
- Projected fill rate is below 90% (once stock data exists).
- A quantity is not a multiple of the case pack.
- Volume is unusual compared with history.
- Live plants may not be ready in time.

**Committing to a shortfall.** Acknowledgement covers the whole PO. If Ugaoo knowingly cannot fill part of it:
- write the committed qty per EAN in Remarks, in a fixed format;
- email the KAM the same day;
- store the commitment, so fill rate can be reported against both the commitment and the PO.

**Click path (about 30 seconds; the dialog is unconfirmed until Phase 0 D):**
1. Tick one PO and click Acknowledge.
2. Check that the dialog names the right PO.
3. Enter the remark `PODesk CHK-<id>` and click Acknowledge.
4. Mark it done on the click sheet.

**Guarding against rubber-stamping.** The checklist shows only the differences from the masters. A lead re-checks five random GREEN acknowledgements each week. Approvals are recorded with `podesk approve` under the approver's own Windows login, not by typing a name into the sheet.

**KW (FRESH) codes** go through ingest, check and the digest from day 1, because acknowledging carries no duplicate-ASN risk. PO Desk does not build ASN packs for KW codes until their ASN owner is agreed.

---

## 6. ASN and dispatch

**The order of steps is fixed:**
1. The warehouse confirms the packed qty.
2. The ERP invoices the **packed** qty, at **PO cost**.
3. PO Desk builds the pack.
4. The ASN is created in the portal.
5. The ASN ID and invoice number go on the LR or delivery challan.
6. The goods are dispatched.

**G2: the pack gate. Build a pack only when all of these hold:**
- The PO is acknowledged and unchanged since it was checked.
- An invoice is matched.
- Every invoice line rate equals the PO cost (±₹0.01), and there are no charges that aren't on the PO.
- Supplier GSTIN, buyer GSTIN, and each line's HSN, rate and tax type all match the PO.
- The invoice value is within tolerance of the expected ASN value.
- The IRN exists (or a bill of supply for exempt lines, as the CA advises), and the e-way bill exists if one is needed.

**G3: the portal click path (about 90 seconds):**
1. Confirm the PO is still open, and that its ASN tab doesn't already show this invoice number.
2. Create ASN → paste the Invoice No, Value and Delivery Date → choose the PDF from the pack.
3. Upload the pack CSV. Check "PO Unfulfilled Qty" and the "Create ASN for **X Units**?" confirm screen against the click sheet. **Stop if anything differs.**
4. Click Create ASN, and type the ASN ID into the click sheet.

If the result is unclear (a timeout, or the tab closed), mark it **UNKNOWN** and check the ASN tab and the ASN list. **Never resubmit blind.**

**G4: the dispatch gate (owned by a named warehouse lead):**
- The ASN ID is recorded.
- The PO was seen open on dispatch day.
- The PO is not in ZEPTO_REVIEW or UNKNOWN. Goods do not leave without an ASN ID.
- A signed POD or hub receiving copy, with the box count, comes back into the pack folder.

**Several ASNs on one PO.** Default to **one ASN per PO** until Zepto confirms that a PO stays open after a partial GRN. Until then, report any balance to the KAM rather than shipping it as a second ASN. If Zepto says yes:
- key packs on (PO, invoice number): P6100948-A1, A2 and so on;
- the ledger blocks cumulative ASN qty above the PO qty.

**MRP cost-sheet fallback** ("Your ASN creation has failed"):
1. The operator stops and records the fallback.
2. **Finance** signs off any cost-sheet value that differs from the PO. Submitting one is, in effect, a price change.
3. Choose one:
   - **Submit:** the ledger state becomes ZEPTO_REVIEW, and dispatch is blocked by G4.
   - **Save as Draft**, then fix the cause.
4. Chase Zepto after 2 working days.
5. More than 2 fallbacks in a week triggers a price review with the KAM.

**Cancellations**
- **Zepto cancels or expires a PO before dispatch.** PO Desk blocks its packs. Finance cancels the IRN within 24 hours, or raises a credit note (CA to confirm).
- **CANCELLED_AFTER_ASN or EXPIRED_WITH_OPEN_ASN:**
  1. Stop dispatch if the goods haven't left.
  2. Cancel the ASN, with remarks.
  3. Cancel the e-way bill within 24 hours.
  4. If the goods are already delivered, ask the KAM in writing to GRN them or arrange a return.
- **7 days before expiry with qty remaining:** ask the KAM for an extension.
- **Ugaoo cancels an ASN.** This is done by hand, with an approver's sign-off and a reason code. A correct invoice can be reused only after an export shows the old ASN as Cancelled. A wrong invoice gets a credit note and a new invoice.
- **Every cancellation gets a reason code:** expiry, stock, price, Zepto-initiated, duplicate, or not acknowledged.

---

## 7. Controls

- **Approvals are bound to values.** Each approval is tied to a SHA-256 hash of the exact values: PO, invoice number, value, date and per-EAN qty. Regenerating a pack with different values voids the approval.
- **Audit log.** An append-only SQLite table, plus a daily JSONL copy. Each entry records:
  - the time, Windows user and Zepto login used;
  - the input-file hashes and masters version;
  - the check results and the approver;
  - the portal outcome.

  Keep it as long as GST records (CA to confirm the period).
- **Dry run by default.** `check` and `pack` reserve nothing unless run with `--commit`.
- **Format guard.** The headers of every export and template are fingerprinted, and any change stops the run.
- **Secrets.**
  - PO Desk holds no Zepto credentials.
  - Mail and Teams secrets live in Windows Credential Manager (`keyring`), under the same Windows user that the scheduled task runs as.
  - BitLocker is on, and the data folder is restricted to the ops team.
- **Logins.** Ask Zepto for a named login for each operator, and an offboarding process **(unconfirmed that multiple users are supported)**.
- **Continuity.** Code in Git, two trained operators, and the manual SOP kept current.

---

## 8. Alerts and GRN follow-up

Task Scheduler runs a digest at 09:30 and 16:00, sent by email or Teams. It lists:
- **Pending acknowledgements** older than 24 hours (amber) or 48 hours (red), or past the SLA once it is known.
- **Expiring POs.** Within 7 days with qty left: ask the KAM for an extension. Within 3 days: escalate.
- **Missing ASNs.** Acknowledged POs with no ASN after N days, and invoices near the 30-day IRP reporting limit.
- **Stuck ASNs.** ASNs in ZEPTO_REVIEW for more than 2 days, any UNKNOWN, ASN qty created outside PO Desk, and ASNs not Closed within the hub's GRN lag after delivery.
- **Data and format problems.** Stale data (no export by 11:00), format-guard stops, and new or unmapped SKUs.

**GRN shortfalls.** Every shortfall where GRN is below ASN:
- is classified as short-shipped, damaged, EAN not scanned, capped at PO qty, or lost;
- has its POD attached;
- gets a finance owner who decides between issuing a credit note and accepting Zepto's debit note, with a monthly cut-off (GST credit notes must be declared by 30 Nov after the financial year ends);
- is disputed within Zepto's dispute window, which still needs asking.

Returns and RTV debit notes join this reconciliation in v2.

**Weekly report:**
- fill rate (ASN/PO and GRN/PO) by vendor code and hub;
- RED reasons, split into data and commercial;
- fallbacks and cancellation reasons;
- minutes per PO.

---

## 9. Roadmap

| Phase | When | Effort | Delivers | Exit criteria |
|---|---|---|---|---|
| **0. Discovery and backlog** | Weeks 1–2 | 2–3 dev-days, 3–4 ops-days | §3 A–G | Listed in §3 |
| **v1. Checklist and CSV** | Weeks 2–5 | 8–10 dev-days, 5–8 ops-days (masters) | Ingest, masters loader, acknowledgement gate and checklist, ASN CSV generator, click sheet, shortfall sheet, first digest | Masters cover 100% of SKUs on the last 60 days of POs. On 20 or more POs run in parallel with the manual process: zero false GREENs and under 10% false exceptions. Then 1 week live |
| **v2. Ledger and ERP bridge** | Weeks 5–8, starting only after the ERP is identified | 12–16 dev-days | Invoice matching, G2–G4, multi-ASN handling (if allowed), fallback and cancellation states, reconcile, Returns | 10 ASNs in a row from packs with no retyping, no validation errors and no fallback caused by our data. Median portal time ≤ 6 minutes per PO |
| **v3. GRN and fill rate** | Weeks 8–10 | 4–6 dev-days | Shortfall queue with POD evidence, weekly metrics, stock and MRP-per-lot snapshot | The shortfall list agrees with one Zepto settlement cycle |
| **4. Sanctioned channel** | When Zepto grants one | 5–15 dev-days | A bulk CSV, partner or EDI channel for each vendor code | **Shadow mode**: the new channel builds payloads but submits nothing, and they are compared with the manual results. Then cut over one vendor code at a time, after which PO Desk refuses manual packs for that code. The first live batch is 1–2 POs. Rollback to manual is documented |
| **X. Portal UI co-pilot** | Deferred, off | Not planned | None | Only if Zepto refuses both bulk upload and EDI, **and** gives written clearance naming the account, actions, pace and hours. Even then: a visible browser with the operator present, no cookie or header access, and a halt on any WAF challenge |

**Total:** about 30–40 dev-days including 25% contingency, over 8–10 weeks. Upkeep is about 2 hours a week.

**The business case is fewer cancelled POs, fallbacks and shortfalls, not fewer clicks.** Re-check it against the Phase 0 baseline before starting v2.

---

## 10. Questions for Zepto (one ticket, KAM copied, chased weekly)

**Urgent**
0. What is the acknowledgement SLA? Are unacknowledged POs auto-cancelled, and after how long?

**Channels**
1. Can you enable bulk ASN creation by CSV, ASN automation and the create-ASN permission for Ugaoo's users? What is the file format, and can one file cover several POs and invoices?
2. Please approve the **Zepto EDI API** for KK-31014, KK-32371, KK-31002, CG-11125, KW-672, KW-674, KW-675 and KW-1439. What do we need to submit, and how long does approval take?
3. Can Ugaoo's own developers connect directly (spec, sandbox, credentials), or only through approved partners? Which partners are approved?
4. Does EDI cover acknowledgement, rejection or short supply, ASN creation and cancellation, and GRN? How are the invoice number, value, PDF, IRN and delivery date sent?
5. Do the KK, CG and KW codes, or the KIRA, CMGS and KWPL entities, each need a separate approval?
6. Can you send us a daily line-level PO file and a GRN file by email or SFTP?

**Rules**

7. Is an ASN valid on a PO that is still Pending Acknowledgement? Does creating an ASN count as acknowledgement?
8. Is Invoice Value with or without GST, and what tolerance applies?
9. Can several POs be acknowledged at once?
10. What triggers the MRP cost-sheet fallback, and how do we avoid it?
11. Does a PO stay open after a partial GRN? Can a second ASN be delivered against it?
12. For a PO with both taxable and non-GST lines, should we create two ASNs (one per document) or one ASN with both PDFs merged?
13. Are zero-quantity lines allowed in the ASN CSV? What are the rules and time limits for cancelling an ASN?
14. What are the fill-rate and short-supply penalties? How do we decline a PO we cannot supply?
15. What is the GRN dispute window, and what evidence do you need?
16. Do dark-store (DED) POs follow the same ASN and GRN rules as mother hubs? What are their receiving windows and labelling rules?

**Housekeeping**

17. Who creates the bulk FRESH (KW) ASNs, for example on 31 Oct at 1:36 pm? Can that process also cover our KK and CG codes?
18. Please correct the vendor name "UGAOO ARITECH" on KK-31002 (after our finance check, §3E).
19. Can each operator have their own named login?
20. Please share the current vendor-portal terms. Is any automated portal access permitted? If not, what is the approved alternative?
21. Is delivery-slot scheduling needed for any hub? It is in the portal but not enabled for us.

---

## 11. Questions for Ugaoo

**`C:\bigbasket_automation`** (not read in this session)
- Language, libraries, layout, config, scheduling and alerting, so PO Desk can match them.
- How it gets BigBasket POs and submits ASNs. If it drives a portal or replays tokens, don't copy that approach to Zepto.
- What can be reused: crosswalk, price master, ERP invoice bridge, ledger, GRN reconciliation, secrets handling, tests.

**`Documents\zepto-sales-tracker`** (not read in this session)
- Where does it get its data? If it calls `fcc.zepto.co.in` with reused tokens, review it against the same ground rules.
- Can its UUID↔EAN maps, hub codes or export parsers seed the masters?

**Systems and people**
- **ERP:** which system raises invoices? Can it export a register with the PO reference and line items? Does it fill `PORefr`? Which IRP/GSP route does it use?
- **Existing tools:** is Openleaf or Unicommerce under contract, and how does each connect to Zepto?
- **Prices:** do they vary by hub or buying entity? What price tolerance and fill-rate threshold apply?
- **Warehouses:** which warehouse serves which vendor code? Can the warehouse-routing GA be limited to warehouses in each vendor code's GSTIN state?
- **For the CA:**
  - live plants (HSN 0602) and plant-plus-planter SKUs: invoice or bill of supply, and mixed or composite supply;
  - whether e-way bills are needed;
  - IRN cancellation versus credit notes;
  - the record-retention period.

---

## 12. Roles to name (with deputies)

| Role | Owns |
|---|---|
| Zepto channel owner | Zepto ticket, KAM relationship, AMBER approvals, commercial REDs |
| Ops executive (×2) | Daily downloads, acknowledgements, ASNs, click sheet |
| Finance | Price master, cost-sheet sign-off, GSTIN and bank verification, credit and debit notes |
| Catalog owner | SKU crosswalk, barcode verification |
| Tax owner and CA | Tax fields, document types, compliance rulings |
| Warehouse lead | Packed qty, G4 dispatch gate, POD capture |
| PO Desk developer | Build, upkeep, format-guard fixes |

---

## 13. Main risks

| Risk | Mitigation |
|---|---|
| Unacknowledged POs keep being cancelled | Phase 0 A: clear the backlog by hand, acknowledge twice a day, learn the SLA |
| Zepto is slow to grant, or refuses, a channel | The manual SOP plus PO Desk can run indefinitely. Chase weekly. A partner (Unicommerce or Openleaf) via EDI is plan B |
| Duplicate ASNs alongside another actor (FRESH, DED) | One ASN owner per vendor code. RED if ASN qty already exists. Check the ASN tab before each create. Daily reconciliation |
| Wrong invoice value, rate or GST | G2 value and rate checks. GSTIN and warehouse-state rules. CA rulings |
| ASN template unreachable before Step 1 | Generate the CSV from a fingerprinted header, and compare it with the portal's template in the same session |
| Masters drift, causing false GREENs or fallbacks | Named owners, effective dates, finance sign-off, weekly GREEN sample |
| Export, template or PDF format changes | Header fingerprints, parser tests for each raising entity, RED on parse failure |
| A vendor automates Zepto by logging in with our credentials | Written confirmation that it uses EDI, before signing a contract |
| Single PC or single person | Git, nightly `.backup`, two trained operators |

---

## Sources

- Unicommerce, "ZEPTO: EDI Integration": https://support.unicommerce.com/?p=15916. Verified 3 Nov 2026. It covers:
  - EDI approval from Zepto support for each account;
  - POs fetched through the API;
  - the ASN triggered on manifest close;
  - one vendor code per channel.

  It does not mention acknowledgement, invoice upload or GRN.
- Unicommerce, March 2026 insights: https://support.unicommerce.com/March-2026-insights.html
- Unicommerce, Swiggy Instamart EDI integration (the same approval pattern): https://support.unicommerce.com/index.php/knowledge-base/instamart-edi-integration/
- Openleaf B2B: https://openleaf.tech/b2b. Verified 3 Nov 2026. It names Ugaoo among its customers, lists Zepto, and claims automatic PO pull "from vendor portals", slot booking, invoice generation and GRN claims. It does not mention ASN creation.
- Zepto Vendor Portal (brands.zepto.co.in): live walkthrough and page-code reading, 3 Nov 2026.
