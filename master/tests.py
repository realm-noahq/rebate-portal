import os
from datetime import date
from decimal import Decimal as D

import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import AdhocChange, Fund, Platform, RateCardEntry, RateChange, RateOverride, RebateGroup, RebateLine
from .rates import RateBook, current_quarter, quarter_bounds


class RateEngineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.stif = Fund.objects.create(code="OMF3725AU", name="STIF", short_name="STIF")
        cls.hub = Platform.objects.create(name="Hub")
        cls.nw = Platform.objects.create(name="Netwealth")
        cls.evi = RebateGroup.objects.create(name="Evidentia")
        RateCardEntry.objects.create(fund=cls.stif, group=cls.evi, effective_from=date(2020, 1, 1), rate=D("0.0003"))
        RateCardEntry.objects.create(fund=cls.stif, group=cls.evi, effective_from=date(2026, 8, 1), rate=D("0.0004"))
        RateCardEntry.objects.create(fund=cls.stif, group=cls.evi, platform=cls.nw, effective_from=date(2020, 1, 1),
                                     rate=D("0.0002"))
        cls.line = RebateLine.objects.create(row_id="R0001", fund=cls.stif, platform=cls.hub, group=cls.evi,
                                             start_date=date(2025, 1, 1))
        cls.nw_line = RebateLine.objects.create(row_id="R0002", fund=cls.stif, platform=cls.nw, group=cls.evi)

    def test_effective_dating(self):
        book = RateBook()
        self.assertEqual(book.evaluate(self.line, date(2026, 7, 31)).applied_rate, D("0.0003"))
        self.assertEqual(book.evaluate(self.line, date(2026, 8, 1)).applied_rate, D("0.0004"))

    def test_platform_specific_beats_all(self):
        r = RateBook().evaluate(self.nw_line, date(2026, 9, 30))
        self.assertEqual(r.applied_rate, D("0.0002"))

    def test_override_and_ending_it(self):
        RateOverride.objects.create(line=self.line, effective_from=date(2026, 1, 1), rate=D("0.0010"))
        RateOverride.objects.create(line=self.line, effective_from=date(2026, 9, 1), rate=None)
        book = RateBook()
        r = book.evaluate(self.line, date(2026, 6, 30))
        self.assertEqual((r.applied_rate, r.source), (D("0.0010"), "Override"))
        r = book.evaluate(self.line, date(2026, 9, 30))
        self.assertEqual((r.applied_rate, r.source), (D("0.0004"), "Rate Card"))

    def test_status_and_lookup_date(self):
        self.line.end_date = date(2026, 7, 15)
        r = RateBook().evaluate(self.line, date(2026, 9, 30))
        self.assertEqual(r.status, "Removed")
        self.assertEqual(r.lookup_date, date(2026, 7, 15))
        self.assertEqual(r.applied_rate, D("0.0003"))
        self.assertEqual(RateBook().evaluate(self.line, date(2024, 12, 31)).status, "Not started")

    def test_missing_group_and_rate(self):
        other = RebateGroup.objects.create(name="Nobody")
        l1 = RebateLine.objects.create(row_id="R0003", fund=self.stif, platform=self.hub)
        l2 = RebateLine.objects.create(row_id="R0004", fund=self.stif, platform=self.hub, group=other)
        book = RateBook()
        self.assertEqual(book.evaluate(l1, date(2026, 9, 30)).check, "Missing rebate group")
        self.assertEqual(book.evaluate(l2, date(2026, 9, 30)).check, "Missing rate")

    def test_segments_split_mid_quarter(self):
        start, end = quarter_bounds(2026, 3)
        self.assertEqual((start, end), (date(2026, 7, 1), date(2026, 9, 30)))
        segs = RateBook().segments(self.line, start, end)
        self.assertEqual(segs, [(date(2026, 7, 1), date(2026, 7, 31), D("0.0003")),
                                (date(2026, 8, 1), date(2026, 9, 30), D("0.0004"))])

    def test_quarter_bounds_q4(self):
        self.assertEqual(quarter_bounds(2026, 4), (date(2026, 10, 1), date(2026, 12, 31)))

    def test_next_row_id(self):
        self.assertEqual(RebateLine.next_row_id(), "R0003")


