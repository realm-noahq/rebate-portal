# Rebate Hub

The rebate master list as a small web app (Django + SQLite). It replaces
`Rebate Master List Consolidated v6.xlsx` as the place where rebate lines, rates,
overrides and platform code mappings are kept, with a full change history.

## Start it

```powershell
.\start.ps1
```

This opens http://127.0.0.1:8000/. Your login is in `data\LOCAL_LOGIN.txt`. Change the password after
your first login.

## What's where

| Page | What it does |
|---|---|
| Overview | Lines by platform (active, removed, not started, overrides, needing attention), upcoming rate card changes, open rate changes. Pick any "as at" date. |
| Master lines | The v6 `Rebate_Master` table with status and rates worked out for any date. Filter, search, download to Excel. |
| Rates | Rate card as a grid of group × fund (bps), with platform exceptions, recent changes and overrides. |
| Data checks | The v6 Data Check rules plus duplicate rates, lines with no start date, portfolio codes missing from the Hub24/Netwealth code tables, and rates with no lines. |
| Quarter set-up | One row per platform × fund × group live in the quarter, with the quarter-end rate and a note when the rate changes mid-quarter. **Download Excel** gives the tracker's Dashboard columns. |
| Edit data | Add or edit lines, rate card entries, overrides, groups, platforms, code mappings and the rate change register. Every change is recorded (History button on each record). |

## Rules (same as v6)

* **Change a rate:** add a new rate card entry with the new effective date. Don't edit the old one, because it's the history.
  Leave Platform blank for all platforms. A platform-specific entry beats an all-platforms entry.
* **One-off rate for a single line:** add an override on the line. To end it, add another override with the rate left blank.
* **Remove a line:** set its End Date. Don't delete it.
* **New line:** the Row ID is pre-filled with the next free number.
* **Rate change register:** log each agreed change and add a row per platform (notified → confirmed → seen in data),
  so you can see which platforms still need chasing.

## Data

* Database: `data\rebatehub.sqlite3`. Back it up by copying the file while the app is stopped.
  Don't put it in a OneDrive/SharePoint-synced folder.
* `data\source\` holds the read-only **copies** of the workbooks used for the first import. The live files
  on SharePoint were never modified.

Re-import from scratch (this wipes the app's data):

```powershell
.\.venv\Scripts\python manage.py import_v6 "data\source\Rebate Master List Consolidated v6.xlsx" --tracker "data\source\Rebate Tracker Template Q3 2026.xlsx" --replace
```

The import re-prices every line and compares it with Excel's own values, then lists anything that differs.

## Tests

```powershell
.\.venv\Scripts\python manage.py test master
```
