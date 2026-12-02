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
| Master data | The v6 `Rebate_Master` table with status and rates worked out for any date. Filter, search, download to Excel. **Add lines** opens a row to fill in; **+ Add row** adds another, or paste rows from Excel (Fund to Note) and rows are added to fit. Row IDs are given in order on save. |
| Rates | Rate changes (rate card and ad hoc), then the **Rate card**: the rule for every line's rate, one rate per rebate group × fund (bps), with platform exceptions. Click a rate for its history, to change it (opens + Rate card change filled in), or to remove an entry made by mistake. |
| Data checks | The v6 Data Check rules plus duplicate rates, lines with no start date, portfolio codes missing from the Hub24/Netwealth code tables, and rates with no lines. |
| Tracker | The quarter's work list (was "Quarter set-up"): one row per platform × fund × rebate group live in the quarter, with the quarter-end rate. Set each row's **status** (Not yet start → In progress → Pending eye check → Complete) and type its rebate **amount** straight into the Amount column (Enter saves and moves down). The last column, **Notes**, shows ⚑ for a row worth checking and ✎ for one with progress or a note (hover the heading for what they mean). Click a row for its master lines (and how many), the rate in the quarter, anything worth checking, a dated **progress** log and a **note**. Click a platform to open its Master data. Filter by platform, fund, group, status or search, as on Master data; the status boxes count the rows and filter by status, and **Total amount** adds up the Amount column for the rows shown. **Download Excel** gives the tracker's Dashboard columns with status, amount and notes. Status, amount and notes are kept per quarter, with history. |
| Reference data | (was "Edit data") Rebate groups, platforms, funds, code mappings and direct clients, each on its own card with a count, **Open** and **Add**, plus your recent actions. Lines are added from Master data; rates are managed on the Rates tab. Every change is recorded (History button on each record). |

## Rules (same as v6)

* **Change a rate:** Rates → **+ Rate card change** (or click the rate on the Rate card → Change this rate). When it's Closed and loaded it is added to the rate card from its effective date; the old rate stays as history. For one quarter only, use **+ Ad hoc change**.
  Leave Platform blank for all platforms. A platform-specific entry beats an all-platforms entry.
* **One-off rate for a single line:** add an override on the line. To end it, add another override with the rate left blank.
* **Remove a line:** set its End Date. Don't delete it.
* **New line:** Master data → **Add lines**. The Row ID is given by the system when it's saved.
* **Rate change register:** log each agreed change and add a row per platform (notified → confirmed → seen in data),
  so you can see which platforms still need chasing.

## Reading the data from Excel / Power BI

The rate is not a column on the master lines: it is worked out from the rate card and overrides. For tools that
connect straight to the database there is a read-only function and view:

| Name | What it gives |
|---|---|
| `dbo.line_rates('2026-10-01')` | Every master line with its status, card rate, override, applied rate and bps on the date given, worked out live with the same rules as the app. |
| `vw_line_rates_today` | `dbo.line_rates` for today. |

These are created on SQL Server only (SQLite has no table functions). For a past quarter, pass its first or last
day. Back-dated changes are visible in each record's History in the app.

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

Load a tracker workbook's **Dashboard** sheet into the Tracker (status, rebate amount and note per row; the quarter comes from
the Quarter end column). Add `--dry-run` first to see what matches without saving:

```powershell
.\.venv\Scripts\python manage.py import_tracker_dashboard "data\source\Rebate Tracker Template Q3 2026.xlsx"
```

Completed and N/A become Complete. The rebate amount goes into the Amount column; the Dashboard note goes into the
row's note, followed by the rate-mismatch count. Dashboard rows with no matching Tracker row (same platform, APIR code and rebate group live in
the quarter) are listed and skipped.

## Tests

```powershell
.\.venv\Scripts\python manage.py test master
```