class PageTests(TestCase):
    """Demo mode is on in tests (the default), so no login is needed anywhere."""

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def test_no_login_needed(self):
        self.assertEqual(self.client.get(reverse("master:overview")).status_code, 200)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertNotContains(self.client.get("/admin/"), "Log out")

    @override_settings(REBATEHUB_DEMO_MODE=False)
    def test_login_required_when_demo_mode_off(self):
        self.assertEqual(self.client.get(reverse("master:overview")).status_code, 302)

    def test_pages_render(self):
        for name in ("overview", "lines", "rates", "quarter"):
            resp = self.client.get(reverse(f"master:{name}"), {"as_at": "2026-09-30", "year": 2026, "q": 3})
            self.assertEqual(resp.status_code, 200, name)
        # data checks live on the overview; the old address redirects there
        overview = self.client.get(reverse("master:overview"))
        self.assertContains(overview, 'id="checks"')
        self.assertContains(overview, "Active lines that need attention")
        self.assertNotContains(overview, "By platform")
        self.assertRedirects(self.client.get(reverse("master:checks"), {"as_at": "2026-09-30"}),
                             "/?year=2026&q=3#checks", fetch_redirect_response=False)
        # the platform summary and rate change register live on Rates
        rates = self.client.get(reverse("master:rates"), {"as_at": "2026-09-30"})
        self.assertContains(rates, "By platform")
        self.assertContains(rates, "+ Rate card change")
        self.assertContains(rates, "<h2>Rate changes</h2>")
        self.assertNotContains(rates, "<h2>Ad hoc changes</h2>")
        self.assertContains(rates, 'id="rate-card"')
        self.assertContains(rates, f'data-card="{self.evi.pk}-{self.stif.pk}"')
        self.assertNotContains(rates, 'idle-card"')   # Evidentia has active lines
        # the rate card is a table: one row per agreement, with its rate, lines and a link to its page
        row = rates.context["card_rows"][0]
        self.assertEqual((row["group"], row["fund"], row["lines"]), (self.evi, self.stif, 2))
        self.assertContains(rates, f'href="{row["url"]}">Open</a>')
        # an agreement whose lines have all ended is hidden (still there for its history); one with no lines yet shows
        ended = RebateGroup.objects.create(name="Ended group")
        RateCardEntry.objects.create(fund=self.stif, group=ended, effective_from=date(2020, 1, 1), rate=D("0.0003"))
        RebateLine.objects.create(fund=self.stif, platform=self.hub, group=ended, end_date=date(2024, 6, 30))
        fresh = RebateGroup.objects.create(name="Fresh group")
        RateCardEntry.objects.create(fund=self.stif, group=fresh, effective_from=date(2026, 1, 1), rate=D("0.0003"))
        rates = self.client.get(reverse("master:rates"), {"as_at": "2026-09-30"})
        self.assertContains(rates, 'idle-card"', count=1)
        self.assertContains(rates, "no lines yet", count=1)
        self.assertContains(rates, "1 agreement with active lines")
        self.assertContains(rates, 'data-n="1">show 1</button>')
        self.assertEqual([r["active"] for r in rates.context["platform_rows"] if r["platform"] == self.hub], [1])
        resp = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        self.assertContains(resp, "Rate change in quarter: 3 bps → 4 bps from 01/08")

    def test_theme_switch_on_every_page(self):
        # light / dark switch at the top right of the app tabs and the Reference data pages; theme set in <head>
        for url in (reverse("master:overview"), reverse("master:lines"), reverse("master:rates"),
                    reverse("master:quarter"), reverse("master:add_lines"), "/admin/", "/admin/master/rebategroup/"):
            page = self.client.get(url)
            self.assertContains(page, 'class="theme-toggle"', count=1, msg_prefix=url)
            html = page.content.decode()
            self.assertLess(html.index("master/theme.js"), html.index("</head>"), url)

    def test_colour_tokens_are_not_self_referencing(self):
        # a token defined as itself (--x: var(--x)) is ignored by browsers and silently loses its colour
        import re
        from django.contrib.staticfiles import finders
        for name in ("master/app.css", "master/admin-extra.css"):
            css = open(finders.find(name), encoding="utf-8").read()
            self.assertEqual(re.findall(r"(--[\w-]+):\s*var\([,)]", css), [], name)

    def test_platforms_have_no_data_source(self):
        self.assertNotContains(self.client.get("/admin/master/platform/"), "Data source")
        self.assertNotContains(self.client.get(f"/admin/master/platform/{self.hub.pk}/change/"), 'name="data_source"')

    def test_edit_data_filter_bar(self):
        from .models import CodeMapping
        CodeMapping.objects.create(platform=self.hub, code="CHR001", group=self.evi)
        CodeMapping.objects.create(platform=self.nw, code="ALLINV", group=self.evi)
        unused_platform = Platform.objects.create(name="No mappings")
        unused = RebateGroup.objects.create(name="Unused group")
        page = self.client.get("/admin/master/codemapping/")
        # filters are a bar of dropdowns above the list, not Django's side panel
        self.assertContains(page, 'class="rh-filters"')
        self.assertNotContains(page, 'id="changelist-filter"')
        # only platforms and groups that have code mappings are offered
        self.assertContains(page, f'?platform__id__exact={self.hub.pk}"')
        self.assertContains(page, f'?platform__id__exact={self.nw.pk}"')
        self.assertNotContains(page, f'?platform__id__exact={unused_platform.pk}"')
        self.assertNotContains(page, unused.name)
        # picking one filters the list; Clear filters appears
        page = self.client.get(f"/admin/master/codemapping/?platform__id__exact={self.nw.pk}")
        self.assertContains(page, "1 of 2 shown")
        self.assertContains(page, "Clear filters")
        # search keeps the filters (hidden fields) and lists with no filters still get the search box
        page = self.client.get(f"/admin/master/codemapping/?platform__id__exact={self.hub.pk}&q=CHR")
        self.assertContains(page, f'<input type="hidden" name="platform__id__exact" value="{self.hub.pk}">')
        self.assertContains(page, "1 of 2 shown")
        self.assertContains(self.client.get("/admin/master/fund/"), 'class="rh-filters"')

    def test_excel_exports(self):
        for name, params in (("lines", {"format": "xlsx"}),):
            resp = self.client.get(reverse(f"master:{name}"), params)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.content.startswith(b"PK"))

    def test_admin_pages(self):
        for model in ("codemapping",):  # empty list: Django shows no button bar
            resp = self.client.get(f"/admin/master/{model}/")
            self.assertEqual(resp.status_code, 200, model)
            self.assertContains(resp, 'class="addlink"')
        for model in ("rebateline", "rebategroup", "platform", "fund"):
            resp = self.client.get(f"/admin/master/{model}/")
            self.assertEqual(resp.status_code, 200, model)
            self.assertContains(resp, ">Add</a>")
            self.assertNotContains(resp, ">Edit</button>")
            # no visible Delete button: the right-click menu clicks this hidden one
            self.assertContains(resp, 'class="button rh-btn rh-delete"')
            self.assertContains(resp, 'hidden tabindex="-1" aria-hidden="true">Delete</button>')
            self.assertContains(resp, "master/row-menu.js")
            self.assertNotContains(resp, "Delete selected")
        self.assertEqual(self.client.get(f"/admin/master/rebateline/{self.line.pk}/change/").status_code, 200)
        # Row ID is set by the system: shown greyed out, not an input, on add and on edit
        add = self.client.get("/admin/master/rebateline/add/")
        self.assertContains(add, '<div class="readonly">R0003 <span class="assigned-hint">assigned when saved</span>')
        self.assertNotContains(add, 'name="row_id"')
        self.assertNotContains(self.client.get(f"/admin/master/rebateline/{self.line.pk}/change/"), 'name="row_id"')
        self.client.post("/admin/master/rebateline/add/", {
            "row_id": "R9999", "fund": self.stif.pk, "platform": self.hub.pk, "group": self.evi.pk,
            **{f"code_mappings-{k}": v for k, v in
               {"TOTAL_FORMS": 0, "INITIAL_FORMS": 0, "MIN_NUM_FORMS": 0, "MAX_NUM_FORMS": 1000}.items()}})
        self.assertEqual(RebateLine.objects.latest("pk").row_id, "R0003")   # a posted row_id is ignored
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 404)
        # rate changes and overrides are handled on the Rates tab now
        self.assertEqual(self.client.get("/admin/master/ratechange/").status_code, 404)
        self.assertEqual(self.client.get("/admin/master/rateoverride/").status_code, 404)
        self.assertEqual(self.client.get("/admin/master/ratecardentry/").status_code, 404)   # rate card: Rates tab
        self.assertNotContains(self.client.get("/admin/master/rebateline/add/"), "overrides-TOTAL_FORMS")
        self.assertNotContains(self.client.get(f"/admin/master/rebateline/{self.line.pk}/change/"), "overrides-TOTAL_FORMS")
        # Reference data home lists only what has no tab of its own; lines and rate card forms still open from the tabs
        home = self.client.get("/admin/")
        for hidden in ("/admin/master/rebateline/", "/admin/master/ratecardentry/", "/admin/master/rateoverride/"):
            self.assertNotContains(home, f'href="{hidden}"')
        for shown in ("/admin/master/codemapping/", "/admin/master/fund/", "/admin/master/platform/",
                      "/admin/master/rebategroup/"):
            self.assertContains(home, f'href="{shown}"')

    def test_direct_client_form(self):
        from .models import DirectClient
        dc = DirectClient.objects.create(group=self.evi, investor_name="Apex", bank_details="CBA\nBSB 062-000")
        self.line.direct_client = dc
        self.line.save()
        page = self.client.get(f"/admin/master/directclient/{dc.pk}/change/")
        # the lines paid to the client: a compact table, Row ID opens the line and comes back here
        self.assertContains(page, '<table class="rh-mini">')
        self.assertContains(page, f'href="/admin/master/rebateline/{self.line.pk}/change/?next=/admin/master/directclient/{dc.pk}/change/">{self.line.row_id}</a>')
        self.assertContains(page, '<span class="rh-st on">Active</span>', html=True)
        self.assertNotContains(page, "inlinechangelink")          # no old-style inline with a pencil link
        # text boxes start three lines tall
        self.assertContains(page, 'name="bank_details" cols="60" rows="3"')
        empty = self.client.get("/admin/master/directclient/add/")
        self.assertContains(empty, "No master lines point to this client yet")
        # the investor number (Boardroom Unitholder ID) is required
        self.assertContains(empty, "Boardroom Unitholder ID, e.g. U0013707570.")
        resp = self.client.post("/admin/master/directclient/add/", {"group": self.evi.pk, "investor_name": "No number"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "This field is required.")
        self.assertFalse(DirectClient.objects.filter(investor_name="No number").exists())
        # one Save button on the edit forms
        for page in (page, empty, self.client.get("/admin/master/platform/add/")):
            self.assertContains(page, 'name="_save"')
            self.assertNotContains(page, 'name="_addanother"')
            self.assertNotContains(page, 'name="_continue"')

    def test_history_page(self):
        p = self.hub
        p.display_name = "HUB24"
        p.save()
        p.display_name = ""
        p._change_reason = "Name cleared"
        p.save()
        page = self.client.get(f"/admin/master/platform/{p.pk}/history/")
        self.assertContains(page, '<table id="change-history" class="rh-history">')
        self.assertContains(page, '<span class="h-badge h-~">Changed</span>')
        self.assertContains(page, "Name cleared")
        self.assertContains(page, '<span class="h-new">(blank)</span>', html=True)
        self.assertContains(page, ">System</span>")          # no person behind it: not "None"
        self.assertNotContains(page, "<td>None</td>")
        # clicking a date opens that version (it used to fail on the Back button)
        version = p.history.earliest("history_date")
        page = self.client.get(f"/admin/master/platform/{p.pk}/history/{version.history_id}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, f'href="/admin/master/platform/{p.pk}/history/"')
        self.assertContains(page, "Back to History")

    def test_reference_data_home(self):
        from django.contrib.admin.models import CHANGE, LogEntry
        from django.contrib.contenttypes.models import ContentType
        home = self.client.get("/admin/")
        self.assertContains(home, "<h1>Reference data</h1>", html=True)
        self.assertContains(home, ">Reference data</a>")       # the tab's name in the top bar
        self.assertNotContains(home, "Edit data")
        # a card per list, in sections (Base data, Work data, File), in a set order, each with its count
        text = home.content.decode()
        marks = ['id="sec-base">Base data</h2>'] + [f'<span class="rh-card-title">{t}</span>' for t in
                 ("Rebate groups", "Platforms", "Funds", "Direct clients")] + [
                 'id="sec-work">Work data</h2>', '<span class="rh-card-title">Code mappings</span>',
                 'id="sec-file">File</h2>', '<span class="rh-card-title">Workings template</span>']
        self.assertEqual([text.index(t) for t in marks], sorted(text.index(t) for t in marks))
        self.assertNotIn('id="sec-other"', text)
        self.assertContains(home, f"<b>{Platform.objects.count()}</b> record")
        # the whole card opens the list; no separate Add / Open buttons
        self.assertContains(home, '<a class="rh-card" href="/admin/master/platform/">')
        self.assertNotContains(home, "rh-pill")
        # recent actions: what, what kind, when, with an icon per kind
        self.assertContains(home, "Recent actions")
        LogEntry.objects.create(user_id=home.wsgi_request.user.pk, content_type=ContentType.objects.get_for_model(Platform),
                                object_id=str(self.hub.pk), object_repr="Hub", action_flag=CHANGE)
        home = self.client.get("/admin/")
        self.assertContains(home, '<li class="k-change">')
        self.assertContains(home, f'<a href="/admin/master/platform/{self.hub.pk}/change/">Hub</a>')
        self.assertContains(home, "Changed · Platform · <time")
        self.assertContains(home, "just now")
        # the admin's section page goes to the home page
        self.assertRedirects(self.client.get("/admin/master/"), "/admin/", fetch_redirect_response=False)
        # the old coloured icons are replaced by line icons on the forms
        from django.contrib.staticfiles import finders
        css = open(finders.find("master/admin-extra.css"), encoding="utf-8").read()
        self.assertIn("a.related-widget-wrapper-link.change-related { --ico: var(--ico-pencil); }", css)
        self.assertIn("a.related-widget-wrapper-link img { display: none; }", css)

    def test_delete_button_asks_to_confirm(self):
        g = RebateGroup.objects.create(name="Temp group")
        resp = self.client.post("/admin/master/rebategroup/", {"action": ["delete_selected"],
                                                               "index": "0", "_selected_action": [g.pk]})
        self.assertContains(resp, "Are you sure")
        resp = self.client.post("/admin/master/rebategroup/", {"action": "delete_selected", "post": "yes",
                                                               "_selected_action": [g.pk]})
        self.assertFalse(RebateGroup.objects.filter(pk=g.pk).exists())

    def test_reference_lists_have_no_multi_select(self):
        for url in ("rebategroup", "platform", "fund", "directclient"):
            page = self.client.get(f"/admin/master/{url}/")
            self.assertContains(page, " rh-single", msg_prefix=url)
            self.assertNotContains(page, "Tick rows first", msg_prefix=url)
        page = self.client.get("/admin/master/codemapping/")
        self.assertNotContains(page, " rh-single")                 # other lists keep their tick boxes
        # several at once is turned away, even when posted
        a, b = RebateGroup.objects.create(name="Temp A"), RebateGroup.objects.create(name="Temp B")
        resp = self.client.post("/admin/master/rebategroup/", {"action": ["delete_selected"], "index": "0",
                                                               "_selected_action": [a.pk, b.pk]}, follow=True)
        self.assertContains(resp, "Delete one row at a time")
        self.assertEqual(RebateGroup.objects.filter(pk__in=[a.pk, b.pk]).count(), 2)

    def test_back_links(self):
        self.assertContains(self.client.get("/admin/master/codemapping/add/"), "Back to Code mappings")
        self.assertContains(self.client.get("/admin/master/codemapping/"), "Back to Reference data")
        resp = self.client.get("/admin/master/rebateline/add/?next=/lines/%3Fplatform%3D1")
        self.assertContains(resp, 'href="/lines/?platform=1"')
        # never send people off-site
        resp = self.client.get("/admin/master/rebateline/add/?next=https://example.com/")
        self.assertNotContains(resp, "example.com\"")

    def test_save_returns_to_next_page(self):
        resp = self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/?next=/rates/",
                                {"name": "Evidentia", "notes": "x"})
        self.assertRedirects(resp, "/rates/", fetch_redirect_response=False)
        resp = self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/?next=/rates/",
                                {"name": "Evidentia", "notes": "y",
                                 "_continue": "1"})
        self.assertNotEqual(resp.url, "/rates/")

    def test_history_records_demo_user(self):
        self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/",
                         {"name": "Evidentia", "notes": "changed"})
        self.assertEqual(self.evi.history.latest().history_user.username, "demo")


    def test_overview_quarter_picker(self):
        resp = self.client.get(reverse("master:overview"), {"year": 2026, "q": 3})
        self.assertEqual(resp.context["as_at"], date(2026, 7, 1))
        self.assertContains(resp, "2026 Q3")
        self.assertNotContains(resp, "Next Row ID")
        self.assertNotContains(resp, 'type="date"')

    def test_open_rate_change_rows_are_clickable(self):
        rc = RateChange.objects.create(fund=self.stif, group=self.evi, effective_from=date(2026, 10, 1),
                                       new_rate=D("0.0005"))
        resp = self.client.get(reverse("master:overview"))
        self.assertContains(resp, f'<tr data-href="/rates/?change={rc.pk}#changes" tabindex="0"')
        self.assertContains(resp, "master/rowlink.js")

    def test_overview_headline_boxes_for_the_quarter(self):
        from .views import _next_quarter_countdown
        RebateLine.objects.create(row_id="R0003", fund=self.stif, platform=self.hub, group=self.evi,
                                  start_date=date(2026, 8, 15))
        RateCardEntry.objects.create(fund=self.stif, group=self.evi, platform=self.nw, effective_from=date(2026, 9, 1),
                                     rate=D("0.0001"))   # a decrease
        ac = AdhocChange.objects.create(fund=self.stif, group=self.evi, year=2026, quarter=3, rate=D("0.0005"))
        RateOverride.objects.create(line=self.line, effective_from=date(2026, 7, 1), end_date=date(2026, 9, 30),
                                    rate=D("0.0005"), adhoc=ac)
        resp = self.client.get(reverse("master:overview"), {"year": 2026, "q": 3})
        c = resp.context
        self.assertEqual((c["new_lines"], c["increases"], c["decreases"], c["adhoc_count"], c["adhoc_lines"]),
                         (1, 1, 1, 1, 1))
        for label in ("Tracker rows complete", "Rate changes to act on", "Rate changes in 2026 Q3", "1 up · 1 down · 1 ad hoc",
                      "Agreements to watch", "Data health", "1 starting · 0 ending", "2026 Q3 progress"):
            self.assertContains(resp, label)
        self.assertEqual([m["line"].row_id for m in c["movers"]], ["R0003"])
        self.assertNotContains(resp, "Active lines</div>")
        self.assertNotContains(resp, "(first day of the quarter)")
        # the next quarter is a different picture
        c = self.client.get(reverse("master:overview"), {"year": 2026, "q": 4}).context
        self.assertEqual((c["new_lines"], c["increases"], c["decreases"], c["adhoc_count"]), (0, 0, 0, 0))
        # "New rebates" opens Portfolio coverage on the lines starting in the quarter (any status)
        lines = self.client.get(reverse("master:lines"), {"check": "new", "status": "", "year": 2026, "q": 3})
        self.assertEqual([r.line.row_id for r in lines.context["results"]], ["R0003"])
        # countdown to the next quarter, from today
        self.assertEqual(_next_quarter_countdown(date(2026, 11, 27)),
                         {"days": 35, "start": date(2027, 1, 1), "label": "2027 Q1"})
        self.assertEqual(_next_quarter_countdown(date(2026, 3, 31))["days"], 1)
        self.assertContains(resp, 'class="countdown"')

    def test_every_page_uses_year_and_quarter(self):
        for name in ("overview", "lines", "rates", "quarter"):
            resp = self.client.get(reverse(f"master:{name}"), {"year": 2026, "q": 3})
            # one quarter picker, in the header
            self.assertContains(resp, 'name="q"', count=1, msg_prefix=name)
            self.assertContains(resp, 'class="quarter-pick', msg_prefix=name)
            self.assertContains(resp, '<option value="3" selected>Q3 (Jul)', msg_prefix=name)
            self.assertNotContains(resp, 'type="date" name="as_at"', msg_prefix=name)
        resp = self.client.get(reverse("master:rates"), {"year": 2026, "q": 3})
        self.assertEqual(resp.context["as_at"], date(2026, 7, 1))
        # an old-style date link opens the quarter it falls in
        resp = self.client.get(reverse("master:lines"), {"as_at": "2026-08-15"})
        self.assertEqual((resp.context["year"], resp.context["q"], resp.context["as_at"]), (2026, 3, date(2026, 7, 1)))

    def test_quarter_is_picked_once_for_every_page(self):
        cur = current_quarter()
        # first visit: this quarter, with no "This quarter" button
        resp = self.client.get(reverse("master:overview"))
        self.assertEqual((resp.context["year"], resp.context["q"]), cur)
        self.assertNotContains(resp, 'class="qp-now"')
        self.assertNotContains(resp, "Not current quarter")
        # picking a quarter in the header returns to the same page (its filters kept, any old year/q dropped)...
        back = reverse("master:lines") + "?platform=%d" % self.hub.pk
        resp = self.client.post(reverse("master:set_quarter"), {"year": 2025, "q": 2, "next": back})
        self.assertRedirects(resp, back, fetch_redirect_response=False)
        # ...and every page then shows it, with no year / q in the address
        for name in ("overview", "lines", "rates", "quarter"):
            resp = self.client.get(reverse(f"master:{name}"))
            self.assertEqual((resp.context["year"], resp.context["q"]), (2025, 2), name)
            # another year is picked, so the button names the year too
            self.assertContains(resp, f"Back to {cur[0]} Q{cur[1]}</button>", msg_prefix=name)
            self.assertContains(resp, 'head-flag">Not current quarter</span></h1>', msg_prefix=name)
        self.assertEqual(self.client.get(reverse("master:lines")).context["qp"]["next"], reverse("master:lines"))
        # in the same year it just names the quarter
        other_q = 1 if cur[1] != 1 else 2
        resp = self.client.get(reverse("master:overview"), {"year": cur[0], "q": other_q})
        self.assertContains(resp, f"Back to Q{cur[1]}</button>")
        # a link that names a quarter switches to it and it stays
        self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        self.assertEqual(self.client.get(reverse("master:rates")).context["as_at"], date(2026, 7, 1))
        # "This quarter" goes back; an address on another site is not followed
        resp = self.client.post(reverse("master:set_quarter"), {"current": "1", "next": "https://example.com/"})
        self.assertRedirects(resp, reverse("master:overview"), fetch_redirect_response=False)
        self.assertEqual((self.client.get(reverse("master:lines")).context["year"],
                          self.client.get(reverse("master:lines")).context["q"]), cur)

    def test_home_progress_shows_done_and_eye_check(self):
        from .models import TrackerRow
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.hub, fund=self.stif, group=self.evi,
                                  status=TrackerRow.EYE_CHECK, amount=D("120.50"))
        resp = self.client.get(reverse("master:overview"), {"year": 2026, "q": 3})
        c = resp.context
        self.assertEqual((c["t_complete"], c["t_eye"], c["t_pct"]), (0, 1, 0))
        (e,) = c["eye_check"]
        self.assertEqual((e["row"]["platform"], e["row"]["amount"]), (self.hub, D("120.50")))
        self.assertIn(f"platform={self.hub.pk}&fund={self.stif.pk}&group={self.evi.pk}", e["url"])
        self.assertContains(resp, "1 pending eye check")
        self.assertContains(resp, "$120.50")

    def test_lines_clear_filters(self):
        self.assertNotContains(self.client.get(reverse("master:lines")), "Clear filters")
        self.assertContains(self.client.get(reverse("master:lines"), {"platform": self.hub.pk}), "Clear filters")

    def test_coverage_is_one_foldable_section_per_platform(self):
        resp = self.client.get(reverse("master:lines"), {"status": ""})
        secs = resp.context["sections"]
        names = [s["platform"].name for s in secs]
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertEqual(sum(len(s["rows"]) for s in secs), len(resp.context["results"]))
        for s in secs:
            self.assertTrue(all(r.line.platform_id == s["platform"].id for r in s["rows"]))
            self.assertEqual([r.line.fund.code for r in s["rows"]], sorted(r.line.fund.code for r in s["rows"]))
        if len(secs) > 1:
            self.assertFalse(resp.context["open_all"])
            self.assertContains(resp, "Expand all")
        self.assertContains(resp, 'class="plat-sec"', count=len(secs))
        # a filter opens what it finds
        one = self.client.get(reverse("master:lines"), {"platform": self.hub.pk, "status": ""})
        self.assertEqual([s["platform"] for s in one.context["sections"]], [self.hub])
        self.assertTrue(one.context["open_all"])
        self.assertContains(one, 'data-key="%d" open' % self.hub.pk)

    def test_search_keeps_the_chosen_quarter(self):
        # the search box used to share the Quarter dropdown's "q" parameter, which reset the quarter
        resp = self.client.get(reverse("master:lines"), {"year": 2026, "q": 3, "search": "R0001", "status": ""})
        self.assertEqual((resp.context["year"], resp.context["q"]), (2026, 3))
        self.assertEqual([r.line.row_id for r in resp.context["results"]], ["R0001"])
        self.assertContains(resp, 'id="line-R0001"')
        self.assertContains(resp, "<h1>Portfolio coverage")
        self.assertContains(resp, "Rebate Portal")


