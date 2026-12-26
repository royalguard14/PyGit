/*
PisoNetTimer 1.5.0 - Online time-log endpoint helper

IMPORTANT:
1. Paste the doGet branch below inside your EXISTING doGet(e), before its other
   action branches (inside the existing try block):

   if (e.parameter.action === "timeLogs") {
     return getClientTimeLogsResponse_(e.parameter.pc);
   }

2. Paste the helper function below alongside your existing Apps Script functions.
3. Save, then Deploy > Manage deployments > Edit > New version > Deploy.
4. Keep your existing doPost(e), recovery, and banSoftware branches.

The client expects:
{
  "status": "OK",
  "pc": "PC1",
  "timezone": "Asia/Manila",
  "server_now_ms": 1790000000000,
  "logs": [
    {"timestamp_ms": 1790000000000, "minutes": 10, "source": "client"}
  ]
}

Sheet1 columns used:
A = timestamp, B = PC, E = minutes, F = source.
Rows begin at row 3, matching the existing client-time formula.
*/

function getClientTimeLogsResponse_(pc) {
  var TIME_ZONE = "Asia/Manila";
  var normalizedPc = String(pc || "").trim().toUpperCase();

  if (!/^PC([1-9]|10)$/.test(normalizedPc)) {
    return ContentService
      .createTextOutput(JSON.stringify({
        status: "ERROR",
        message: "Invalid PC parameter"
      }))
      .setMimeType(ContentService.MimeType.JSON);
  }

  try {
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    if (!ss) throw new Error("Bound spreadsheet is unavailable");

    var sheet = ss.getSheetByName("Sheet1");
    if (!sheet) throw new Error("Sheet1 tab not found");

    var now = new Date();
    var today = Utilities.formatDate(now, TIME_ZONE, "yyyy-MM-dd");
    var lastRow = sheet.getLastRow();
    var logs = [];

    if (lastRow >= 3) {
      // Read A:F once. No formula recalculation or sheet writes are performed.
      var rows = sheet.getRange(3, 1, lastRow - 2, 6).getValues();

      for (var i = 0; i < rows.length; i++) {
        var row = rows[i];
        var timestamp = row[0];
        var rowPc = String(row[1] || "").trim().toUpperCase();
        var minutes = Number(row[4]);
        var source = String(row[5] || "").trim().toLowerCase();

        if (rowPc !== normalizedPc || source !== "client") continue;
        if (!(timestamp instanceof Date) || isNaN(timestamp.getTime())) continue;
        if (!isFinite(minutes)) continue;

        var logDay = Utilities.formatDate(timestamp, TIME_ZONE, "yyyy-MM-dd");
        if (logDay !== today) continue;

        logs.push({
          timestamp_ms: timestamp.getTime(),
          minutes: minutes,
          source: "client"
        });
      }
    }

    logs.sort(function(a, b) {
      return a.timestamp_ms - b.timestamp_ms;
    });

    // Date.now() and Date.getTime() are UTC epoch milliseconds; Manila is used
    // explicitly above only to decide which calendar day's rows are included.
    var payload = {
      status: "OK",
      pc: normalizedPc,
      timezone: TIME_ZONE,
      server_now_ms: Date.now(),
      logs: logs
    };

    return ContentService
      .createTextOutput(JSON.stringify(payload))
      .setMimeType(ContentService.MimeType.JSON);

  } catch (err) {
    return ContentService
      .createTextOutput(JSON.stringify({
        status: "ERROR",
        pc: normalizedPc,
        message: String(err)
      }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}
