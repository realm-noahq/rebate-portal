# Rebate Portal

Rebate Portal is where rebate lines, rates, overrides, platform code mappings and the quarterly tracker are kept,
with a full change history (Django + SQLite). It started from the rebate Excel workbooks in Nov 2026 and is now
the system of record.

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
* Every edit screen has a **← Back** button. If you opened it from Portfolio coverage, Rates or Home, Back and
  Save take you back to that page. Otherwise they take you to the list.
* For rebate lines, prefer setting an **End Date** over deleting, so the history and overrides are kept.

## What's where

The **Quarter** picker at the top right sets the quarter for every page. It stays picked as you move between
pages (an orange outline means it isn't this quarter; **Back to Q…** returns to the current quarter). A link that names a quarter,
like `?year=2026&q=3`, switches to it.

| Page | What it does |
|---|---|
| Home | The quarter's work list, for the year and quarter picked: how much of the Tracker is done and the rows pending eye check, rate changes still to act on and those taking effect in the quarter, agreements to watch (rate cards with no lines yet, planned lines, lines starting or ending), and Data health – the master data checks, shown as "All clear" until one finds rows. |
| Data health (on Home) | Live lines with something missing, duplicate rates, code mappings that disagree with the master or are missing from the Hub24/Netwealth code tables, and lines with no start date. Rate cards with no lines are under Home's Agreements to watch. |
| Tracker | The quarter's work list (was "Quarter set-up"): one row per platform × fund × rebate group live in the quarter, with the quarter-end rate. Set each row's **status** (Not yet start → In progress → Pending eye check → Completed, or **N/A** when there's nothing to pay this quarter – N/A rows aren't counted in Home's rows to complete) and type its rebate **amount** straight into the Amount column (Enter saves and moves down). The last column, **Notes**, shows ⚑ for a row worth checking and ✎ for one with progress or a note (hover the heading for what they mean). Click a row for its master lines (and how many), the rate in the quarter, anything worth checking, a dated **progress** log and a **note**. Click a platform to open its Portfolio coverage. Filter by platform, fund, group, status or search, as on Portfolio coverage; the status boxes count the rows and filter by status, and **Total amount** adds up the Amount column for the rows shown. **Download template** gives the quarter workbook to work in: a copy of the **Workings template** imported on Reference data with its Dashboard table holding exactly this quarter's Tracker rows (Fund, Quarter end, Platform, Group and Status filled in, Note blank, the formula columns written for every row) and its Rate_Card table holding the portal's rate card – no longer refreshed by Power Query from the old master list. Everything else (platform tabs, Helper, formats, the Status drop-down, colour rules) is copied as it was; Excel works the formulas out when it's opened. Platforms with no table of their own (AMM, Mason_Stevens) get their amount typed into the Dashboard. The button is greyed out until a template has been imported. **Import** only reads the workbook (nothing is kept) and takes the quarter's workbook (saved in Excel) and reads its Dashboard sheet: each row is matched to the Tracker row with the same platform, fund and group, and checked (right quarter, known platform/fund/group/status, amount is a number, no duplicates; rate differences and the workbook's rate mismatches are flagged). A Dashboard row with no Tracker row says why – no master line at all (with **Add the line**) or which line ended or hasn't started (with **Open its lines**). Nothing is saved until you've seen the changes. The whole Dashboard is imported every time: rows that can't be imported fold away under **Not imported** at the top and stay out of the changes (the next import picks them up once fixed). A Tracker row the Dashboard leaves out has nothing to pay, so it's listed as a change to **N/A** (marked "Not on the Dashboard"; a row already N/A is left alone). Every change listed is imported, and each needs a Progress note (it starts as the Dashboard's Note) before **Import** goes ahead. Each row imported gets its status and amount and a Progress entry such as "Imported data - In progress -> Completed, $0.00 -> $1,234.56" with "Note: …" below it. Workbook statuses map as WIP → In progress, Eye check completed → Completed; a blank status or amount leaves the Tracker's as it is, and an amount of 0 counts as blank (the Dashboard's formula shows 0 when a platform tab is empty), so it's never saved as $0.00. Status, amount and notes are kept per quarter, with history. |
| Rates | Rate changes (rate card and ad hoc), then the **Rate card**: the rule for every line's rate, one rate per rebate group × fund (bps), with platform exceptions. Click a rate for its history, to change it (opens + Rate card change filled in), to remove an entry made by mistake, or **Open rate card**. |
| Rate card page | One per rebate group × fund – the agreement. Its rates (with platform exceptions and agreement documents), changes in progress, every line it covers by platform, what the Tracker has for it each quarter, and a note. **+ Add lines** and **Change this rate** start from here; **End all lines** gives every open line the same end date when an agreement ends. Open it from the rate pop-up on the Rates tab, or a line's group on Portfolio coverage. |
| Portfolio coverage | (was "Master data") Every rebate line, with status and rates worked out for any date, in one foldable section per platform (its lines by fund, then group, with counts of lines, funds and groups). Sections stay open or closed as you left them; a filter or search opens every section it matches; **Expand all** / **Collapse all** at the top. Filter, search, download to Excel. **Add lines** opens a row to fill in; **+ Add row** adds another, or paste rows from Excel (Fund to Note) and rows are added to fit. Row IDs are given in order on save. |
| Reports | A read-only summary for the sales team for the quarter picked, from the Tracker's amounts and the rate card. It shows the **total rebate**, the change on the quarter before, how many rows aren't Completed yet (their amounts are counted but marked provisional), and the rate changes due. **Amount by rebate group** opens with a pie of each group's share of the quarter (shares only; the amounts are in the rows below): the 5 largest groups and Other, and those 5 groups wear their slice's colour in the table. Beside the pie, **Total rebate by quarter** is a line of the total for each of the last 8 quarters that have amounts, each point labelled with its amount. The table lists the top 10 groups (**Show all** for the rest) with each group's amount and share, last quarter's amount, and the change (▲/▼ with a bar either side of zero). Click a group for the platforms and funds behind it. **Group by quarter** and **Rate changes** sit side by side. Group by quarter gives the total and its change, then a line per top group across the last 8 quarters that have amounts, in the pie's colours. Other isn't drawn, since it adds up many groups and would flatten the lines. **Compare the quarters in a table** has every figure, Other and the total included. **Rate changes** lists what takes effect this quarter and next, old → new bps, including changes still Proposed; click one to open its rate card (Back returns here). **Download (Excel)** gives the same figures in four sheets: By group, Detail, Trend and Rate changes. 2026 Q2 amounts were loaded from the Q2 quarter workbook's Dashboard. That Dashboard used sub-group names, such as "Quilla - EMFS" or "Private Bank", which were added to the parent rebate group; each row's Progress note names the Dashboard rows. |
| Reference data | (was "Edit data") Cards in three sections: **Base data** (rebate groups, platforms, funds, direct clients), **Work data** (code mappings) and **File** (the Workings template), plus your recent actions. Click a list's card to open it (Add is there). Base data lists have no tick boxes: right-click a row to delete it, one at a time. The **Workings template** card shows the workbook that the Tracker's Download template starts from; **Import template** replaces it (kept in `data/workings`, never in git). The workbook is checked first: it needs a Dashboard table, and a file is written from it for the quarter picked. Lines are added from Portfolio coverage; rates are managed on the Rates tab. Every change is recorded (History button on each record). |

## Rules

* **Change a rate:** Rates → **+ Rate card change** (or click the rate on the Rate card → Change this rate). When it's Completed it is added to the rate card from its effective date; the old rate stays as history. For one quarter only, use **+ Ad hoc change**.
  Leave Platform blank for all platforms. A platform-specific entry beats an all-platforms entry.
* **One-off rate for a single line:** add an override on the line. To end it, add another override with the rate left blank.
* **Remove a line:** set its End Date. Don't delete it.
* **New line:** Portfolio coverage → **Add lines**. The Row ID is given by the system when it's saved. Every line belongs to
  a rate card (its rebate group × fund), so the group and fund need a rate first – add it with + Rate card change →
  New rebate. A line with no agreement yet (e.g. a launch being set up) is ticked **Planned**: it has the status
  Planned and is left out of rates, checks and the Tracker until it's unticked; when the group × fund gets its first
  rate, the line is linked to it.
* **Rate card = agreement:** one rate card per rebate group × fund. The line's fund and group always match its rate
  card. The last rate of a rate card can't be removed while lines use it.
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
* The newest database backups (taken before each data change) are in `data\`. Older ones, the copies of the
  original workbooks and the one-off Excel import tools are in `archive\` (see `archive\README.txt`). Neither
  folder goes into git.

## Tests

```powershell
.\.venv\Scripts\python manage.py test master
```