TMP_MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class RateChangePopupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def post(self, **data):
        base = {"action": "save", "change_id": "", "fund": self.stif.pk, "group": self.evi.pk, "platform": "",
                "effective_from": "2026-10-01", "new_rate_bps": "5", "status": "proposed", "notes": ""}
        base.update(data)
        return self.client.post(reverse("master:rates"), base)

    def test_rate_changes_list_leaves_out_starting_rates(self):
        # no note needed: a first rate with nothing before it and no register record is a starting rate
        g = RebateGroup.objects.create(name="Newco")
        start = RateCardEntry.objects.create(fund=self.stif, group=g, effective_from=date(2025, 1, 1), rate=D("0.0002"))
        rise = RateCardEntry.objects.create(fund=self.stif, group=g, effective_from=date(2026, 8, 1), rate=D("0.0003"))
        other = Fund.objects.create(code="OMF5868AU", name="SIF", short_name="SIF")
        first_via_register = RateCardEntry.objects.create(fund=other, group=g, effective_from=date(2026, 9, 1),
                                                          rate=D("0.0004"))
        RateChange.objects.create(fund=other, group=g, new_rate=D("0.0004"), effective_from=date(2026, 9, 1),
                                  status="loaded", rate_card_entry=first_via_register)
        listed = {(r["group"].name, r["date"]) for r in self.client.get(reverse("master:rates")).context["change_rows"]
                  if r["kind"] == "loaded"}
        self.assertNotIn(("Newco", start.effective_from), listed)
        self.assertIn(("Newco", rise.effective_from), listed)               # replaced an earlier rate
        self.assertIn(("Newco", first_via_register.effective_from), listed)  # a new rebate, through the register
        # each row says what kind of change it is
        moves = {(r["group"].name, r["date"]): r["move"][1] for r in
                 self.client.get(reverse("master:rates")).context["change_rows"]}
        self.assertEqual(moves[("Newco", rise.effective_from)], "↑ Increase")
        self.assertEqual(moves[("Newco", first_via_register.effective_from)], "New rebate")
        from .views import _rate_move
        self.assertEqual(_rate_move(D("0.0004"), D("0.0003"))[1], "↓ Decrease")

    def test_rate_boxes_warn_about_percentages(self):
        page = self.client.get(reverse("master:rates"))
        # every rate box (rate card change, correcting a completed one, ad hoc change) is checked by ratecheck.js
        self.assertContains(page, 'data-rate-check', count=3)
        self.assertContains(page, "master/ratecheck.js")
        # an odd-looking rate still saves when the person confirms it
        self.assertEqual(self.post(new_rate_bps="0.03").status_code, 302)
        self.assertEqual(RateChange.objects.get().new_rate, D("0.0000030"))

    def test_add_proposed_change_fills_old_rate_and_does_not_touch_rate_card(self):
        before = RateCardEntry.objects.count()
        resp = self.post(agreement_file=SimpleUploadedFile("Evidentia amendment.pdf", b"%PDF-1.4 test",
                                                           content_type="application/pdf"))
        self.assertEqual(resp.status_code, 302)
        rc = RateChange.objects.get()
        self.assertEqual((rc.old_rate, rc.new_rate, rc.status), (D("0.0004"), D("0.0005"), "proposed"))
        self.assertTrue(rc.agreement_file.name.startswith("agreements/2026/OMF3725AU_evidentia_"))
        self.assertEqual(RateCardEntry.objects.count(), before)
        page = self.client.get(reverse("master:rates"))
        self.assertContains(page, "Proposed")
        self.assertContains(page, "Evidentia_amendment.pdf")

    def test_closed_and_loaded_adds_rate_card_entry(self):
        self.post()
        rc = RateChange.objects.get()
        resp = self.post(change_id=rc.pk, status="loaded")
        self.assertEqual(resp.status_code, 302)
        rc.refresh_from_db()
        self.assertIsNotNone(rc.rate_card_entry)
        self.assertEqual(rc.rate_card_entry.rate, D("0.0005"))
        self.assertEqual(RateBook().evaluate(self.line, date(2026, 10, 1)).applied_rate, D("0.0005"))
        # loaded changes are locked
        self.post(change_id=rc.pk, new_rate_bps="6")
        rc.refresh_from_db()
        self.assertEqual(rc.new_rate, D("0.0005"))

    def test_platform_specific_old_rate_and_lookup(self):
        self.post(platform=self.nw.pk, new_rate_bps="3")
        self.assertEqual(RateChange.objects.get().old_rate, D("0.0002"))
        r = self.client.get(reverse("master:current_rate"), {"fund": self.stif.pk, "group": self.evi.pk,
                                                             "platform": self.nw.pk, "date": "2026-10-01"}).json()
        self.assertEqual(r["rate_bps"], "2")
        self.assertIn("platform rate", r["label"])
        r = self.client.get(reverse("master:current_rate"), {"fund": self.stif.pk, "group": self.evi.pk,
                                                             "platform": "", "date": "2026-08-01"}).json()
        self.assertEqual(r["rate_bps"], "3")

    def test_validation_reopens_popup(self):
        resp = self.post(new_rate_bps="4")  # same as the current rate
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-open-on-load")
        self.assertContains(resp, "That is the current rate")
        self.assertFalse(RateChange.objects.exists())

    def test_delete_pending_change(self):
        self.post()
        rc = RateChange.objects.get()
        self.post(change_id=rc.pk, action="delete")
        self.assertFalse(RateChange.objects.exists())

    def test_add_several_rows_at_once(self):
        # three rows (one left blank) share the status, notes and agreement file
        resp = self.post(fund=[self.stif.pk, self.stif.pk, ""], group=[self.evi.pk, self.evi.pk, ""],
                         platform=["", self.nw.pk, ""], effective_from=["2026-10-01", "2026-10-01", ""],
                         new_rate_bps=["5", "3", ""], status="loaded", notes="One agreement",
                         agreement_file=SimpleUploadedFile("Evidentia.pdf", b"%PDF-1.4", content_type="application/pdf"))
        self.assertEqual(resp.status_code, 302)
        changes = list(RateChange.objects.order_by("new_rate"))
        self.assertEqual([(c.platform, c.old_rate, c.new_rate) for c in changes],
                         [(self.nw, D("0.0002"), D("0.0003")), (None, D("0.0004"), D("0.0005"))])
        self.assertTrue(all(c.status == "loaded" and c.notes == "One agreement" and c.rate_card_entry for c in changes))
        self.assertEqual(changes[0].agreement_file.name, changes[1].agreement_file.name)   # one stored file
        msgs = [str(m) for m in resp.wsgi_request._messages]
        self.assertIn("Saved 2 rate changes", msgs[0])

    def test_several_rows_save_all_or_nothing(self):
        # row 2 repeats the current rate, row 3 repeats row 1: nothing saves and the rows come back
        resp = self.post(fund=[self.stif.pk] * 3, group=[self.evi.pk] * 3, platform=["", "", ""],
                         effective_from=["2026-10-01", "2026-08-01", "2026-10-01"], new_rate_bps=["5", "3", "6"])
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(RateChange.objects.exists())
        self.assertEqual(len(resp.context["rc_rows"]), 3)
        self.assertContains(resp, "Nothing was saved")
        self.assertContains(resp, "That is the current rate")
        self.assertContains(resp, "Same fund, group, platform and date as row 1")

    def done(self, entry, **data):
        base = {"form_kind": "done", "entry_id": entry.pk, "action": "correct",
                "effective_from": entry.effective_from.isoformat(), "new_rate_bps": "5", "notes": "",
                "revert_status": "executed", "reason": "Typed the wrong rate"}
        base.update(data)
        return self.client.post(reverse("master:rates"), base)

    def history_reason(self, obj):
        return obj.history.first().history_change_reason

    def test_correct_completed_change(self):
        self.post(status="loaded")                       # 4 → 5 bps from 1 Oct 2026, on the rate card
        rc = RateChange.objects.get()
        entry = rc.rate_card_entry
        # completed rows open the window
        self.assertContains(self.client.get(reverse("master:rates")), f'data-open-done="{entry.pk}"')
        resp = self.done(entry, effective_from="2026-11-01", new_rate_bps="6", notes="Fixed")
        self.assertEqual(resp.status_code, 302)
        entry.refresh_from_db(); rc.refresh_from_db()
        self.assertEqual((entry.effective_from, entry.rate, entry.note), (date(2026, 11, 1), D("0.0006"), "Fixed"))
        self.assertEqual((rc.effective_from, rc.new_rate, rc.old_rate, rc.notes, rc.status),
                         (date(2026, 11, 1), D("0.0006"), D("0.0004"), "Fixed", "loaded"))
        self.assertEqual(self.history_reason(entry), "Corrected on the Rates tab: Typed the wrong rate")
        self.assertEqual(self.history_reason(rc), "Corrected on the Rates tab: Typed the wrong rate")
        self.assertEqual(RateBook().evaluate(self.line, date(2026, 10, 15)).applied_rate, D("0.0004"))
        self.assertEqual(RateBook().evaluate(self.line, date(2026, 11, 15)).applied_rate, D("0.0006"))

    def test_correct_needs_a_reason_and_a_real_change(self):
        self.post(status="loaded")
        entry = RateChange.objects.get().rate_card_entry
        resp = self.done(entry, new_rate_bps="6", reason="")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "goes into History")
        resp = self.done(entry, new_rate_bps="5")        # same as it is
        self.assertContains(resp, "Nothing has changed")
        resp = self.done(entry, new_rate_bps="4")        # same as the rate before: that's undoing it, not correcting
        self.assertContains(resp, "move it back to in progress")
        entry.refresh_from_db()
        self.assertEqual(entry.rate, D("0.0005"))

    def test_move_completed_change_back_to_in_progress(self):
        self.post(status="loaded")
        rc = RateChange.objects.get()
        entry = rc.rate_card_entry
        resp = self.done(entry, action="revert", reason="Agreement not signed yet")
        self.assertEqual(resp.status_code, 302)
        rc.refresh_from_db()
        self.assertEqual((rc.status, rc.rate_card_entry), ("executed", None))
        self.assertFalse(RateCardEntry.objects.filter(pk=entry.pk).exists())
        self.assertEqual(self.history_reason(rc), "Moved back to Agreement executed: Agreement not signed yet")
        self.assertIn("Agreement not signed yet",
                      RateCardEntry.history.filter(id=entry.pk).first().history_change_reason)
        self.assertEqual(RateBook().evaluate(self.line, date(2026, 10, 15)).applied_rate, D("0.0004"))
        # it is in progress again: it can be updated and completed again
        self.post(change_id=rc.pk, status="loaded")
        rc.refresh_from_db()
        self.assertEqual(rc.rate_card_entry.rate, D("0.0005"))

    def test_move_back_a_rate_from_before_the_register(self):
        entry = RateCardEntry.objects.get(group=self.evi, platform=None, effective_from=date(2026, 8, 1))
        self.done(entry, action="revert", revert_status="proposed", reason="Never agreed")
        rc = RateChange.objects.get()
        self.assertEqual((rc.status, rc.old_rate, rc.new_rate, rc.effective_from),
                         ("proposed", D("0.0003"), D("0.0004"), date(2026, 8, 1)))
        self.assertFalse(RateCardEntry.objects.filter(pk=entry.pk).exists())

    def test_tracker_progress_needs_a_tick(self):
        from .models import TrackerRow
        self.post(status="loaded")
        entry = RateChange.objects.get().rate_card_entry
        TrackerRow.objects.create(year=2026, quarter=4, platform=self.hub, fund=self.stif, group=self.evi,
                                  status="complete", amount=D("100"))
        TrackerRow.objects.create(year=2026, quarter=2, platform=self.hub, fund=self.stif, group=self.evi,
                                  status="complete")   # before the change: not affected
        impact = self.client.get(reverse("master:rate_change_impact"), {"entry": entry.pk}).json()["impact"]
        self.assertEqual(len(impact), 1)
        self.assertIn("2026 Q4: 1 Tracker row with progress (1 complete), $100.00 entered", impact[0])
        resp = self.done(entry, new_rate_bps="6")
        self.assertContains(resp, "tick to confirm")
        entry.refresh_from_db()
        self.assertEqual(entry.rate, D("0.0005"))
        self.assertEqual(self.done(entry, new_rate_bps="6", confirm_tracker="on").status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.rate, D("0.0006"))

    def test_update_uses_one_row(self):
        self.post()
        rc = RateChange.objects.get()
        self.post(change_id=rc.pk, fund=[self.stif.pk, self.stif.pk], group=[self.evi.pk, self.evi.pk],
                  platform=["", ""], effective_from=["2026-10-01", "2026-11-01"], new_rate_bps=["6", "7"])
        self.assertEqual(RateChange.objects.get().new_rate, D("0.0006"))


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class AdhocChangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)
        cls.line2 = RebateLine.objects.create(row_id="R0003", fund=cls.stif, platform=cls.hub, group=cls.evi,
                                              start_date=date(2025, 1, 1))

    def post(self, **data):
        base = {"form_kind": "adhoc", "fund": self.stif.pk, "group": self.evi.pk, "platform": self.hub.pk,
                "year": 2026, "quarter": 4, "rate_bps": "6", "lines": [self.line.pk], "reason": "One-off"}
        base.update(data)
        return self.client.post(reverse("master:rates"), base)

    def test_only_applies_for_the_quarter_and_leaves_rate_card_alone(self):
        cards = RateCardEntry.objects.count()
        resp = self.post()
        self.assertEqual(resp.status_code, 302)
        ac = AdhocChange.objects.get()
        self.assertEqual((ac.period, ac.rate, ac.overrides.count()), ("2026 Q4", D("0.0006"), 1))
        book = RateBook()
        self.assertEqual(book.evaluate(self.line, date(2026, 9, 30)).applied_rate, D("0.0004"))   # before
        self.assertEqual(book.evaluate(self.line, date(2026, 11, 1)).applied_rate, D("0.0006"))   # in the quarter
        self.assertEqual(book.evaluate(self.line, date(2027, 1, 1)).applied_rate, D("0.0004"))    # after
        self.assertEqual(book.evaluate(self.line2, date(2026, 11, 1)).applied_rate, D("0.0004"))  # line not ticked
        self.assertEqual(RateCardEntry.objects.count(), cards)
        # it is listed with the rate card changes in the one "Rate changes" list
        self.assertTrue(resp["Location"].endswith("#changes"))
        page = self.client.get(reverse("master:rates"), {"year": 2026, "q": 4})
        row = [r for r in page.context["change_rows"] if r["type"] == "adhoc"]
        self.assertEqual([(r["status"], r["status_code"], r["new"], r["old"]) for r in row],
                         [("2026 Q4 only", "current", D("0.0006"), D("0.0004"))])
        self.assertEqual(page.context["n_adhoc"], 1)
        self.assertContains(page, "1 line</a>")
        # removing it puts the quarter back to normal
        self.client.post(reverse("master:rates"), {"form_kind": "adhoc", "action": "delete_adhoc", "adhoc_id": ac.pk})
        self.assertFalse(RateOverride.objects.exists())

    def test_ongoing_override_comes_back_after_the_quarter(self):
        RateOverride.objects.create(line=self.line, effective_from=date(2024, 1, 1), rate=D("0.0010"))
        self.post()
        book = RateBook()
        self.assertEqual(book.evaluate(self.line, date(2026, 11, 1)).applied_rate, D("0.0006"))
        self.assertEqual(book.evaluate(self.line, date(2027, 1, 1)).applied_rate, D("0.0010"))
        self.assertEqual(book.segments(self.line, date(2026, 10, 1), date(2027, 3, 31)),
                         [(date(2026, 10, 1), date(2026, 12, 31), D("0.0006")),
                          (date(2027, 1, 1), date(2027, 3, 31), D("0.0010"))])

    def test_validation(self):
        self.post()
        resp = self.post()  # same line, same quarter again
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Already has an ad hoc change for 2026 Q4")
        resp = self.post(lines=[self.nw_line.pk])  # Netwealth line, Hub chosen
        self.assertContains(resp, "don&#x27;t match")
        resp = self.post(lines=[])
        self.assertContains(resp, "Tick at least one line")
        self.assertEqual(AdhocChange.objects.count(), 1)

    def test_lines_lookup(self):
        self.post()
        r = self.client.get(reverse("master:adhoc_lines"), {"fund": self.stif.pk, "group": self.evi.pk,
                                                            "platform": self.hub.pk, "year": 2026, "quarter": 4}).json()
        self.assertEqual([(l["row_id"], l["taken"]) for l in r["lines"]], [("R0001", True), ("R0003", False)])
        self.assertEqual(r["lines"][1]["rate_bps"], "4")


class AddMappingFromChecksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)
        from .models import CodeMapping
        cls.koda = RebateGroup.objects.create(name="Koda")
        RateCardEntry.objects.create(fund=cls.stif, group=cls.koda, effective_from=date(2020, 1, 1), rate=D("0.0003"))
        # each platform needs a code table for the check to apply
        CodeMapping.objects.create(platform=cls.hub, code="XXX001", group=cls.evi)
        CodeMapping.objects.create(platform=cls.nw, code="OTHER", group=cls.evi)
        cls.hub_line = RebateLine.objects.create(row_id="R0010", fund=cls.stif, platform=cls.hub, group=cls.evi,
                                                 portfolio_code="CHR001", managed_portfolio="Rosemont Moderate")
        cls.nw_a = RebateLine.objects.create(row_id="R0011", fund=cls.stif, platform=cls.nw, group=cls.koda,
                                             portfolio_code="ALLINV-OMF3725AU")
        cls.nw_b = RebateLine.objects.create(row_id="R0012", fund=cls.stif, platform=cls.nw, group=cls.koda,
                                             portfolio_code="ALLINV-OMF5868AU")

    def section(self):
        resp = self.client.get(reverse("master:overview"))
        return next(s for s in resp.context["sections"] if s["title"] == "Portfolio codes with no code mapping")

    def test_rows_show_what_will_be_added(self):
        s = self.section()
        self.assertEqual([r[-1] for r in s["rows"]], ["CHR001 → Evidentia", "ALLINV → Koda", "ALLINV → Koda"])
        self.assertContains(self.client.get(reverse("master:overview")), ">Add all</button>")

    def test_go_to_line_buttons(self):
        s = self.section()
        self.assertEqual([[label for label, _ in row] for row in s["links"]], [["Go to line"]] * 3)
        resp = self.client.get(reverse("master:overview"), {"year": 2026, "q": 3})
        self.assertContains(resp, "/lines/?search=R0010&amp;status=&amp;year=2026&amp;q=3#line-R0010")
        # every section with rows has a button on every row
        for sec in resp.context["sections"]:
            if sec["rows"]:
                self.assertEqual(len(sec["links"]), len(sec["rows"]), sec["title"])
                self.assertTrue(all(sec["links"]), sec["title"])

    def test_rate_card_entry_with_no_lines_buttons(self):
        orphan = RebateGroup.objects.create(name="Lonsec")
        e = RateCardEntry.objects.create(fund=self.stif, group=orphan, effective_from=date(2020, 1, 1), rate=D("0.0003"))
        resp = self.client.get(reverse("master:overview"))
        # listed on Home under Agreements to watch, not as a data check
        self.assertFalse(any(x["title"] == "Rate card entries with no lines" for x in resp.context["sections"]))
        n, = [x for x in resp.context["no_lines"] if x["item"].group == orphan]
        self.assertIn(reverse("master:add_lines") + f"?fund={self.stif.pk}&group={orphan.pk}&next=", n["add_url"])
        self.assertContains(resp, n["url"])
        # its rate card page lists the rate
        self.assertContains(self.client.get(n["url"]), "Lonsec")
        self.assertIn(e.pk, [x["id"] for x in self.client.get(reverse("master:rates")).context["card_history"][f"{orphan.pk}-{self.stif.pk}"]])
        # a wrong entry can be taken off the rate card from there; the history keeps it
        resp = self.client.post(reverse("master:rates"), {"form_kind": "card", "entry_id": e.pk}, follow=True)
        self.assertContains(resp, "Removed from the rate card: Lonsec STIF 3 bps from 01/01/2020.")
        self.assertFalse(RateCardEntry.objects.filter(pk=e.pk).exists())
        self.assertEqual(RateCardEntry.history.filter(id=e.pk).latest("history_date").history_change_reason,
                         "Removed from the rate card on the Rates tab")
        # Add lines opens with the fund and group already filled in on the first row
        form = self.client.get(n["add_url"]).context["formset"].forms[0]
        self.assertEqual((str(form.initial["fund"]), str(form.initial["group"])), (str(self.stif.pk), str(orphan.pk)))

    def test_add_one_and_add_all(self):
        from .models import CodeMapping
        resp = self.client.post(reverse("master:overview"), {"action": "add_mapping", "line_id": [self.hub_line.pk]})
        self.assertEqual(resp.status_code, 302)
        m = CodeMapping.objects.get(platform=self.hub, code="CHR001")
        self.assertEqual((m.group, m.line), (self.evi, self.hub_line))
        self.assertEqual(len(self.section()["rows"]), 2)
        # add all: the two Netwealth lines share dealer code ALLINV -> one mapping
        self.client.post(reverse("master:overview"), {"action": "add_mapping", "line_id": [self.nw_a.pk, self.nw_b.pk]})
        m = CodeMapping.objects.get(platform=self.nw, code="ALLINV")
        self.assertEqual((m.group, m.line), (self.koda, None))
        self.assertEqual(self.section()["rows"], [])

    def test_does_not_overwrite_a_different_mapping(self):
        from .models import CodeMapping
        CodeMapping.objects.create(platform=self.nw, code="ALLINV", group=self.evi)
        resp = self.client.post(reverse("master:overview"), {"action": "add_mapping", "line_id": [self.nw_a.pk]},
                                follow=True)
        self.assertContains(resp, "already mapped to Evidentia")
        self.assertEqual(CodeMapping.objects.get(platform=self.nw, code="ALLINV").group, self.evi)


class DuplicateRateCheckLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def test_show_entries_link_lists_the_duplicates(self):
        e = RateCardEntry.objects.filter(platform__isnull=True).first()
        RateCardEntry.objects.bulk_create([RateCardEntry(fund=e.fund, group=e.group, effective_from=e.effective_from,
                                                         rate=D("0.0009"), item=e.item)])  # bypasses the duplicate validation
        resp = self.client.get(reverse("master:overview"))
        sec = next(x for x in resp.context["sections"] if x["title"] == "Duplicate rate card entries")
        (label, url), = sec["links"][0]
        self.assertEqual(label, "Show rates")
        self.assertTrue(url.endswith(f"#rate-card-{e.group_id}-{e.fund_id}"))
        page = self.client.get(url)
        history = page.context["card_history"][f"{e.group_id}-{e.fund_id}"]
        self.assertEqual({x["rate"] for x in history if x["from"] == f"{e.effective_from:%d/%m/%Y}"
                          and x["platform"] == "All platforms"}, {"3", "9"})


class DirectClientTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)
        from .models import DirectClient
        cls.direct = Platform.objects.create(name="Direct_clients")
        cls.apex = DirectClient.objects.create(group=cls.evi, investor_name="Apex Fund Services",
                                               investor_number="U0013199817", bank_details="BSB 062-000",
                                               contact_emails="a@apex.com")
        cls.client_line = RebateLine.objects.create(row_id="R0900", fund=cls.stif, platform=cls.direct,
                                                    group=cls.evi, direct_client=cls.apex)

    def test_list_puts_group_first_and_links_the_lines(self):
        resp = self.client.get("/admin/master/directclient/")
        self.assertEqual(list(resp.context["cl"].result_list), [self.apex])
        heads = [h["text"] for h in resp.context["result_headers"]][1:]   # after the tick box
        self.assertEqual([h.lower() for h in heads[:3]], ["rebate group", "investor name", "investor number"])
        self.assertContains(resp, f'/admin/master/rebateline/{self.client_line.pk}/change/">R0900</a>')
        self.assertContains(self.client.get("/admin/"), "/admin/master/directclient/")

    def test_add_and_edit_keep_history(self):
        from .models import DirectClient
        data = {"group": self.evi.pk, "investor_name": "Generation Life", "investor_number": "U0014281215",
                "bank_details": "BSB 083-817", "contact_emails": "x@genlife.com", "notes": "",
                "lines-TOTAL_FORMS": "0", "lines-INITIAL_FORMS": "0"}
        resp = self.client.post("/admin/master/directclient/add/", data)
        self.assertEqual(resp.status_code, 302)
        c = DirectClient.objects.get(investor_name="Generation Life")
        self.assertEqual(self.evi.direct_clients.count(), 2)   # a group can have several direct clients
        self.client.post(f"/admin/master/directclient/{c.pk}/change/", {**data, "bank_details": "BSB 222-222"})
        self.assertEqual(c.history.count(), 2)
        self.assertEqual(c.history.latest().bank_details, "BSB 222-222")
        self.assertEqual(self.client.get(f"/admin/master/directclient/{c.pk}/history/").status_code, 200)

    def test_client_page_lists_its_master_lines(self):
        resp = self.client.get(f"/admin/master/directclient/{self.apex.pk}/change/")
        self.assertContains(resp, "Master lines paid to this client")
        self.assertContains(resp, "R0900")

    def test_lines_link_to_a_direct_client_not_bank_details(self):
        resp = self.client.get(f"/admin/master/rebateline/{self.client_line.pk}/change/")
        self.assertContains(resp, 'name="direct_client"')
        self.assertNotContains(resp, 'name="payment_details"')
        self.assertNotContains(resp, 'name="contact_emails"')

    def test_platform_contact_and_plain_groups(self):
        resp = self.client.get(f"/admin/master/platform/{self.hub.pk}/change/")
        self.assertContains(resp, "Platform contact")
        self.assertNotContains(resp, "When data usually arrives")
        group_form = self.client.get(f"/admin/master/rebategroup/{self.evi.pk}/change/")
        self.assertNotContains(group_form, "Contact emails")
        self.assertNotContains(group_form, "Payment details")


