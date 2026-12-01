"""Import the v6 master workbook (and code tables from a quarterly tracker) into Rebate Portal.

    python manage.py import_v6 "data/source/Rebate Master List Consolidated v6.xlsx" \
        --tracker "data/source/Rebate Tracker Template Q3 2026.xlsx"

The workbooks are only read, never written. Work from copies, not the live SharePoint files.
After loading, every line is re-priced with the app's rate engine and compared to the values
Excel last calculated in the workbook, so you can see the import is faithful.
"""
from datetime import date, datetime
from decimal import Decimal

import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from master.dealer import add_details_to_note, clean_dealer_group, is_placeholder, needs_cleaning
from master.models import (DIRECT_CLIENTS_PLATFORM, AdhocChange, CodeMapping, DirectClient, Fund, Platform,
                           RateCardEntry, RateChange, RateOverride, RebateGroup, RebateLine)
from master.rates import RateBook

REASON = "Imported from v6 master workbook"

# What we know about each platform from the Q3 2026 tracker: display name and data source.
PLATFORM_META = {
    "Hub": ("HUB24", Platform.PLATFORM_DATA),
    "Netwealth": ("Netwealth", Platform.PLATFORM_DATA),
    "Praemium": ("Praemium / Powerwrap", Platform.PLATFORM_DATA),
    "Insignia": ("Insignia", Platform.PLATFORM_DATA),
    "Mason_Stevens": ("Mason Stevens", Platform.STATEMENT_ONLY),
    "AMP": ("AMP (NMMT)", Platform.PLATFORM_DATA),
    "Macquarie": ("Macquarie Wrap", Platform.PLATFORM_DATA),
    "CFS": ("CFS (FNZ)", Platform.PLATFORM_DATA),
    "BT_Panorama": ("BT Panorama", Platform.PLATFORM_DATA),
    "Direct_clients": ("Direct clients", Platform.REGISTRY),
    "Pitcher_Partners": ("Pitcher Partners", Platform.REGISTRY),
    "AMM": ("AMM", Platform.STATEMENT_ONLY),
}


