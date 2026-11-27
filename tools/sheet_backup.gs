/**
 * Zepto Sale Tracker -> Google Sheet backup.
 *
 * This script lives inside the backup Google Sheet (Extensions > Apps Script) and is deployed as a web app. The
 * dashboard sends it its data and it writes each table into its own tab: Sales (kept by day, the same rule the
 * dashboard uses, so a newer export of a day never leaves two copies), and the whole of Master (SKU list), PO, GRN,
 * Ads, Inventory, Performance, Con-Dis and Actions, each replaced in full when it changes.
 *
 * Do not paste this file as it is: run `tools/sheet_backup.py prepare`, which writes a copy with your own token
 * filled in (data/sheet_backup_script.gs) and puts it on the clipboard. See DEPLOY.md, "Google Sheet backup".
 */
const TOKEN = "__TOKEN__";          // only requests carrying this token are accepted
const TEST_TAB = "zz backup test";  // the only tab the "drop_test" action may delete

function doGet() {
  return reply({ok: true, about: "Zepto Sale Tracker backup. This address only accepts the dashboard's POST requests."});
}

function doPost(e) {
  let b;
  try {
    b = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply({ok: false, error: "The request was not JSON."});
  }
  if (TOKEN.indexOf("__") === 0 || b.token !== TOKEN) return reply({ok: false, error: "Wrong token."});
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(90000)) return reply({ok: false, error: "The sheet is busy with another backup. Upload the file again in a minute."});
  try {
    const ss = SpreadsheetApp.getActive();
    if (b.action === "ping") return reply({ok: true, sheet: ss.getName(), tabs: ss.getSheets().map(s => s.getName())});
    if (b.action === "write") {
      const results = [];
      for (const w of b.writes) {
        try {
          results.push(write(ss, w));
        } catch (err) {       // earlier writes in this request stay; say which tab stopped it
          return reply({ok: false, error: 'Tab "' + w.tab + '": ' + (err && err.message || err), results: results});
        }
      }
      return reply({ok: true, results: results});
    }
    if (b.action === "drop_test") {
      const sh = ss.getSheetByName(TEST_TAB);
      if (sh) ss.deleteSheet(sh);
      return reply({ok: true, dropped: !!sh});
    }
    return reply({ok: false, error: "Unknown action."});
  } catch (err) {
    return reply({ok: false, error: String(err && err.message || err)});
  } finally {
    lock.releaseLock();
  }
}

/**
 * One write: {tab, header, text_cols, key_col, keys, clear, rows, at, index}.
 *   clear  replace the whole tab: every row under the heading is removed first (set on the first part only)
 *   keys   values of the key column (Sales Date) whose existing rows are removed first; none on a continuation
 *   rows   the rows to add. They take the place of the removed rows when those were one block (so the tab stays in
 *          date order), else they go at the end.
 *   at     on a continuation of a large write: the row to carry on from (the previous answer's "next")
 */
function write(ss, w) {
  const width = w.header.length;
  let sh = ss.getSheetByName(w.tab);
  if (!sh) sh = ss.insertSheet(w.tab, w.index === 0 ? 0 : ss.getNumSheets());
  if (sh.getMaxColumns() < width) sh.insertColumnsAfter(sh.getMaxColumns(), width - sh.getMaxColumns());
  if (w.clear || sh.getLastRow() === 0) {          // a whole-tab write owns its heading row
    sh.getRange(1, 1, 1, width).setNumberFormat("@").setValues([w.header]).setFontWeight("bold");
    sh.setFrozenRows(1);
  } else {
    const have = sh.getRange(1, 1, 1, width).getDisplayValues()[0];
    if (have.join("\u0001") !== w.header.join("\u0001")) {
      throw new Error("its first row is not the column headings the backup writes (" + w.header.join(", ") + "). Rename or delete the tab and upload again.");
    }
  }

  let deleted = 0, at = w.at || 0;
  const last = sh.getLastRow();
  if (w.clear && last > 1) {
    if (sh.getMaxRows() === last) sh.insertRowsAfter(last, 1);           // Sheets refuses to delete every unfrozen row
    sh.deleteRows(2, last - 1);
    deleted = last - 1;
    at = 0;
  } else if (w.keys && w.keys.length && last > 1) {
    const want = new Set(w.keys.map(String));
    const col = sh.getRange(2, w.key_col + 1, last - 1, 1).getDisplayValues();
    const runs = [];                       // [first sheet row, row count] of each block to remove, bottom block first
    let end = -1;
    for (let i = col.length - 1; i >= -1; i--) {
      const hit = i >= 0 && want.has(col[i][0]);
      if (hit && end < 0) end = i;
      if (!hit && end >= 0) { runs.push([i + 3, end - i]); end = -1; }   // col[i + 1 .. end] are sheet rows i + 3 .. end + 2
    }
    if (runs.length) {
      if (sh.getMaxRows() === last) sh.insertRowsAfter(last, 1);         // Sheets refuses to delete every unfrozen row
      runs.forEach(r => { sh.deleteRows(r[0], r[1]); deleted += r[1]; });
      if (runs.length === 1) at = runs[0][0];
    }
  }

  const n = w.rows ? w.rows.length : 0;
  let start = sh.getLastRow() + 1;
  if (n) {
    if (at > 1 && at <= sh.getLastRow()) {
      sh.insertRowsBefore(at, n);
      start = at;
    } else {
      const short = start + n - 1 - sh.getMaxRows();
      if (short > 0) sh.insertRowsAfter(sh.getMaxRows(), short);
    }
    const block = sh.getRange(start, 1, n, width);
    block.setFontWeight("normal");
    (w.text_cols || []).forEach(c => sh.getRange(start, c + 1, n, 1).setNumberFormat("@"));   // dates and IDs stay exactly as sent
    block.setValues(w.rows);
  }
  return {tab: w.tab, deleted: deleted, written: n, next: start + n, rows: sh.getLastRow() - 1};
}

function reply(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