class DealerGroupCleaningTests(TestCase):
    def test_clean_dealer_group(self):
        from .dealer import add_details_to_note, clean_dealer_group, details_note, needs_cleaning
        cases = {
            "Koda Capital Pty Ltd ABN 65 166 491 961": "Koda Capital Pty Ltd",
            "Genium Investment Partners Pty Ltd (ABN 13 165 099 785)": "Genium Investment Partners Pty Ltd",
            "Ironbark Managed Portfolios 5\nARSN 639 337 778": "Ironbark Managed Portfolios 5",
            "Evidentia\nGroup Pty\nLtd (ABN\n39 626 048\n520)": "Evidentia Group Pty Ltd",
            "Link Wealth Group Pty Ltd\nABN: 98 157 712 055\nACN: 157 712 055": "Link Wealth Group Pty Ltd",
            # licensee first: the adviser firm is kept
            "Evidentia Group Pty Ltd\nABN 39 626 048 520 AFSL 511802\nHalpin Wealth Partners Pty Ltd ABN 72 633 241 068 AFSL 517210":
                "Halpin Wealth Partners Pty Ltd",
            "Navegar Managed Portfolios\n(Asset consultant – Evidentia)": "Navegar Managed Portfolios",
            "Plain Name Pty Ltd": "Plain Name Pty Ltd",
            "": "",
        }
        for raw, want in cases.items():
            self.assertEqual(clean_dealer_group(raw), want, raw)
        self.assertFalse(needs_cleaning("Plain Name Pty Ltd"))
        from .dealer import is_placeholder
        self.assertTrue(is_placeholder(" Managed  portfolio "))
        self.assertFalse(is_placeholder("Ironbark Managed Portfolios 5"))
        self.assertEqual(details_note("Koda Capital Pty Ltd\nABN 65 166 491 961"),
                         "Dealer group details: Koda Capital Pty Ltd / ABN 65 166 491 961")
        note = add_details_to_note("Existing note", "Koda Capital Pty Ltd ABN 65 166 491 961")
        self.assertEqual(note, "Existing note\nDealer group details: Koda Capital Pty Ltd ABN 65 166 491 961")
        self.assertEqual(add_details_to_note(note, "Koda Capital Pty Ltd ABN 65 166 491 961"), note)  # not twice

    def test_search_finds_an_abn_in_the_note(self):
        RateEngineTests.setUpTestData.__func__(self.__class__)
        RebateLine.objects.filter(row_id="R0001").update(
            dealer_group="Koda Capital Pty Ltd", note="Dealer group details: Koda Capital Pty Ltd ABN 65 166 491 961")
        page = self.client.get(reverse("master:lines") + "?search=65+166+491&status=")
        self.assertEqual([r.line.row_id for r in page.context["results"]], ["R0001"])

    def test_master_data_columns(self):
        RateEngineTests.setUpTestData.__func__(self.__class__)
        page = self.client.get(reverse("master:lines"))
        self.assertContains(page, "<th class=\"num\">Rate (bps)</th>", html=False)
        for gone in ("Card bps", "<th>Check</th>", "<th class=\"num\">Override</th>"):
            self.assertNotContains(page, gone)



class QuarterTrackerTests(TestCase):
    """Tracker rows: status, progress and note per quarter, pop-up, filters, Excel."""

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def key(self, **extra):
        return {"year": 2026, "q": 3, "platform": self.hub.pk, "fund": self.stif.pk, "group": self.evi.pk, **extra}

    def post(self, **data):
        return self.client.post(reverse("master:quarter_row"), self.key(**data))

    def test_page_lists_every_combination_with_status_and_platform_link(self):
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=3")
        self.assertEqual(len(page.context["rows"]), 2)   # Hub and Netwealth, STIF, Evidentia
        # 2 rows' dropdowns, the status box and its tooltip, the Status filter
        self.assertContains(page, "Not yet start", count=5)
        # four status boxes, no "All rows" box; a selected box clicks back to every status
        self.assertNotContains(page, "All rows")
        self.assertContains(page, 'href="?year=2026&amp;q=3&amp;status=not_started"')
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=3&status=not_started")
        self.assertContains(page, '<a class="kpi on" href="?year=2026&amp;q=3"\n     title="Show every status">')
        self.assertContains(page, f'?platform={self.hub.pk}&amp;year=2026&amp;q=3')
        self.assertNotContains(page, "<th>Note</th>")
        self.assertEqual([c for c, _, n in page.context["status_counts"] if n], ["not_started"])

    def test_status_progress_and_note(self):
        from .models import TrackerRow
        r = self.post(action="status", status="in_progress").json()
        self.assertEqual((r["status"], r["label"], r["has_note"]), ("in_progress", "In progress", False))
        r = self.post(action="progress", text="Data received").json()
        self.assertTrue(r["has_note"])
        self.assertIn("Data received", r["html"])
        self.post(action="note", note="Ask about August")
        t = TrackerRow.objects.get()
        self.assertEqual((t.year, t.quarter, t.status, t.note), (2026, 3, "in_progress", "Ask about August"))
        self.assertEqual(t.progress.get().created_by, "demo")
        self.assertEqual(t.history.count(), 3)   # created, status set, note saved
        # the quarter comes from the request, not today's date
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=3")
        hub = next(x for x in page.context["rows"] if x["platform"] == self.hub)
        self.assertEqual((hub["status"], hub["has_note"]), ("in_progress", True))
        # another quarter starts fresh
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=4")
        self.assertTrue(all(x["status"] == "not_started" for x in page.context["rows"]))
        self.assertEqual(self.post(action="status", status="bogus").status_code, 400)

    def test_popup_shows_flags_lines_and_rates(self):
        html = self.client.get(reverse("master:quarter_row"), self.key()).content.decode()
        self.assertIn("2026 Q3", html)
        self.assertIn("Rate change in quarter: 3 bps → 4 bps from 01/08", html)
        self.assertIn("3 bps → 4 bps from 01/08", html)
        self.assertIn("#line-R0001", html)
        self.assertEqual(self.client.get(reverse("master:quarter_row"), self.key(group=999)).status_code, 404)

    def test_amount(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from .models import TrackerRow
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=3")
        self.assertContains(page, "Amount ($)")
        self.assertContains(page, 'class="amount-input"', count=2)
        # ⚑ / ✎ sit in their own column at the end, explained on its heading; no footnote under the table
        self.assertContains(page, '<td class="marks">', count=2)
        self.assertContains(page, 'class="row-flag" title="Worth checking: Rate change in quarter')
        self.assertContains(page, '>Notes</span></th></tr></thead>')
        self.assertNotContains(page, 'class="sub legend"')
        # the line count is in the pop-up, not a column
        self.assertNotContains(page, '<th class="num">Lines</th>')
        self.assertContains(self.client.get(reverse("master:quarter_row"), self.key()), "Master lines")
        self.assertContains(page, '<span class="big" id="amount-total">$0.00</span>')
        r = self.post(action="amount", amount="$12,937.6")
        self.assertEqual(r.json()["amount"], "12,937.60")
        t = TrackerRow.objects.get()
        self.assertEqual(t.amount, D("12937.60"))
        self.assertEqual(t.history.first().history_change_reason, "Amount: $12,937.60")
        page = self.client.get(reverse("master:quarter") + "?year=2026&q=3")
        self.assertContains(page, 'value="12,937.60"')
        # the headline total follows the filters
        self.assertContains(page, '<span class="big" id="amount-total">$12,937.60</span>')
        self.assertContains(page, '<span id="amount-rows">1</span> of 2 rows shown have an amount')
        page = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3, "platform": self.nw.pk})
        self.assertContains(page, '<span class="big" id="amount-total">$0.00</span>')
        # not a number: nothing changes and the message says why
        r = self.post(action="amount", amount="abc")
        self.assertEqual(r.status_code, 400)
        self.assertIn("isn't an amount", r.json()["error"])
        self.assertEqual(TrackerRow.objects.get().amount, D("12937.60"))
        # blank clears it
        self.assertEqual(self.post(action="amount", amount=" ").json()["amount"], "")
        self.assertIsNone(TrackerRow.objects.get().amount)

    def test_amounts_moved_out_of_notes(self):
        import importlib
        split = importlib.import_module("master.migrations.0025_tracker_amount_from_notes").split_note
        self.assertEqual(split("Paid on 5/11\nQ3 tracker: rebate amount $1,406.95"), ("Paid on 5/11", D("1406.95")))
        self.assertEqual(split("Q3 tracker: rebate amount $0.00; 793 rate mismatches"),
                         ("Q3 tracker: 793 rate mismatches", D("0.00")))
        self.assertEqual(split("Just a note"), ("Just a note", None))

    def test_edit_and_delete_progress(self):
        from .models import ProgressNote
        self.post(action="progress", text="Data recieved")
        p = ProgressNote.objects.get()
        r = self.post(action="progress_edit", id=p.pk, text="Data received").json()
        p.refresh_from_db()
        self.assertEqual(p.text, "Data received")
        self.assertIsNotNone(p.edited_at)
        self.assertIn("edited", r["html"])
        # another quarter's row can't touch it
        self.assertEqual(self.post(action="progress_delete", id=p.pk, q=4).status_code, 404)
        r = self.post(action="progress_delete", id=p.pk).json()
        self.assertFalse(ProgressNote.objects.exists())
        self.assertFalse(r["has_note"])

    def test_filters_and_rename(self):
        url = reverse("master:quarter")
        self.assertEqual(url, "/tracker/")
        self.assertRedirects(self.client.get("/quarter/?year=2026&q=3"), "/tracker/?year=2026&q=3")
        page = self.client.get(url + "?year=2026&q=3")
        # the quarter is in the header; the title only flags a quarter that isn't the current one
        self.assertContains(page, '<h1>Tracker<span class="pill warn head-flag">Not current quarter</span></h1>', html=True)
        self.assertNotContains(page, "Quarter set-up")
        # as on the rate card: each platform's name once, on its first row
        rows_ = page.context["rows"]
        self.assertEqual([r["first_of_platform"] for r in rows_],
                         [i == 0 or rows_[i - 1]["platform"] != r["platform"] for i, r in enumerate(rows_)])
        self.assertEqual(page.content.decode().count('class="plat-name"'), len({r["platform"] for r in rows_}))
        rows = lambda **p: [r["platform"].name for r in self.client.get(url, {"year": 2026, "q": 3, **p}).context["rows"]]
        self.assertEqual(rows(platform=self.nw.pk), ["Netwealth"])
        self.assertEqual(rows(search="R0001"), ["Hub"])           # finds a row by one of its lines
        self.assertEqual(rows(fund=self.stif.pk, group=self.evi.pk), ["Hub", "Netwealth"])
        self.post(action="status", status="complete")
        self.assertEqual(rows(status="complete"), ["Hub"])
        page = self.client.get(url, {"year": 2026, "q": 3, "status": "complete"})
        self.assertEqual(dict((c, n) for c, _, n in page.context["status_counts"])["not_started"], 1)  # boxes ignore status
        self.assertContains(page, "Clear filters")
        # the count at the right of the filter bar: rows shown, of all rows in the quarter
        self.assertContains(page, '1 of 2 rows')
        self.assertContains(self.client.get(url, {"year": 2026, "q": 3}), '>2 rows<')


