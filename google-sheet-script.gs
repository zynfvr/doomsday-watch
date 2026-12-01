// Paste into your Google Sheet: Extensions > Apps Script. Put your own secret in the next line, only there.
const SECRET = 'PUT-YOUR-SHEET_SECRET-HERE';
const TAG = ''; // the Google account to tag, only filled in inside Google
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
      try { notify(fresh); } catch (err) { console.log('tag failed: ' + err.message); } // never blocks the sheet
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

// Comments on the sheet and tags my other account. Needs Services > Drive API. Skips shows with under 10 seats or not bookable yet.
function notify(rows) {
  const open = rows.filter(function (r) {
    const seats = String(r.cells[8]).match(/^[0-9]+/);
    return r.cells[1].indexOf('not bookable') < 0 && (!seats || Number(seats[0]) >= 10);
  }).sort(function (a, b) { return a.tier - b.tier; });
  if (!open.length) return;
  const counts = {};
  open.forEach(function (r) { counts[r.cells[4]] = (counts[r.cells[4]] || 0) + 1; });
  const names = Object.keys(counts).map(function (n) { return n + ' (' + counts[n] + ')'; });
  const text = ('+' + TAG + ' DOOMSDAY OPEN: ' + names.join(', ') + ' | ' + open.slice(0, 6).map(function (r) {
    return r.cells[4] + ' ' + r.cells[2] + ' ' + r.cells[3];
  }).join(' | ')).slice(0, 1500);
  const people = TAG.split(' ').map(function (x) { return x.replace('+', ''); }).filter(function (x) { return x.indexOf('@') > 0; });
  try { // email first: it usually reaches the phone before a Drive comment does
    MailApp.sendEmail(people.join(','), ('DOOMSDAY OPEN: ' + names.join(', ')).slice(0, 200), open.map(function (r) {
      return r.cells[4] + ' | ' + r.cells[2] + ' ' + r.cells[3] + ' | ' + r.cells[8] + ' | ' + r.cells[9];
    }).join(String.fromCharCode(10)));
  } catch (err) { console.log('email failed: ' + err.message); }
  Drive.Comments.create({ content: text }, SpreadsheetApp.getActive().getId(), { fields: 'id' });
}

// Run this once by hand: it asks for permission and leaves a test comment.
function testTag() {
  notify([{ tier: 1, cells: ['', 'TEST', 'Thu 17 Dec', '04:50 PM', 'TEST ONLY Cinema', 'Top', 'English', '', '99 of 100 seats', ''] }]);
}
