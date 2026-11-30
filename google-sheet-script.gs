// Paste into your Google Sheet: Extensions > Apps Script. Put your own secret in the next line, only there.
const SECRET = 'PUT-YOUR-SHEET_SECRET-HERE';
const LAYOUT = '2'; // a tab with an older layout is cleared once

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(20000);
    const data = JSON.parse(e.postData.contents);
    if (SECRET.indexOf('PUT-YOUR') === 0 || data.secret !== SECRET) return answer({ ok: false, why: 'secret' });
    const book = SpreadsheetApp.getActive();
    const store = PropertiesService.getScriptProperties();
    ['PVR-INOX', 'Non-PVR'].forEach(function (name) { prepare(book, store, name, data.header); });
    // Every row has a rising number, so a repeated delivery is never written twice.
    const last = Number(store.getProperty('lastEvent') || 0);
    const fresh = data.rows.filter(function (r) { return r.n > last; });
    if (fresh.length) {
      ['PVR-INOX', 'Non-PVR'].forEach(function (name) {
        addOnTop(book.getSheetByName(name), fresh.filter(function (r) { return r.tab === name; }));
      });
      store.setProperty('lastEvent', String(fresh[fresh.length - 1].n));
    }
    return answer({ ok: true });
  } catch (err) {
    return answer({ ok: false, why: 'error' });
  } finally {
    lock.releaseLock();
  }
}

function answer(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}

function prepare(book, store, name, header) {
  const key = 'layout ' + name;
  let sheet = book.getSheetByName(name);
  if (sheet && store.getProperty(key) === LAYOUT) return;
  if (!sheet) sheet = book.insertSheet(name);
  sheet.clear();
  sheet.getRange(1, 1, 1, header.length).setValues([header]).setFontWeight('bold').setBackground('#434343').setFontColor('#ffffff');
  sheet.setFrozenRows(1);
  store.setProperty(key, LAYOUT);
}

// Newest first: the new rows go right under the heading and push the older ones down.
function addOnTop(sheet, rows) {
  if (!rows.length) return;
  const newest = rows.slice().reverse();
  const width = newest[0].cells.length;
  const colours = { 1: '#ffe599', 2: '#b6d7a8', 3: '#ffffff' }; // gold = top cinema, green = good
  sheet.insertRowsAfter(1, newest.length);
  sheet.getRange(2, 1, newest.length, width).setNumberFormat('@')
    .setValues(newest.map(function (r) { return r.cells; }))
    .setBackgrounds(newest.map(function (r) { return r.cells.map(function () { return colours[r.tier]; }); }))
    .setFontWeight('normal').setFontColor('#000000');
}