class DashboardImportTests(TestCase):
    """Import on the Tracker (reads the workbook's Dashboard sheet): checks, the review, and what's saved (status, amount, Progress entry)."""

    HEAD = ["Fund", "APIR code", "Quarter end", "Platform", "Group", "Rebate rate (%)", "Rate mismatches", "Status",
            "Rebate Amount ", "Note"]

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})     # pick 2026 Q3

    def book(self, rows, head=None, sheet="Dashboard", name="Rebate Tracker Q3 2026.xlsx"):
        from io import BytesIO
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = sheet
        ws.append(head or self.HEAD)
        for r in rows:
            ws.append(r)
        buf = BytesIO()
        wb.save(buf)
        return SimpleUploadedFile(name, buf.getvalue())

    def upload(self, rows, **kw):
        return self.client.post(reverse("master:import_dashboard"), {"file": self.book(rows, **kw)})

    def row(self, platform="Hub", status="Completed", amount=1234.5, note="", rate=0.0004, group="Evidentia",
            end=date(2026, 9, 30), mismatches="N/A"):
        return ["STIF", "OMF3725AU", end, platform, group, rate, mismatches, status, amount, note]

    def review(self):
        return self.client.get(reverse("master:import_dashboard")).context["rep"]

    def test_review_then_import_writes_status_amount_and_progress(self):
        from .models import TrackerRow
        resp = self.upload([self.row(note="Account paid on 12/11"),
                            self.row("Netwealth", "WIP", None, rate=0.0009, mismatches=3),
                            self.row("Nowhere"), self.row(end=date(2026, 6, 30))])
        self.assertRedirects(resp, reverse("master:import_dashboard"))
        page = self.client.get(reverse("master:import_dashboard"))
        rep = page.context["rep"]
        self.assertEqual((rep["read"], len(rep["changes"]), rep["unchanged"]), (2, 2, 0))
        self.assertEqual([p["msg"][:20] for p in rep["problems"]], ['Platform "Nowhere" i'])
        self.assertIn("Rows for 2026 Q2 were left out", rep["warnings"][0])
        self.assertContains(page, 'value="Account paid on 12/11"')
        self.assertContains(page, "Workbook rate 9 bps")
        self.assertContains(page, "3 rate mismatches on the platform tab")
        self.assertContains(page, "Import 2 rows")
        self.assertFalse(TrackerRow.objects.exists())          # nothing saved before the user confirms
        self.assertContains(page, "\" required placeholder", count=2)   # a note on every row
        self.assertNotContains(page, 'name="take"')            # no unticking: the whole Dashboard goes in
        hub, nw = rep["changes"]
        # a blank note stops the import; the notes typed are kept
        resp = self.client.post(reverse("master:import_dashboard"), {
            "action": "apply", "note-" + hub["key"]: "Paid on 12/11", "note-" + nw["key"]: "  "})
        self.assertRedirects(resp, reverse("master:import_dashboard"), fetch_redirect_response=False)
        self.assertIn("Write a Progress note for every row – 1 row has none", str(list(resp.wsgi_request._messages)))
        self.assertFalse(TrackerRow.objects.exists())
        page = self.client.get(reverse("master:import_dashboard"))
        self.assertContains(page, 'value="Paid on 12/11"')
        self.assertContains(page, 'class="missing"', count=1)
        resp = self.client.post(reverse("master:import_dashboard"), {
            "action": "apply", "note-" + hub["key"]: "Paid on 12/11", "note-" + nw["key"]: "Platform tab half done"})
        self.assertRedirects(resp, reverse("master:quarter") + "?year=2026&q=3", fetch_redirect_response=False)
        t = TrackerRow.objects.get(platform=self.hub)
        self.assertEqual((t.status, t.amount), (TrackerRow.COMPLETE, D("1234.50")))
        self.assertEqual(t.progress.get().text,
                         "Imported data - Not yet start -> Completed, no amount -> $1,234.50\nNote: Paid on 12/11")
        self.assertEqual(t.history.first().history_change_reason, "Imported data (Rebate Tracker Q3 2026.xlsx)")
        t = TrackerRow.objects.get(platform=self.nw)
        self.assertEqual((t.status, t.amount), (TrackerRow.IN_PROGRESS, None))
        self.assertEqual(t.progress.get().text,
                         "Imported data - Not yet start -> In progress\nNote: Platform tab half done")
        self.assertIsNone(self.client.session.get("dashboard_import"))
        # the same file again changes nothing; a new amount is just the amount
        self.upload([self.row(), self.row("Netwealth", "WIP", None)])
        rep = self.review()
        self.assertEqual((len(rep["changes"]), rep["unchanged"]), (0, 2))
        self.upload([self.row(amount=1300), self.row("Netwealth", "WIP", None)])
        (c,) = self.review()["changes"]
        self.client.post(reverse("master:import_dashboard"), {"action": "apply", "note-" + c["key"]: "Adjusted"})
        self.assertEqual(TrackerRow.objects.get(platform=self.hub).progress.first().text,
                         "Imported data - $1,234.50 -> $1,300.00\nNote: Adjusted")

    def test_every_change_is_imported_and_cancel_changes_nothing(self):
        from .models import TrackerRow
        self.upload([self.row(), self.row("Netwealth", "N/A", 0)])
        hub, nw = self.review()["changes"]
        self.assertEqual(nw["new_label"], "N/A")
        self.client.post(reverse("master:import_dashboard"), {"action": "cancel"})
        self.assertFalse(TrackerRow.objects.exists())
        self.assertRedirects(self.client.get(reverse("master:import_dashboard")), reverse("master:quarter"),
                             fetch_redirect_response=False)
        self.upload([self.row(), self.row("Netwealth", "N/A", 0)])
        hub, nw = self.review()["changes"]
        self.client.post(reverse("master:import_dashboard"), {      # an old "take" list is ignored
            "action": "apply", "take": [nw["key"]], "note-" + hub["key"]: "Paid", "note-" + nw["key"]: "No holdings"})
        self.assertEqual(sorted(TrackerRow.objects.values_list("platform__name", "status", "amount")),
                         [("Hub", TrackerRow.COMPLETE, D("1234.50")), ("Netwealth", TrackerRow.NA, None)])     # 0 is no amount

    def test_a_zero_amount_is_no_amount(self):
        from .models import TrackerRow
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.nw, fund=self.stif, group=self.evi,
                                  amount=D("500.00"))
        self.upload([self.row(amount=0), self.row("Netwealth", "N/A", "0.00")])
        hub, nw = self.review()["changes"]
        self.assertEqual((hub["old_amount"], hub["new_amount"]), (None, None))      # not $0.00
        self.assertEqual((nw["new_amount"], nw["amount_kept"]), ("500.00", True))   # the Tracker's amount is kept
        self.client.post(reverse("master:import_dashboard"), {
            "action": "apply", "note-" + hub["key"]: "Done", "note-" + nw["key"]: "No holdings"})
        self.assertIsNone(TrackerRow.objects.get(platform=self.hub).amount)
        self.assertEqual(TrackerRow.objects.get(platform=self.hub).progress.get().text,
                         "Imported data - Not yet start -> Completed" + chr(10) + "Note: Done")

    def test_tracker_rows_not_on_the_dashboard_become_na(self):
        from .models import TrackerRow
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.nw, fund=self.stif, group=self.evi,
                                  status=TrackerRow.IN_PROGRESS, amount=D("12.00"))
        self.upload([self.row()])                             # Netwealth isn't on the Dashboard
        page = self.client.get(reverse("master:import_dashboard"))
        rep = page.context["rep"]
        hub, nw = rep["changes"]
        self.assertEqual((nw["platform"], nw["old_label"], nw["new_label"], nw["not_on_dashboard"], nw["note"]),
                         ("Netwealth", "In progress", "N/A", True, ""))
        self.assertEqual(rep["n_not_on"], 1)
        self.assertContains(page, "1 not on the Dashboard")
        self.client.post(reverse("master:import_dashboard"), {
            "action": "apply", "note-" + hub["key"]: "Paid", "note-" + nw["key"]: "No holdings on the statement"})
        t = TrackerRow.objects.get(platform=self.nw)
        self.assertEqual((t.status, t.amount), (TrackerRow.NA, D("12.00")))
        self.assertEqual(t.progress.get().text,
                         "Imported data - In progress -> N/A" + chr(10) + "Note: No holdings on the statement")
        # imported again: already N/A, so nothing to change
        self.upload([self.row()])
        self.assertEqual(self.review()["changes"], [])

    def test_rows_not_imported_fold_away_above_the_changes(self):
        self.upload([self.row(), self.row("Netwealth"), self.row("Nowhere")])
        page = self.client.get(reverse("master:import_dashboard"))
        rep = page.context["rep"]
        self.assertEqual([c["platform"] for c in rep["changes"]], ["Hub", "Netwealth"])
        html = page.content.decode()
        self.assertIn('<details class="panel" id="not-imported">', html)
        self.assertLess(html.index('id="not-imported"'), html.index('id="imp-form"'))
        self.assertIn("1 not imported", html)

    def test_files_that_cannot_be_imported(self):
        def error(resp):
            self.assertRedirects(resp, reverse("master:quarter"), fetch_redirect_response=False)
            self.assertIsNone(self.client.session.get("dashboard_import"))
            return " ".join(str(m) for m in resp.wsgi_request._messages)
        self.assertIn("This Dashboard is for 2026 Q2, but the quarter picked is 2026 Q3",
                      error(self.upload([self.row(end=date(2026, 6, 30))])))
        self.assertIn("no Dashboard sheet", error(self.upload([self.row()], sheet="Sheet1")))
        self.assertIn("missing the column Status",
                      error(self.upload([["Hub"]], head=["Platform", "APIR code", "Group", "Rebate Amount"])))
        f = self.row()
        f[8] = "=1+1"                                          # a formula Excel never worked out
        self.assertIn("Open the workbook in Excel, save it", error(self.upload([f])))
        self.assertIn("isn't an Excel workbook", error(self.client.post(
            reverse("master:import_dashboard"), {"file": SimpleUploadedFile("x.csv", b"a,b")})))

    def test_row_problems_leave_just_those_rows_out(self):
        self.upload([self.row(), self.row(amount=99), self.row("Netwealth", "Paid"),
                     self.row("Netwealth", amount="lots"), self.row(group="Nobody")])
        rep = self.review()
        msgs = " | ".join(p["msg"] for p in rep["problems"])
        self.assertIn("also on Dashboard row 2; neither is imported", msgs)
        self.assertIn('Status "Paid" isn\'t one the Tracker knows', msgs)
        self.assertIn('Rebate Amount "lots" isn\'t a number', msgs)
        self.assertIn('Rebate group "Nobody" isn\'t one the portal knows', msgs)
        self.assertEqual(rep["changes"], [])
        self.assertEqual(rep["missing"], [])     # both rows are on the Dashboard, just not importable

    def test_rows_with_no_tracker_row_say_why_and_link_to_the_fix(self):
        lonsec = RebateGroup.objects.create(name="Lonsec")
        genium = RebateGroup.objects.create(name="Genium")
        RebateLine.objects.create(row_id="R0665", fund=self.stif, platform=self.nw, group=genium,
                                  start_date=date(2025, 7, 1), end_date=date(2025, 7, 1))
        self.upload([self.row(group="Lonsec"), self.row("Netwealth", group="Genium")])
        page = self.client.get(reverse("master:import_dashboard"))
        none, ended = page.context["rep"]["problems"]
        self.assertEqual(none["msg"], "Hub · STIF · Lonsec has no master line in Portfolio coverage, so the 2026 Q3 "
                                      "Tracker has no row for it. If the rebate is real, add its line, then import again.")
        self.assertIn(f"platform={self.hub.pk}&fund={self.stif.pk}&group={lonsec.pk}", none["url"])
        self.assertTrue(none["url"].startswith(reverse("master:add_lines")))
        self.assertEqual(ended["msg"], "Netwealth · STIF · Genium isn't on the 2026 Q3 Tracker: its master line is not "
                                       "in force in the quarter (R0665 ended 01/07/2025). If it should be, correct the "
                                       "line in Portfolio coverage, then import again.")
        self.assertTrue(ended["url"].startswith(reverse("master:lines") + f"?platform={self.nw.pk}"))
        self.assertContains(page, "Add the line →")
        self.assertContains(page, "Open its lines →")

    def test_na_status_is_left_out_of_home_progress(self):
        from .models import TrackerRow
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.hub, fund=self.stif, group=self.evi,
                                  status=TrackerRow.NA)
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.nw, fund=self.stif, group=self.evi,
                                  status=TrackerRow.COMPLETE)
        c = self.client.get(reverse("master:overview")).context
        self.assertEqual((c["t_complete"], c["t_total"], c["t_pct"], c["t_na"]), (1, 1, 100, 1))
        page = self.client.get(reverse("master:quarter"))
        self.assertContains(page, '<option value="na" selected>N/A</option>')
        self.assertContains(page, "before anything is saved.\">Import")


class WorkingsMixin:
    """A clean workings folder for each test, and a small quarter workbook shaped like the real one."""

    def setUp(self):
        super().setUp()
        self.wdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.wdir, True)
        ov = override_settings(WORKINGS_DIR=self.wdir)
        ov.enable()
        self.addCleanup(ov.disable)

    def workbook(self, dashboard_rows=None, below=None, saved=False):
        """Dashboard (a table with formula columns and a Status drop-down), Rate_Card, Helper (FundCode and the
        status list) and a Hub platform tab. saved: values in place of the formulas, as after Excel saves it."""
        from io import BytesIO
        from openpyxl import Workbook
        from openpyxl.worksheet.datavalidation import DataValidation
        from openpyxl.worksheet.table import Table, TableFormula
        wb = Workbook()
        ws = wb.active
        ws.title = "Dashboard"
        ws.append(["Fund", "APIR code", "Quarter end", "Platform", "Group", "Rebate rate (%)", "Rate mismatches",
                   "Status", "Rebate Amount ", "Note"])
        rows = dashboard_rows or [["STIF", "Hub", "Evidentia", "Completed", "paid"],
                                  ["STIF", "Gone", "Evidentia", "N/A", ""]]
        for n, (fund, plat, grp, status, note) in enumerate(rows, start=2):
            if saved:
                ws.append([fund, "OMF3725AU", date(2026, 9, 30), plat, grp, 0.0003, 0, status, 12.5, note])
                continue
            ws.append([fund, f"=XLOOKUP(A{n},FundCode[Fund],FundCode[Code])", date(2026, 6, 30), plat, grp,
                       "=0.0003", '=SWITCH(Dashboard[[#This Row],[Platform]],"Hub",0,"N/A")', status,
                       f'=IFERROR(SUM(INDIRECT(D{n}&"[Rebate Amount]")),0)', note])
        last = len(rows) + 1
        t = Table(displayName="Dashboard", ref=f"A1:J{last}")
        t._initialise_columns()
        for col, cell in zip(t.tableColumns, ws[1]):
            col.name = cell.value
        t.tableColumns[1].calculatedColumnFormula = TableFormula(attr_text="XLOOKUP(A2,FundCode[Fund],FundCode[Code])")
        ws.add_table(t)
        dv = DataValidation(type="list", formula1="Helper!$I$2:$I$7", allow_blank=True)
        dv.add(f"H2:H{last}")
        ws.add_data_validation(dv)
        if below:
            ws.cell(row=last + 2, column=1, value=below)
        rc = wb.create_sheet("Rate_Card")
        rc.append(["Fund Code", "Fund Name", "Platform", "Rebate Group", "Effective From", "Rate"])
        rc.append(["OMF3725AU", "STIF", "All", "Old group", date(2020, 1, 1), 0.001])
        rc.add_table(Table(displayName="Rate_Card", ref="A1:F2"))
        h = wb.create_sheet("Helper")
        h.append(["Fund", "Code"])
        h.append(["STIF", "OMF3725AU"])
        h.add_table(Table(displayName="FundCode", ref="A1:B2"))
        for n, v in enumerate(["Status", "Not yet start", "WIP", "Pending eye check", "Eye check completed",
                               "Completed", "N/A"], start=1):
            h.cell(row=n, column=9, value=v)
        hub = wb.create_sheet("Hub")
        hub.append(["Group", "APIR Code", "Rebate Amount"])
        hub.append(["Evidentia", "OMF3725AU", 12.5])
        hub.add_table(Table(displayName="Hub", ref="A1:C2"))
        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()


