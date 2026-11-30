# Rebate Portal

The rebate master list as a small web app (Django + SQLite). It replaces
`Rebate Master List Consolidated v6.xlsx` as the place where rebate lines, rates,
overrides and platform code mappings are kept, with a full change history.

## Start it

```powershell
.\start.ps1
```

This opens http://127.0.0.1:8000/. There is no login screen: the app is in **demo mode**, where every
request runs as a built-in `demo` user (change history records "demo").

### When it moves to the company web platform

Turn demo mode off by setting the environment variable `REBATEHUB_DEMO_MODE=0`, then plug in the platform's
sign-in. For example, if the platform passes the signed-in user in a header, add Django's
`RemoteUserMiddleware`. Pages then require a signed-in user, and history records real names.
Also set `REBATEHUB_SECRET_KEY` to a real secret key.

## Edit screens

* Lists have an **Add** button. Click a row's name to open it, or right-click a row for **Edit**, **View history**
  and **Delete** (you'll be asked to confirm). Tick several rows and right-click one of them to delete them together.
* Every edit screen has a **← Back** button. If you opened it from Master data, Rates or Overview, Back and
  Save take you back to that page. Otherwise they take you to the list.
* For rebate lines, prefer setting an **End Date** over deleting, so the history and overrides are kept.

## What's where

| Page | What it does |
|---|---|
| Overview | Lines by platform (active, removed, not started, overrides, needing attention), upcoming rate card changes, open rate changes. Pick any "as at" date. |
| Master data | The v6 `Rebate_Master` table with status and rates worked out for any date. Filter, search, download to Excel. |
| Rates | Rate card as a grid of group × fund (bps), with platform exceptions, recent changes and overrides. |
| Data checks | The v6 Data Check rules plus duplicate rates, lines with no start date, portfolio codes missing from the Hub24/Netwealth code tables, and rates with no lines. |
| Quarter set-up | One row per platform × fund × group live in the quarter, with the quarter-end rate and a note when the rate changes mid-quarter. **Download Excel** gives the tracker's Dashboard columns. **Rate records** at the bottom: see below. |
| Edit data | Add or edit lines, rate card entries, overrides, groups, platforms, code mappings and the rate change register. Every change is recorded (History button on each record). |

## Rules (same as v6)

* **Change a rate:** add a new rate card entry with the new effective date. Don't edit the old one, because it's the history.
  Leave Platform blank for all platforms. A platform-specific entry beats an all-platforms entry.
* **One-off rate for a single line:** add an override on the line. To end it, add another override with the rate left blank.
* **Remove a line:** set its End Date. Don't delete it.
* **New line:** the Row ID is pre-filled with the next free number.
* **Rate change register:** log each agreed change and add a row per platform (notified → confirmed → seen in data),
  so you can see which platforms still need chasing.

## Quarter rate records (track record)

On **Quarter set-up**, **Save rate record** keeps every line's rate for the quarter, split where a rate changed
mid-quarter, exactly as the app works it out at that moment. Save one when the quarter closes.

* A record never changes. If a rate is back-dated later, the record still shows what was used, and the page warns
  which lines no longer match it.
* Saving again adds a new record and keeps the earlier ones. Each record can be downloaded to Excel.
* Names (fund, platform, group) are copied into the record, so renaming one later doesn't change old records.

## Reading the data from Excel / Power BI

The rate is not a column on the master lines: it is worked out from the rate card and overrides. For tools that
connect straight to the database there are read-only views:

| Name | Database | What it gives |
|---|---|---|
| `vw_quarter_rates` | any | The latest saved rate record for each quarter: one row per line (and per rate, if it changed mid-quarter). `saved_at_utc` is in UTC. |
| `dbo.line_rates('2026-10-01')` | SQL Server | Every master line with its status, card rate, override, applied rate and bps on the date given, worked out live with the same rules as the app. |
| `vw_line_rates_today` | SQL Server | `dbo.line_rates` for today. |

Rates are decimals (0.0004 = 4 bps); the `bps` columns are already × 10,000. The function copies the app's rules in
`master/rates.py`. If either one changes, run `manage.py check_rate_function` against SQL Server: it compares the
two for every line on every quarter start and lists any difference.

## Moving to SQL Server

Tested on SQL Server 2019 (LocalDB): every migration, the full test suite and a copy of the live data.

1. Install Microsoft **ODBC Driver 17 or 18 for SQL Server** on the web server, and the extra packages:
   `.\.venv\Scripts\pip install -r requirements-sqlserver.txt`
2. Create an empty database, and a login the app can use (it needs to create tables, views and a function on the
   first run; after that, read/write is enough).
3. Set these environment variables for the app:

   | Variable | Example |
   |---|---|
   | `REBATEHUB_DB_ENGINE` | `mssql` |
   | `REBATEHUB_DB_HOST` | `sqlserver01` or `sqlserver01\INSTANCE` |
   | `REBATEHUB_DB_NAME` | `RebatePortal` |
   | `REBATEHUB_DB_USER` / `REBATEHUB_DB_PASSWORD` | leave blank to use the Windows account the app runs as |
   | `REBATEHUB_DB_DRIVER` | `ODBC Driver 18 for SQL Server` (default: 17) |
   | `REBATEHUB_DB_EXTRA` | optional, e.g. `Encrypt=yes;TrustServerCertificate=no` |

4. Create the tables, then copy the data across from SQLite:

   ```powershell
   # with the variables above NOT set (reads SQLite)
   .\.venv\Scripts\python -X utf8 manage.py dumpdata --natural-foreign --natural-primary -e contenttypes -e auth.Permission -e sessions -e admin.logentry -o rebate-data.json
   # with the variables set (writes SQL Server)
   .\.venv\Scripts\python manage.py migrate
   .\.venv\Scripts\python -X utf8 manage.py loaddata rebate-data.json
   .\.venv\Scripts\python manage.py check_rate_function
   ```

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
