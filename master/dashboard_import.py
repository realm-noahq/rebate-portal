"""Read a quarter workbook's Dashboard sheet and work out what it would change on the Tracker.

The work is still done in the workbook; the Dashboard is the summary the portal records. Each Dashboard row
(Fund, APIR code, Quarter end, Platform, Group, Rebate rate (%), Rate mismatches, Status, Rebate Amount, Note) is
matched to the Tracker row with the same platform, fund and rebate group in the quarter picked. Nothing is saved
here: `read_dashboard` gives the plan and every problem found, and the view saves only what the user confirms.

The amounts and APIR codes on the Dashboard are formulas. openpyxl reads the values Excel worked out when the file
was last saved, so a workbook that hasn't been opened and saved in Excel has no values to read: that's reported
instead of importing blanks.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

import openpyxl

from .models import TrackerRow
from .rates import bps, current_quarter

# the workbook's statuses (Helper sheet) -> the Tracker's
STATUS_IN = {
    "not yet start": TrackerRow.NOT_STARTED, "not started": TrackerRow.NOT_STARTED,
    "wip": TrackerRow.IN_PROGRESS, "in progress": TrackerRow.IN_PROGRESS,
    "pending eye check": TrackerRow.EYE_CHECK,
    "eye check completed": TrackerRow.COMPLETE, "completed": TrackerRow.COMPLETE, "complete": TrackerRow.COMPLETE,
    "n/a": TrackerRow.NA, "na": TrackerRow.NA,
}
LABEL = dict(TrackerRow.STATUSES)
CENT = Decimal("0.01")


class DashboardError(Exception):
    """The file can't be imported at all (no Dashboard, missing columns, another quarter, not saved in Excel)."""


def _norm(v):
    return " ".join(str(v or "").split()).strip().lower()


def _is_formula(v):
    return (isinstance(v, str) and v.startswith("=")) or type(v).__name__ in ("ArrayFormula", "DataTableFormula")


def _amount(v):
    """A Dashboard amount -> Decimal to the cent, None when there's no amount. Raises ValueError for anything else.
    The Dashboard's amount formula gives 0 when the platform tab has nothing in it, so 0 is read as no amount,
    never as $0.00."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError
    try:
        d = Decimal(str(v).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise ValueError
    if not d.is_finite():
        raise ValueError
    d = d.quantize(CENT)
    return None if d == 0 else d


def _quarter_of(v):
    """The (year, q) a Quarter end / Rebate Period cell names, or None if it doesn't name one."""
    if isinstance(v, datetime):
        v = v.date()
    if isinstance(v, date):
        return current_quarter(v)
    s = _norm(v).upper().replace(" ", "")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return current_quarter(datetime.strptime(s, fmt).date())
        except ValueError:
            pass
    if len(s) == 6 and s[4] == "Q" and s[:4].isdigit() and s[5] in "1234":      # 2026Q3
        return int(s[:4]), int(s[5])
    return None


def money_text(a):
    return "no amount" if a is None else f"${a:,.2f}"


def progress_text(old_status, new_status, old_amount, new_amount, note=""):
    """The Progress entry for an imported change, e.g.
    "Imported data - In progress -> Completed, $0.00 -> $1,234.56" and the note on the next line."""
    parts = []
    if old_status != new_status:
        parts.append(f"{LABEL[old_status]} -> {LABEL[new_status]}")
    if old_amount != new_amount:
        parts.append(f"{money_text(old_amount)} -> {money_text(new_amount)}")
    text = "Imported data - " + ", ".join(parts)
    note = (note or "").strip()
    return text + (f"\nNote: {note}" if note else "")


def why_no_row(platform, fund, group, year, q):
    """Why the Tracker has no row for this platform × fund × group in the quarter, in words, and what fixes it:
    "add" (it has no master line at all) or "lines" (it has lines, but none in force in the quarter).
    A Tracker row comes from the master lines in force on at least one day of the quarter."""
    from .models import RebateLine
    from .rates import quarter_bounds
    start, end = quarter_bounds(year, q)
    what = f"{platform.name} · {fund.short_name or fund.code} · {group or 'no group'}"
    lines = list(RebateLine.objects.filter(platform=platform, fund=fund, group=group).order_by("row_id"))
    if not lines:
        return (f"{what} has no master line in Portfolio coverage, so the {year} Q{q} Tracker has no row for it. "
                "If the rebate is real, add its line, then import again.", "add")
    why = []
    for line in lines:
        if line.planned:
            why.append(f"{line.row_id} is planned")
        elif line.end_date and line.end_date <= start:
            why.append(f"{line.row_id} ended {line.end_date:%d/%m/%Y}")
        elif line.start_date and line.start_date > end:
            why.append(f"{line.row_id} starts {line.start_date:%d/%m/%Y}")
        else:
            why.append(f"{line.row_id} isn't in force in the quarter")
    if len(why) > 4:
        why = why[:4] + [f"{len(why) - 4} more"]
    one = len(lines) == 1
    return (f"{what} isn't on the {year} Q{q} Tracker: {'its master line' if one else 'none of its master lines'} "
            f"{'is not' if one else 'is'} in force in the quarter ({'; '.join(why)}). If it should be, correct the "
            f"line{'' if one else 's'} in Portfolio coverage, then import again.", "lines")