class WorkingsTemplateTests(WorkingsMixin, TestCase):
    """Download template: the last workbook imported, with the quarter's Tracker rows and rates."""

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def rows(self, year=2026, q=3):
        from .views import _quarter_rows, _with_tracking
        _, _, rows = _quarter_rows(year, q)
        return _with_tracking(year, q, rows)

    def test_dashboard_gets_the_tracker_rows_and_keeps_its_formulas(self):
        import zipfile
        from io import BytesIO
        from openpyxl import load_workbook
        from . import workings
        from .models import TrackerRow
        TrackerRow.objects.create(year=2026, quarter=3, platform=self.hub, fund=self.stif, group=self.evi,
                                  status=TrackerRow.COMPLETE)
        src = self.workbook()
        out = workings.build(src, 2026, 3, self.rows(), workings.rate_rows())
        wb = load_workbook(BytesIO(out))
        ws = wb["Dashboard"]
        self.assertEqual(ws.tables["Dashboard"].ref, "A1:J3")
        got = [[c.value for c in r] for r in ws.iter_rows(min_row=2, max_row=3)]
        self.assertEqual([(r[0], r[3], r[4], r[7], r[9]) for r in got],
                         [("STIF", "Hub", "Evidentia", "Completed", None),
                          ("STIF", "Netwealth", "Evidentia", "Not yet start", None)])
        self.assertEqual(got[1][1], "=XLOOKUP(A3,FundCode[Fund],FundCode[Code])")    # filled down, as Excel does
        self.assertEqual(got[0][8], '=IFERROR(SUM(INDIRECT(D2&"[Rebate Amount]")),0)')
        self.assertEqual(ws["C3"].value.date(), date(2026, 9, 30))
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "H2:H3")
        rc = wb["Rate_Card"]
        self.assertEqual(rc.tables["Rate_Card"].ref, "A1:F4")
        self.assertEqual([(r[2], r[3], r[5]) for r in rc.iter_rows(min_row=2, values_only=True)],
                         [("All", "Evidentia", 0.0003), ("All", "Evidentia", 0.0004), ("Netwealth", "Evidentia", 0.0002)])
        # everything else is copied as it was; Excel works the formulas out on opening
        a, b = zipfile.ZipFile(BytesIO(src)), zipfile.ZipFile(BytesIO(out))
        self.assertEqual(a.read("xl/worksheets/sheet4.xml"), b.read("xl/worksheets/sheet4.xml"))    # Hub
        self.assertIn(b'fullCalcOnLoad="1"', b.read("xl/workbook.xml"))

    def test_a_platform_with_no_table_gets_a_typed_amount(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from . import workings
        out = workings.build(self.workbook(), 2026, 3, self.rows(), workings.rate_rows())
        ws = load_workbook(BytesIO(out))["Dashboard"]
        self.assertIsNone(ws["I3"].value)                      # Netwealth has no table in this workbook
        problems, info = workings.notes_for(self.rows(), workings.template_facts(self.workbook()))
        self.assertEqual(problems, [])
        self.assertIn("No platform table for Netwealth", info[0])

    def test_something_below_the_table_stops_it(self):
        from . import workings
        src = self.workbook(dashboard_rows=[["STIF", "Hub", "Evidentia", "Completed", ""]], below="Totals")
        rows = self.rows() + self.rows()                       # 4 rows reach the note two rows below the table
        with self.assertRaisesRegex(workings.WorkingsError, "just below its table"):
            workings.build(src, 2026, 3, rows, [])

    def test_tracker_button_and_download(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from . import workings
        page = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        self.assertContains(page, "Download template</button>")       # nothing kept yet
        self.assertNotContains(page, "Download Excel")
        resp = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3, "format": "workings"})
        self.assertRedirects(resp, reverse("master:quarter") + "?year=2026&q=3", fetch_redirect_response=False)
        workings.save_template(self.workbook(), "Rebate Tracker Q3 2026.xlsx")
        page = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 4})
        self.assertContains(page, "format=workings")
        self.assertContains(page, "made from the template (Rebate Tracker Q3 2026.xlsx, imported on Reference data")
        resp = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 4, "format": "workings"})
        self.assertIn("Rebate%20Tracker%20Q4%202026.xlsx", resp["Content-Disposition"])
        ws = load_workbook(BytesIO(resp.content))["Dashboard"]
        self.assertEqual(ws["C2"].value.date(), date(2026, 12, 31))

    def test_import_keeps_nothing(self):
        from . import workings
        self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        book = self.workbook(dashboard_rows=[["STIF", "Hub", "Evidentia", "Completed", "paid"],
                                             ["STIF", "Netwealth", "Evidentia", "WIP", ""]], saved=True)
        self.client.post(reverse("master:import_dashboard"), {"file": SimpleUploadedFile("Q3.xlsx", book)})
        rep = self.client.session["dashboard_import"]
        self.client.post(reverse("master:import_dashboard"), {
            "action": "apply", **{"note-" + c["key"]: "imported" for c in rep["changes"]}})
        self.assertIsNone(workings.template_info())
        self.assertEqual(os.listdir(self.wdir), [])

    def test_import_template_on_reference_data(self):
        from . import workings
        home = reverse("admin:index")
        page = self.client.get(home)
        self.assertContains(page, "Workings template")
        self.assertContains(page, "None imported yet")
        self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        resp = self.client.post(reverse("master:import_template"),
                                {"file": SimpleUploadedFile("Rebate Tracker Template.xlsx", self.workbook())})
        self.assertRedirects(resp, home, fetch_redirect_response=False)
        self.assertEqual(workings.template_info()["file"], "Rebate Tracker Template.xlsx")
        page = self.client.get(home)
        self.assertContains(page, "is now the template")
        self.assertContains(page, "Kept: <b>Rebate Tracker Template.xlsx</b>")
        # one that can't be a template is turned away, and the one kept stays
        self.client.post(reverse("master:import_template"), {"file": SimpleUploadedFile("notes.xlsx", b"not a zip")})
        from io import BytesIO
        from openpyxl import Workbook
        buf = BytesIO()
        Workbook().save(buf)
        self.client.post(reverse("master:import_template"), {"file": SimpleUploadedFile("blank.xlsx", buf.getvalue())})
        msgs = [str(m) for m in self.client.get(home).context["messages"]]
        self.assertTrue(any("notes.xlsx can't be the template" in m for m in msgs), msgs)
        self.assertTrue(any("blank.xlsx can't be the template: The workbook has no table named Dashboard" in m for m in msgs), msgs)
        self.assertEqual(workings.template_info()["file"], "Rebate Tracker Template.xlsx")
        self.assertEqual(self.client.get(reverse("master:import_template")).status_code, 405)


