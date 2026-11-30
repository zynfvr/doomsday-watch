// Paste into your Google Sheet: Extensions > Apps Script. Put your own secret in the next line, only there.
const SECRET = 'PUT-YOUR-SHEET_SECRET-HERE';

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(20000);
    const data = JSON.parse(e.postData.contents);
    if (SECRET.indexOf('PUT-YOUR') === 0 || data.secret !== SECRET) return answer({ ok: false, why: 'secret' });
    const book = SpreadsheetApp.getActive();
    Object.keys(data.tabs).forEach(function (name) { writeTab(book, name, data.updated, data.header, data.tabs[name]); });
    appendLog(book, data.log);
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

function writeTab(book, name, updated, header, rows) {
  const sheet = book.getSheetByName(name) || book.insertSheet(name);
  const width = header.length;
  const blank = new Array(width).fill('');
  const top = blank.slice();
  top[0] = updated;
  const values = [top, header].concat(rows.map(function (r) { return r.cells; }));
  const colours = { day: '#cfe2f3', open1: '#ffe599', open: '#b6d7a8', closed: '#ffffff' }; // gold = top cinema, open
  const fills = [blank.map(function () { return '#eeeeee'; }), blank.map(function () { return '#434343'; })]
    .concat(rows.map(function (r) { return blank.map(function () { return colours[r.kind]; }); }));
  const weights = [blank.map(function () { return 'bold'; }), blank.map(function () { return 'bold'; })]
    .concat(rows.map(function (r) { return blank.map(function () { return r.kind === 'closed' ? 'normal' : 'bold'; }); }));
  const inks = values.map(function (v, i) {
    return blank.map(function () { return i === 1 ? '#ffffff' : i > 1 && rows[i - 2].kind === 'closed' ? '#888888' : '#000000'; });
  });
  sheet.clear();
  sheet.getRange(1, 1, values.length, width).setNumberFormat('@').setValues(values)
    .setBackgrounds(fills).setFontWeights(weights).setFontColors(inks);
  sheet.setFrozenRows(2);
}

// Every event has a rising number, so a repeated delivery is never written twice.
function appendLog(book, events) {
  const store = PropertiesService.getScriptProperties();
  const last = Number(store.getProperty('lastEvent') || 0);
  const fresh = events.filter(function (e) { return Number(e[0]) > last; });
  let sheet = book.getSheetByName('Log');
  if (!sheet) {
    sheet = book.insertSheet('Log');
    sheet.appendRow(['When', 'What', 'Tier', 'Cinema', 'Show', 'Seats']);
    sheet.getRange(1, 1, 1, 6).setFontWeight('bold');
    sheet.setFrozenRows(1);
  }
  if (!fresh.length) return;
  const rows = fresh.map(function (e) { return e.slice(1); });
  sheet.getRange(sheet.getLastRow() + 1, 1, rows.length, 6).setNumberFormat('@').setValues(rows);
  store.setProperty('lastEvent', String(fresh[fresh.length - 1][0]));
}