def txt(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def as_date(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    raise CommandError(f"Expected a date, got {v!r}")


def as_rate(v):
    if v in (None, ""):
        return None
    return Decimal(str(round(float(v), 7)))


def header_index(row):
    return {txt(h): i for i, h in enumerate(row) if txt(h)}


def table_rows(wb, table_name):
    for ws in wb.worksheets:
        if table_name in ws.tables:
            ref = ws.tables[table_name].ref
            rows = list(ws[ref])
            head = [txt(c.value) for c in rows[0]]
            return head, [[c.value for c in r] for r in rows[1:]]
    raise CommandError(f"Table {table_name} not found in tracker")


class Command(BaseCommand):
    help = "Import the v6 rebate master workbook (read-only) into the database."

    def add_arguments(self, parser):
        parser.add_argument("master", help="Path to a COPY of 'Rebate Master List Consolidated v6.xlsx'")
        parser.add_argument("--tracker", help="Path to a COPY of a quarterly tracker (for Hub24/Netwealth code tables "
                                              "and fund short names)")
        parser.add_argument("--replace", action="store_true", help="Delete all existing master data first")

    def handle(self, master, tracker=None, replace=False, **opts):
        self.warnings = []
        if RebateLine.objects.exists() and not replace:
            raise CommandError("The database already has data. Re-run with --replace to wipe and re-import.")

        wb = openpyxl.load_workbook(master, read_only=True, data_only=True)
        twb = openpyxl.load_workbook(tracker, data_only=True) if tracker else None

        with transaction.atomic():
            if replace:
                for m in (RateChange, CodeMapping, AdhocChange, RateOverride, RateCardEntry, RebateLine,
                          DirectClient, RebateGroup, Platform, Fund):
                    m.objects.all().delete()
            self.groups = {}
            self.load_lists(wb, twb)
            self.load_lines(wb)
            self.load_rate_card(wb)
            self.load_overrides(wb)
            if twb:
                self.load_mappings(twb)

        self.stdout.write(self.style.SUCCESS(
            f"Imported {Fund.objects.count()} funds, {Platform.objects.count()} platforms, "
            f"{RebateGroup.objects.count()} groups, {RebateLine.objects.count()} lines, "
            f"{RateCardEntry.objects.count()} rate card entries, {RateOverride.objects.count()} overrides, "
            f"{CodeMapping.objects.count()} code mappings."))
        self.verify(wb)
        if self.warnings:
            self.stdout.write(self.style.WARNING(f"\n{len(self.warnings)} things to look at:"))
            for w in self.warnings:
                self.stdout.write(f"  - {w}")

    # ------------------------------------------------------------------ helpers
    def group(self, name, source):
        name = txt(name)
        if not name:
            return None
        key = name.lower()
        if key not in self.groups and source != "Lists":
            # Tracker tables often use a shortened name ("Lipman Burgon" for "Lipman Burgon And Partners Pty Ltd").
            prefix = [g for k, g in self.groups.items() if k.startswith(key + " ")]
            if len(prefix) == 1:
                self.warnings.append(f"{source} uses '{name}' – matched to existing group '{prefix[0]}'.")
                self.groups[key] = prefix[0]
        if key not in self.groups:
            g = RebateGroup(name=name)
            g._change_reason = REASON
            g.save()
            self.groups[key] = g
            if source != "Lists":
                self.warnings.append(f"Group '{name}' is used in {source} but is not in the v6 Lists tab – created it.")
        return self.groups[key]

    # ------------------------------------------------------------------ loaders
    def load_lists(self, wb, twb):
        rows = list(wb["Lists"].iter_rows(values_only=True))
        h = header_index(rows[0])
        short = {}
        if twb:
            head, trows = table_rows(twb, "FundCode")
            for r in trows:
                s, code = txt(r[head.index("Fund")]), txt(r[head.index("Code")])
                if s and code and code not in short:
                    short[code] = s
        for r in rows[1:]:
            code = txt(r[h["Fund Code"]])
            if code:
                f = Fund(code=code, name=txt(r[h["Fund Name"]]), short_name=short.get(code, ""),
                         standard_fee=as_rate(r[h["Fund Manager Standard Fee (Ex GST)"]]), note=txt(r[h["Note"]]))
                f._change_reason = REASON
                f.save()
        # The Lists tab has two "Platforms" columns: F (dropdown list) and J (next to Contacts, col K).
        contacts = {txt(r[9]): txt(r[10]) for r in rows[1:] if txt(r[9])}
        order = [txt(r[5]) for r in rows[1:] if txt(r[5])]
        for name in order:
            disp, src = PLATFORM_META.get(name, (name, Platform.PLATFORM_DATA))
            p = Platform(name=name, display_name=disp, data_source=src,
                         contact_emails=contacts.get(name, ""))
            p._change_reason = REASON
            p.save()
        for r in rows[1:]:
            self.group(r[h["Rebate Groups"]], "Lists")
        self.funds = {f.code: f for f in Fund.objects.all()}
        self.platforms = {p.name: p for p in Platform.objects.all()}

    def load_lines(self, wb):
        rows = wb["Rebate_Master"].iter_rows(values_only=True)
        h = header_index(next(rows))
        n = 0
        for r in rows:
            rid = txt(r[h["Row ID"]])
            if not rid:
                if any(txt(v) for v in r[:12]):
                    self.warnings.append(f"Skipped a Rebate_Master row with no Row ID: {[txt(v) for v in r[:6]]}")
                continue
            fund = self.funds.get(txt(r[h["Fund Code"]]))
            plat = self.platforms.get(txt(r[h["Platform"]]))
            if not fund or not plat:
                self.warnings.append(f"{rid}: unknown fund or platform ({txt(r[h['Fund Code']])}, {txt(r[h['Platform']])}) – skipped")
                continue
            line = RebateLine(
                row_id=rid, fund=fund, platform=plat, group=self.group(r[h["Rebate Group"]], "Rebate_Master"),
                dealer_group=txt(r[h["Dealer Group / Investment Manager"]]),
                managed_account_series=txt(r[h["Managed Account Series"]]),
                managed_portfolio=txt(r[h["Managed Portfolio"]]), portfolio_code=txt(r[h["Portfolio Code"]]),
                registered_scheme=txt(r[h["Registered Scheme"]]), start_date=as_date(r[h["Start Date"]]),
                end_date=as_date(r[h["End Date"]]), note=txt(r[h["Note"]]))
            if is_placeholder(line.dealer_group):   # "Managed Portfolio" is the line type, not a dealer
                line.dealer_group = ""
            if needs_cleaning(line.dealer_group):   # company name only; ABN / AFSL text goes to the Note
                line.note = add_details_to_note(line.note, line.dealer_group)
                line.dealer_group = clean_dealer_group(line.dealer_group)
            line.direct_client = self.direct_client(line, txt(r[h["Payment Details (Direct)"]]),
                                                    txt(r[h["Contact Emails (Direct)"]]))
            line._change_reason = REASON
            line.save()
            n += 1
        self.lines = {l.row_id: l for l in RebateLine.objects.all()}

    def direct_client(self, line, bank, contacts):
        """Lines paid directly (Direct clients platform, or any line with bank details / contacts) share one
        Direct client per rebate group + investor."""
        direct = line.platform.name == DIRECT_CLIENTS_PLATFORM
        if not line.group or not (direct or bank or contacts):
            return None
        name = line.dealer_group if direct else ""
        number = line.managed_portfolio if direct else ""
        key = (line.group.pk, name.lower(), number, contacts)
        cache = self.__dict__.setdefault("_direct_clients", {})
        client = cache.get(key)
        if client is None:
            client = DirectClient(group=line.group, investor_name=name, investor_number=number,
                                  bank_details=bank, contact_emails=contacts)
            client._change_reason = REASON
            client.save()
            cache[key] = client
        elif bank and not client.bank_details:
            client.bank_details = bank
            client._change_reason = REASON
            client.save()
        return client

    def load_rate_card(self, wb):
        rows = wb["Rate_Card"].iter_rows(values_only=True)
        h = header_index(next(rows))
        for r in rows:
            code = txt(r[h["Fund Code"]])
            if not code:
                continue
            ptxt = txt(r[h["Platform"]])
            e = RateCardEntry(
                fund=self.funds[code], platform=None if ptxt in ("", "All") else self.platforms[ptxt],
                group=self.group(r[h["Rebate Group"]], "Rate_Card"), effective_from=as_date(r[h["Effective From"]]),
                rate=as_rate(r[h["Rate"]]), reference=txt(r[h["Reference / Approval"]]), note=txt(r[h["Note"]]))
            e._change_reason = REASON
            e.save()

    def load_overrides(self, wb):
        rows = wb["Overrides"].iter_rows(values_only=True)
        h = header_index(next(rows))
        for r in rows:
            rid = txt(r[h["Row ID"]])
            if not rid:
                continue
            if rid not in self.lines:
                self.warnings.append(f"Override for unknown Row ID {rid} – skipped")
                continue
            o = RateOverride(line=self.lines[rid], effective_from=as_date(r[h["Effective From"]]),
                             rate=as_rate(r[h["Override Rate"]]), reference=txt(r[h["Reference / Approval"]]),
                             note=txt(r[h["Note"]]))
            o._change_reason = REASON
            o.save()

    def load_mappings(self, twb):
        for table, plat_name, code_col, group_col in [("HubConv", "Hub", "Managed Portfolio Code", "Group"),
                                                      ("NetwealthConv", "Netwealth", "Code", "Group")]:
            plat = self.platforms[plat_name]
            head, rows = table_rows(twb, table)
            ci, gi = head.index(code_col), head.index(group_col)
            seen = {}
            for r in rows:
                code, gname = txt(r[ci]), txt(r[gi])
                if not code:
                    continue
                if code in seen:
                    if seen[code].lower() != gname.lower():
                        self.warnings.append(f"{table}: code {code} appears twice with different groups "
                                             f"('{seen[code]}' and '{gname}') – kept the first")
                    continue
                seen[code] = gname
                grp = self.group(gname, f"tracker {table}")
                if grp is None:
                    self.warnings.append(f"{table}: code {code} has no group – skipped")
                    continue
                # Netwealth lines carry "DEALER-APIR"; the code table holds the dealer part only.
                matches = [l for l in self.lines.values() if l.platform_id == plat.id
                           and (l.portfolio_code == code or l.portfolio_code.split("-")[0] == code)]
                m = CodeMapping(platform=plat, code=code, group=grp, line=matches[0] if len(matches) == 1 else None,
                                description=(matches[0].managed_portfolio if matches else ""),
                                note=f"From Q3 2026 tracker table {table}")
                m._change_reason = REASON
                m.save()
                if matches and any(l.group_id != grp.id for l in matches):
                    self.warnings.append(f"{plat_name} code {code}: tracker maps it to '{grp}', master line(s) "
                                         f"{', '.join(l.row_id for l in matches)} say "
                                         f"'{matches[0].group}'")

    # ------------------------------------------------------------------ verification
    def verify(self, wb):
        as_at = None
        for r in wb["Readme"].iter_rows(values_only=True):
            if txt(r[1]) == "Rates As At":
                as_at = as_date(r[2])
        if not as_at:
            self.stdout.write(self.style.WARNING("Could not find 'Rates As At' in the Readme – skipped verification."))
            return
        rows = wb["Rebate_Master"].iter_rows(values_only=True)
        h = header_index(next(rows))
        excel = {txt(r[h["Row ID"]]): r for r in rows if txt(r[h["Row ID"]])}
        book = RateBook()
        diffs = 0
        for line in RebateLine.objects.select_related("group"):
            x = excel.get(line.row_id)
            if x is None:
                continue
            res = book.evaluate(line, as_at)
            ex_status, ex_applied, ex_check = txt(x[h["Status"]]), as_rate(x[h["Applied Rate"]]), txt(x[h["Data Check"]])
            problems = []
            if ex_status != res.status:
                problems.append(f"status Excel={ex_status} app={res.status}")
            if ex_applied != res.applied_rate:
                problems.append(f"applied rate Excel={ex_applied} app={res.applied_rate}")
            if ex_check != res.check:
                problems.append(f"data check Excel={ex_check} app={res.check}")
            if problems:
                diffs += 1
                self.warnings.append(f"Verification {line.row_id} ({line}): " + "; ".join(problems))
        msg = f"Verification as at {as_at:%d/%m/%Y}: {len(excel)} lines compared with Excel's values, {diffs} differ."
        if diffs:
            msg += (" Check each one: Excel's saved values can be out of date if the workbook was not "
                    "recalculated before it was saved.")
        self.stdout.write(self.style.SUCCESS(msg) if diffs == 0 else self.style.WARNING(msg))