class AddLinesTests(TestCase):
    """Add several lines: a grid of rows saved together, Row IDs in order, blank rows skipped."""

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def data(self, *rows):
        d = {"form-TOTAL_FORMS": len(rows), "form-INITIAL_FORMS": 0, "form-MIN_NUM_FORMS": 0,
             "form-MAX_NUM_FORMS": 1000, "next": "/lines/?platform=1"}
        for i, r in enumerate(rows):
            d.update({f"form-{i}-{k}": v for k, v in r.items()})
        return d

    def test_page(self):
        page = self.client.get(reverse("master:add_lines") + "?next=/lines/")
        self.assertContains(page, "starting at <b>R0003</b>")
        # one row to start with; + Add row appends more
        self.assertEqual(len(page.context["formset"].forms), 1)
        self.assertContains(page, 'name="form-0-fund"')
        self.assertNotContains(page, 'name="form-1-fund"')
        self.assertContains(page, 'id="add-row"')
        self.assertNotContains(page, 'name="form-0-row_id"')
        # Portfolio coverage has one Add lines button, which opens this page
        lines = self.client.get(reverse("master:lines")).content.decode()
        self.assertIn(reverse("master:add_lines") + "?next=", lines)
        self.assertNotIn("Add several lines", lines)
        self.assertNotIn("/admin/master/rebateline/add/", lines)

    def test_first_row_prefilled(self):
        page = self.client.get(reverse("master:add_lines") + f"?fund={self.stif.pk}&group={self.evi.pk}&platform=x")
        self.assertEqual(page.context["formset"].forms[0].initial, {"fund": str(self.stif.pk), "group": str(self.evi.pk)})

    def test_saves_filled_rows_in_order(self):
        resp = self.client.post(reverse("master:add_lines"), self.data(
            {"fund": self.stif.pk, "platform": self.hub.pk, "group": self.evi.pk, "managed_portfolio": "Growth",
             "start_date": "2026-07-01"},
            {},   # blank row: skipped
            {"fund": self.stif.pk, "platform": self.nw.pk, "group": self.evi.pk, "dealer_group":
                "Halpin Wealth Partners Pty Ltd ABN 72 633 241 068 AFSL 517210"}))
        self.assertRedirects(resp, "/lines/?platform=1", fetch_redirect_response=False)
        a, b = RebateLine.objects.filter(row_id__in=["R0003", "R0004"]).order_by("row_id")
        self.assertEqual((a.platform, a.managed_portfolio, a.start_date), (self.hub, "Growth", date(2026, 7, 1)))
        self.assertEqual((b.platform, b.dealer_group), (self.nw, "Halpin Wealth Partners Pty Ltd"))
        self.assertIn("ABN 72 633 241 068", b.note)
        self.assertEqual(a.history.first().history_change_reason, "Added on Portfolio coverage (Add lines)")

    def test_an_invalid_row_saves_nothing(self):
        resp = self.client.post(reverse("master:add_lines"), self.data(
            {"fund": self.stif.pk, "platform": self.hub.pk},
            {"fund": self.stif.pk, "managed_portfolio": "No platform"},
            {"fund": self.stif.pk, "platform": self.hub.pk, "start_date": "2026-07-01", "end_date": "2026-01-01"}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Nothing was saved")
        self.assertContains(resp, "End date is before start date.")
        self.assertEqual(RebateLine.objects.count(), 2)

    def test_all_blank(self):
        resp = self.client.post(reverse("master:add_lines"), self.data({}, {}), follow=True)
        self.assertContains(resp, "nothing to add")
        self.assertEqual(RebateLine.objects.count(), 2)


class RateCardDownloadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)

    def test_download_in_tracker_layout(self):
        from io import BytesIO
        from openpyxl import load_workbook
        page = self.client.get(reverse("master:rates"))
        self.assertContains(page, reverse("master:rate_card_download"))
        r = self.client.get(reverse("master:rate_card_download"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        ws = load_workbook(BytesIO(r.content))["Rate_Card"]
        rows = list(ws.iter_rows(values_only=True))
        self.assertEqual(rows[0], ("Fund Code", "Fund Name", "Platform", "Rebate Group", "Effective From", "Rate"))
        body = [(c, p, g, d.date(), rate) for c, _n, p, g, d, rate in rows[1:]]
        self.assertEqual(body, [("OMF3725AU", "All", "Evidentia", date(2020, 1, 1), 0.0003),
                                ("OMF3725AU", "All", "Evidentia", date(2026, 8, 1), 0.0004),
                                ("OMF3725AU", "Netwealth", "Evidentia", date(2020, 1, 1), 0.0002)])
        self.assertIn("Rate_Card", ws.tables)
        self.assertEqual(ws.tables["Rate_Card"].ref, "A1:F4")


class RateCardItemTests(TestCase):
    """The rate card item (group × fund) is the agreement: rates and lines hang off it; planned lines wait."""

    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)
        cls.zen = RebateGroup.objects.create(name="Zenith")

    def add_lines(self, *rows):
        d = {"form-TOTAL_FORMS": len(rows), "form-INITIAL_FORMS": 0, "form-MIN_NUM_FORMS": 0,
             "form-MAX_NUM_FORMS": 1000}
        for i, r in enumerate(rows):
            d.update({f"form-{i}-{k}": v for k, v in r.items()})
        return self.client.post(reverse("master:add_lines"), d)

    def test_rates_and_lines_share_the_item(self):
        from .models import RateCardItem
        item = RateCardItem.objects.get(fund=self.stif, group=self.evi)
        self.assertEqual(set(item.entries.values_list("pk", flat=True)), set(RateCardEntry.objects.values_list("pk", flat=True)))
        self.assertEqual({self.line.rate_card, self.nw_line.rate_card}, {item})

    def test_line_needs_a_rate_card_unless_planned(self):
        r = self.add_lines({"fund": self.stif.pk, "platform": self.hub.pk, "group": self.zen.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no rate card for Zenith")
        r = self.add_lines({"fund": self.stif.pk, "platform": self.hub.pk})
        self.assertContains(r, "or tick Planned")
        self.assertEqual(RebateLine.objects.count(), 2)
        # planned: saved with no rate card, kept out of rates and the Tracker
        r = self.add_lines({"fund": self.stif.pk, "platform": self.hub.pk, "group": self.zen.pk, "planned": "on",
                            "start_date": "2026-07-01"})
        self.assertEqual(r.status_code, 302)
        line = RebateLine.objects.get(group=self.zen)
        self.assertTrue(line.planned)
        self.assertIsNone(line.rate_card)
        res = RateBook().evaluate(line, date(2026, 9, 30))
        self.assertEqual((res.status, res.check), ("Planned", "OK"))
        tracker = self.client.get(reverse("master:quarter") + "?year=2026&q=3")
        self.assertFalse(any(r["group"] == self.zen for r in tracker.context["rows"]))
        # the first rate for Zenith – STIF creates its rate card and the planned line is linked to it
        RateCardEntry.objects.create(fund=self.stif, group=self.zen, effective_from=date(2026, 7, 1), rate=D("0.0005"))
        line.refresh_from_db()
        self.assertEqual(line.rate_card.group, self.zen)
        # Home lists it under Agreements to watch as ready to go live; the Tracker progress counts the quarter's rows
        home = self.client.get(reverse("master:overview"), {"year": 2026, "q": 3})
        self.assertEqual([(p["line"], p["ready"]) for p in home.context["planned"]], [(line, True)])
        self.assertContains(home, "Ready – untick Planned")
        self.assertEqual(home.context["t_total"], len(tracker.context["rows"]))

    def test_last_rate_cant_go_while_lines_use_it(self):
        from .models import RateCardItem
        e = RateCardEntry.objects.create(fund=self.stif, group=self.zen, effective_from=date(2026, 1, 1), rate=D("0.0005"))
        RebateLine.objects.create(fund=self.stif, platform=self.hub, group=self.zen)
        r = self.client.post(reverse("master:rates"), {"form_kind": "card", "entry_id": e.pk}, follow=True)
        self.assertContains(r, "Not removed. It&#x27;s the only rate for Zenith – STIF, and 1 line use it.")
        self.assertTrue(RateCardEntry.objects.filter(pk=e.pk).exists())
        # with no lines it goes, and so does its rate card
        RebateLine.objects.filter(group=self.zen).delete()
        self.client.post(reverse("master:rates"), {"form_kind": "card", "entry_id": e.pk})
        self.assertFalse(RateCardEntry.objects.filter(pk=e.pk).exists())
        self.assertFalse(RateCardItem.objects.filter(group=self.zen).exists())

    def test_rate_card_page(self):
        from .models import RateCardItem
        item = RateCardItem.objects.get(fund=self.stif, group=self.evi)
        page = self.client.get(reverse("master:rate_card_item", args=[item.pk]))
        self.assertContains(page, "Evidentia · STIF")
        self.assertContains(page, "R0001")
        self.assertContains(page, "R0002")
        self.assertContains(page, "3 → 4")             # the 1/8/2026 increase
        self.assertContains(page, "Netwealth: 2 bps")  # platform exception
        self.assertContains(page, f"#change-{self.stif.pk}-{self.evi.pk}")
        # Portfolio coverage links each line's group to its rate card; the Rates pop-up has the link too
        lines = self.client.get(reverse("master:lines"))
        self.assertContains(lines, reverse("master:rate_card_item", args=[item.pk]))
        rates = self.client.get(reverse("master:rates"))
        card = reverse("master:rate_card_item", args=[item.pk])
        self.assertEqual(rates.context["card_names"][f"{self.evi.pk}-{self.stif.pk}"]["url"],
                         card + "?next=%2Frates%2F%23rate-card-return")

    def test_back_goes_where_the_rate_card_was_opened_from(self):
        from .models import RateCardItem
        item = RateCardItem.objects.get(fund=self.stif, group=self.evi)
        card = reverse("master:rate_card_item", args=[item.pk])
        # from the Rates tab: back to the same view, which the page puts back (#rate-card-return)
        page = self.client.get(card, {"next": "/rates/?year=2026&q=3#rate-card-return"})
        self.assertContains(page, 'href="/rates/?year=2026&amp;q=3#rate-card-return">&larr; Back to Rates</a>')
        # from Portfolio coverage, with its filters
        lines = self.client.get(reverse("master:lines"), {"fund": self.stif.pk})
        self.assertContains(lines, card + "?next=%2Flines%2F%3Ffund%3D" + str(self.stif.pk))
        page = self.client.get(card, {"next": f"/lines/?fund={self.stif.pk}"})
        self.assertContains(page, f'href="/lines/?fund={self.stif.pk}">&larr; Back to Portfolio coverage</a>')
        # opened directly, or with somewhere off-site: the Rates tab's rate card
        for params in ({}, {"next": "https://example.com/"}):
            self.assertContains(self.client.get(card, params), 'href="/rates/#rate-card">&larr; Back to Rates</a>')
        # saving a note keeps the way back
        r = self.client.post(card + "?next=%2Flines%2F", {"action": "note", "note": "x"})
        self.assertRedirects(r, card + "?next=%2Flines%2F", fetch_redirect_response=False)

    def test_end_all_lines(self):
        from .models import RateCardItem
        item = RateCardItem.objects.get(fund=self.stif, group=self.evi)
        later = RebateLine.objects.create(fund=self.stif, platform=self.hub, group=self.evi, start_date=date(2027, 1, 1))
        url = reverse("master:rate_card_item", args=[item.pk])
        r = self.client.post(url, {"action": "end_lines", "end_date": "2026-12-31", "reason": "agreement ended"},
                             follow=True)
        self.assertContains(r, "Ended 2 lines on 31/12/2026.")
        self.assertContains(r, f"Not ended, as they start after that date: {later.row_id}.")
        self.line.refresh_from_db()
        self.assertEqual(self.line.end_date, date(2026, 12, 31))
        self.assertEqual(self.line.history.first().history_change_reason,
                         "Ended with all lines of Evidentia – STIF: agreement ended")
        r = self.client.post(url, {"action": "end_lines", "end_date": "2026-12-31", "reason": ""}, follow=True)
        self.assertContains(r, "Say why the lines end")


class ReportsTests(TestCase):
    """Reports: totals, amounts by group against the quarter before, the trend and the rate changes."""

    @classmethod
    def setUpTestData(cls):
        from .models import TrackerRow
        RateEngineTests.setUpTestData.__func__(cls)
        cls.quilla = RebateGroup.objects.create(name="Quilla")
        cls.new = RebateGroup.objects.create(name="Newco")
        C, P = TrackerRow.COMPLETE, TrackerRow.IN_PROGRESS
        for y, q, plat, grp, amount, status in [
                (2026, 2, cls.hub, cls.evi, "100.00", C), (2026, 2, cls.nw, cls.evi, "50.00", C),
                (2026, 2, cls.hub, cls.quilla, "300.00", C),
                (2026, 3, cls.hub, cls.evi, "200.00", C), (2026, 3, cls.nw, cls.evi, "40.00", P),
                (2026, 3, cls.hub, cls.new, "60.00", C)]:
            TrackerRow.objects.create(year=y, quarter=q, platform=plat, fund=cls.stif, group=grp,
                                      amount=D(amount), status=status)
        TrackerRow.objects.create(year=2026, quarter=3, platform=cls.hub, fund=cls.stif, group=cls.quilla,
                                  status=TrackerRow.NA)
        RateChange.objects.create(fund=cls.stif, group=cls.quilla, new_rate=D("0.0005"),
                                  effective_from=date(2026, 10, 1))

    def test_summary_and_groups(self):
        from .views_reports import report
        r = report(2026, 3)
        self.assertEqual(r["total"], D("300.00"))
        self.assertEqual(r["last_total"], D("450.00"))
        self.assertEqual(r["change"], D("-150.00"))
        self.assertEqual([x.amount for x in r["pending"]], [D("40.00")])     # in progress; N/A isn't pending
        g = {x["name"]: x for x in r["groups"]}
        self.assertEqual([x["name"] for x in r["groups"]], ["Evidentia", "Newco", "Quilla"])
        self.assertEqual((g["Evidentia"]["amount"], g["Evidentia"]["last"], g["Evidentia"]["change"]),
                         (D("240.00"), D("150.00"), D("90.00")))
        self.assertEqual(g["Evidentia"]["pending"], 1)
        self.assertTrue(g["Newco"]["new"])
        self.assertIsNone(g["Newco"]["last"])
        self.assertTrue(g["Quilla"]["gone"])
        self.assertEqual(g["Quilla"]["change"], D("-300.00"))
        self.assertEqual(r["groups_paid"], 2)

    def test_no_quarter_before(self):
        from .views_reports import report
        r = report(2026, 2)
        self.assertIsNone(r["last_total"])
        self.assertIsNone(r["change"])
        self.assertTrue(all(x["change"] is None and not x["new"] for x in r["groups"]))

    def test_trend_keeps_quarters_with_amounts(self):
        from .views_reports import TREND_GROUPS, trend
        t = trend(2026, 3)
        self.assertEqual([c["label"] for c in t["cols"]], ["2026 Q2", "2026 Q3"])
        self.assertEqual([c["total"] for c in t["cols"]], [D("450.00"), D("300.00")])
        self.assertLessEqual(len(t["series"]), TREND_GROUPS + 1)
        self.assertEqual(trend(2026, 2)["cols"][-1]["label"], "2026 Q2")    # nothing after the quarter picked

    def test_rate_changes(self):
        from .views_reports import rate_changes
        rc = rate_changes(2026, 3)
        self.assertEqual([(x["date"], x["group"], x["old_bps"], x["new_bps"], x["move"], x["loaded"])
                          for x in rc],
                         [(date(2026, 8, 1), "Evidentia", "3", "4", "up", True),
                          (date(2026, 10, 1), "Quilla", "", "5", "new", False)])
        self.assertTrue(rc[1]["next_quarter"])
        self.assertEqual(rate_changes(2025, 1), [])

    def test_page_and_download(self):
        from io import BytesIO
        from openpyxl import load_workbook
        r = self.client.get(reverse("master:reports") + "?year=2026&q=3")
        self.assertContains(r, "$300.00")
        self.assertContains(r, "Change on 2026 Q2")
        self.assertContains(r, "Rows not Completed yet")
        self.assertContains(r, 'href="' + reverse("master:reports") + '" class="on"')
        card = self.evi.rate_card_items.get().pk
        self.assertContains(r, reverse("master:rate_card_item", args=[card]) + "?next=%2Freports%2F%3Fyear%3D2026"
                               "%26q%3D3%23rate-changes")
        back = self.client.get(reverse("master:rate_card_item", args=[card]) + "?next=/reports/%23rate-changes")
        self.assertEqual(back.context["back_label"], "Back to Reports")
        x = self.client.get(reverse("master:reports_download") + "?year=2026&q=3")
        self.assertEqual(x.status_code, 200)
        wb = load_workbook(BytesIO(x.content))
        self.assertEqual(wb.sheetnames, ["By group", "Detail", "Trend", "Rate changes"])
        rows = list(wb["By group"].iter_rows(values_only=True))
        self.assertEqual(rows[0][:2], ("Rebate group", "2026 Q3 amount ($)"))
        self.assertEqual(rows[1][:2], ("Evidentia", 240))
        self.assertEqual(len(list(wb["Detail"].iter_rows())), 4)        # head + 3 rows with an amount

    def test_pie_slices(self):
        from .views_reports import pie
        one = pie([{"amount": D("5")}], D("5"))
        self.assertTrue(one[0]["d"].startswith("M 100 10 A 90 90 0 1 1"))        # a whole circle
        halves = pie([{"amount": D("1")}, {"amount": D("3")}], D("4"))
        self.assertEqual(halves[0]["d"], "M 100 100 L 100.00 10.00 A 90 90 0 0 1 190.00 100.00 Z")   # a quarter
        self.assertIn(" 0 1 1 ", halves[1]["d"])                                    # three quarters: large arc
        r = self.client.get(reverse("master:reports") + "?year=2026&q=3")
        self.assertContains(r, 'class="slice s-', count=2)        # the quarter picked only: Evidentia, Newco
        self.assertContains(r, '<span class="pl-amt">$240.00</span><b>80.0%</b>')    # amount and share
        self.assertEqual(r.context["r"]["pie"]["label"], "2026 Q3")
        slots = {g["name"]: g["slot"] for g in r.context["r"]["groups"]}
        self.assertEqual(slots["Evidentia"], 1)                   # the same colour in the table as in the pie
        self.assertContains(r, '<span class="sw s-1" title="Its colour in the charts"></span>Evidentia')

    def test_line_chart(self):
        from .views_reports import _nice_max, money_short, trend
        self.assertEqual([_nice_max(v) for v in (180000, 240, 0)], [200000, 250, 1])
        self.assertEqual([money_short(v) for v in (0, 50000, 62500, 1250000)], ["$0", "$50k", "$62.5k", "$1.25m"])
        ch = trend(2026, 3)["chart"]
        self.assertEqual([x["label"] for x in ch["labels"]], ["2026 Q2", "2026 Q3"])
        self.assertEqual([t["label"] for t in ch["ticks"]], ["$0", "$125", "$250", "$375", "$500"])   # top group $300
        lines = {l["name"]: l for l in ch["lines"]}
        self.assertNotIn("Other", lines)
        self.assertEqual([p["amount"] for p in lines["Evidentia"]["points"]], [D("150.00"), D("240.00")])
        self.assertEqual([p["amount"] for p in lines["Newco"]["points"]], [D("0"), D("60.00")])
        self.assertEqual(lines["Quilla"]["points"][1]["y"], ch["base"])   # nothing in Q3: on the $0 line
        tc = trend(2026, 3)["total_chart"]
        self.assertEqual([(p["amount"], p["short"]) for p in tc["lines"][0]["points"]],
                         [(D("450.00"), "$450"), (D("300.00"), "$300")])
        self.assertTrue(tc["point_labels"])
        page = self.client.get(reverse("master:reports") + "?year=2026&q=3")
        self.assertContains(page, "Total rebate by quarter")
        self.assertContains(page, "<h2>Group by quarter</h2>")
        one = trend(2026, 2)["chart"]
        self.assertEqual(len(one["lines"][0]["points"]), 1)
        r = self.client.get(reverse("master:reports") + "?year=2026&q=2")
        self.assertNotContains(r, "<polyline")                    # one quarter: dots only
        self.assertContains(r, "the lines start when the next quarter has them")

    def test_top_groups_then_show_all(self):
        from .models import TrackerRow
        for n in range(11):
            g = RebateGroup.objects.create(name=f"Group {n:02}")
            TrackerRow.objects.create(year=2026, quarter=3, platform=self.hub, fund=self.stif, group=g,
                                      amount=D(1000 + n), status=TrackerRow.COMPLETE)
        r = self.client.get(reverse("master:reports") + "?year=2026&q=3")
        self.assertContains(r, "Show all 14 groups")
        self.assertContains(r, "The top 10 of 14 groups.")
        self.assertContains(r, 'class="grp more"', count=3)
        self.assertNotContains(self.client.get(reverse("master:reports") + "?year=2026&q=2"), "Show all ")

    def test_empty_quarter(self):
        r = self.client.get(reverse("master:reports") + "?year=2025&q=1")
        self.assertContains(r, "No amounts on the Tracker for 2025 Q1 yet.")
        self.assertContains(r, "No rate changes take effect in 2025 Q1 or 2025 Q2.")

    def test_quarter_without_amounts_yet(self):
        r = self.client.get(reverse("master:reports") + "?year=2026&q=4")
        self.assertContains(r, "No amounts in 2026 Q4 yet.")
        self.assertContains(r, 'href="?year=2026&amp;q=3">See 2026 Q3</a>')
        self.assertContains(r, "Total rebate by quarter")