def _columns(head):
    """Header name -> column index for the columns the import reads."""
    names = [_norm(h).rstrip(" ") for h in head]
    want = {"fund": ("fund",), "apir": ("apir code", "apir"), "period": ("quarter end", "rebate period"),
            "platform": ("platform",), "group": ("group", "rebate group"), "rate": ("rebate rate (%)", "rebate rate"),
            "mismatch": ("rate mismatches",), "status": ("status",), "amount": ("rebate amount", "amount"),
            "note": ("note", "notes")}
    col = {}
    for key, options in want.items():
        for o in options:
            if o in names:
                col[key] = names.index(o)
                break
    missing = [k for k in ("platform", "group", "status", "amount") if k not in col]
    if "apir" not in col and "fund" not in col:
        missing.append("apir code")
    if missing:
        raise DashboardError("The Dashboard sheet is missing the column" + ("s " if len(missing) > 1 else " ")
                             + ", ".join(m.title() for m in missing) + ". Its first row should be the headings "
                             "Fund, APIR code, Quarter end, Platform, Group, Rebate rate (%), Rate mismatches, "
                             "Status, Rebate Amount, Note.")
    return col


def read_dashboard(data, year, q, rows, platforms, funds, groups):
    """Check a workbook's Dashboard against the Tracker rows of (year, q) and plan the changes.

    `rows` are the Tracker rows for the quarter with their tracking (status, amount); `platforms`, `funds` and
    `groups` are every Platform, Fund and RebateGroup, to recognise names that exist but have no row this quarter.
    Returns a dict: changes, unchanged (count), problems (rows not imported), warnings, missing (Tracker rows not
    on the Dashboard; each not already N/A is also a change to N/A). Raises DashboardError when the file can't be
    used at all."""
    try:
        values_wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
        formulas_wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=False)
    except Exception:
        raise DashboardError("That file couldn't be read as an Excel workbook (.xlsx or .xlsm).")
    sheet = next((n for n in values_wb.sheetnames if _norm(n) == "dashboard"), None)
    if sheet is None:
        raise DashboardError("The workbook has no Dashboard sheet.")
    values = [list(r) for r in values_wb[sheet].iter_rows(values_only=True)]
    formulas = [list(r) for r in formulas_wb[sheet].iter_rows(values_only=True)]
    values_wb.close()
    formulas_wb.close()
    if not values:
        raise DashboardError("The Dashboard sheet is empty.")
    col = _columns(values[0])

    def cell(r, key):
        i = col.get(key)
        return r[i] if i is not None and i < len(r) else None

    plat_by = {}
    for p in platforms:
        for n in (p.name, p.display_name):
            if n:
                plat_by[_norm(n)] = p
    fund_by = {}
    for f in funds:
        for n in (f.code, f.short_name):
            if n:
                fund_by[_norm(n)] = f
    group_by = {_norm(g.name): g for g in groups}
    row_by = {(r["platform"].id, r["fund"].id, r["group"].id if r["group"] else None): r for r in rows}

    problems, warnings, seen, parsed, present = [], [], {}, [], set()
    uncalculated = 0
    other_quarters = set()
    for n, (r, fr) in enumerate(zip(values[1:], formulas[1:] + [[]] * len(values)), start=2):
        if not any(v not in (None, "") for v in r):
            continue
        plat_raw, group_raw = cell(r, "platform"), cell(r, "group")
        fund_raw = cell(r, "apir") or cell(r, "fund")
        label = " · ".join(str(x) for x in (plat_raw, fund_raw, group_raw) if x not in (None, "")) or f"row {n}"
        # formula cells with no saved value: the file hasn't been through Excel
        for key in ("apir", "amount"):
            i = col.get(key)
            if i is not None and i < len(fr) and _is_formula(fr[i]) and (i >= len(r) or r[i] is None):
                uncalculated += 1
                break
        if not plat_raw and not fund_raw:
            continue
        rq = _quarter_of(cell(r, "period")) if "period" in col else None
        if rq and rq != (year, q):
            other_quarters.add(rq)
            continue

        def problem(msg):
            problems.append({"row": n, "label": label, "msg": msg})

        p = plat_by.get(_norm(plat_raw))
        f = fund_by.get(_norm(cell(r, "apir"))) or fund_by.get(_norm(cell(r, "fund")))
        g = group_by.get(_norm(group_raw)) if _norm(group_raw) else None
        if p is None:
            problem(f"Platform \"{plat_raw}\" isn't one the portal knows.")
            continue
        if f is None:
            problem(f"Fund \"{fund_raw}\" isn't one the portal knows.")
            continue
        if _norm(group_raw) and g is None:
            problem(f"Rebate group \"{group_raw}\" isn't one the portal knows.")
            continue
        key = (p.id, f.id, g.id if g else None)
        t = row_by.get(key)
        if t is None:
            msg, fix = why_no_row(p, f, g, year, q)
            problems.append({"row": n, "label": label, "msg": msg, "fix": fix, "ids": [p.id, f.id, g.id if g else None]})
            continue
        present.add(key)            # on the Dashboard, whether or not the row can be imported
        status_raw = cell(r, "status")
        status = STATUS_IN.get(_norm(status_raw)) if _norm(status_raw) else None
        if _norm(status_raw) and status is None:
            problem(f"Status \"{status_raw}\" isn't one the Tracker knows "
                    "(Not yet start, WIP, Pending eye check, Eye check completed, Completed, N/A).")
            continue
        try:
            amount = _amount(cell(r, "amount"))
        except ValueError:
            problem(f"Rebate Amount \"{cell(r, 'amount')}\" isn't a number.")
            continue
        if key in seen:
            problem(f"This platform, fund and group is also on Dashboard row {seen[key]}; neither is imported.")
            parsed = [x for x in parsed if x["key"] != key]
            continue
        seen[key] = n
        notes = []
        rate = cell(r, "rate")
        if isinstance(rate, (int, float)) and not isinstance(rate, bool) and t["rate"] is not None \
                and abs(Decimal(str(rate)) - t["rate"]) > Decimal("0.0000001"):
            notes.append(f"Workbook rate {bps(Decimal(str(rate)))} bps, portal {bps(t['rate'])} bps")
        mm = cell(r, "mismatch")
        if isinstance(mm, (int, float)) and not isinstance(mm, bool) and mm > 0:
            notes.append(f"{int(mm)} rate mismatch{'es' if mm != 1 else ''} on the platform tab")
        parsed.append({"key": key, "row": n, "t": t, "status": status, "amount": amount,
                       "note": str(cell(r, "note") or "").strip(), "warn": notes,
                       "status_raw": str(status_raw or "").strip()})

    if uncalculated:
        raise DashboardError("The Dashboard's formulas have no values saved with them, so there's nothing to read. "
                             "Open the workbook in Excel, save it, and import it again.")
    if other_quarters and not parsed and not problems:
        names = ", ".join(f"{y} Q{n}" for y, n in sorted(other_quarters))
        raise DashboardError(f"This Dashboard is for {names}, but the quarter picked is {year} Q{q}. "
                             f"Pick {names} at the top of the page and import it again.")
    if other_quarters:
        warnings.append("Rows for " + ", ".join(f"{y} Q{n}" for y, n in sorted(other_quarters))
                        + f" were left out; only {year} Q{q} is imported.")

    changes, unchanged = [], 0
    for x in parsed:
        t = x["t"]
        new_status = x["status"] or t["status"]
        new_amount = x["amount"] if x["amount"] is not None else t["amount"]
        if new_status == t["status"] and new_amount == t["amount"]:
            unchanged += 1
            continue
        changes.append({
            "key": "-".join(str(k or 0) for k in x["key"]), "row": x["row"], "r": t,
            "old_status": t["status"], "new_status": new_status, "old_amount": t["amount"], "new_amount": new_amount,
            "old_label": LABEL[t["status"]], "new_label": LABEL[new_status], "status_raw": x["status_raw"],
            "note": x["note"], "warn": x["warn"],
            "amount_kept": x["amount"] is None and t["amount"] is not None})
    # The Dashboard is the whole quarter: a Tracker row it leaves out has nothing to pay, so it becomes N/A
    # (the review lists it, and its Progress note says why). A row already N/A stays as it is.
    missing = [r for k, r in row_by.items() if k not in present]
    for t in missing:
        if t["status"] == TrackerRow.NA:
            continue
        changes.append({
            "key": "-".join(str(k or 0) for k in (t["platform"].id, t["fund"].id, t["group"].id if t["group"] else None)),
            "row": None, "r": t, "old_status": t["status"], "new_status": TrackerRow.NA,
            "old_amount": t["amount"], "new_amount": t["amount"],
            "old_label": LABEL[t["status"]], "new_label": LABEL[TrackerRow.NA], "status_raw": "",
            "note": "", "warn": [], "amount_kept": False, "not_on_dashboard": True})
    flagged = [{"r": x["t"], "warn": x["warn"]} for x in parsed if x["warn"]]
    return {"changes": changes, "unchanged": unchanged, "problems": problems, "warnings": warnings,
            "missing": missing, "flagged": flagged, "read": len(parsed)}
