from datetime import date
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Fund, Platform, RateCardEntry, RateOverride, RebateGroup, RebateLine
from .rates import RateBook, quarter_bounds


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
        for name in ("overview", "lines", "rates", "checks", "quarter"):
            resp = self.client.get(reverse(f"master:{name}"), {"as_at": "2026-09-30", "year": 2026, "q": 3})
            self.assertEqual(resp.status_code, 200, name)
        resp = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        self.assertContains(resp, "Rate change in quarter: 3 bps → 4 bps from 01/08")

    def test_excel_exports(self):
        for name, params in (("lines", {"format": "xlsx"}), ("quarter", {"year": 2026, "q": 3, "format": "xlsx"})):
            resp = self.client.get(reverse(f"master:{name}"), params)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.content.startswith(b"PK"))

    def test_admin_pages(self):
        for model in ("codemapping", "ratechange", "rateoverride"):  # empty lists: Django shows no button bar
            resp = self.client.get(f"/admin/master/{model}/")
            self.assertEqual(resp.status_code, 200, model)
            self.assertContains(resp, 'class="addlink"')
        for model in ("rebateline", "ratecardentry", "rebategroup", "platform", "fund"):
            resp = self.client.get(f"/admin/master/{model}/")
            self.assertEqual(resp.status_code, 200, model)
            self.assertContains(resp, ">Add</a>")
            self.assertContains(resp, ">Edit</button>")
            self.assertContains(resp, ">Delete</button>")
            self.assertNotContains(resp, "Delete selected")
        self.assertEqual(self.client.get(f"/admin/master/rebateline/{self.line.pk}/change/").status_code, 200)
        self.assertContains(self.client.get("/admin/master/rebateline/add/"), 'value="R0003"')
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 404)

    def test_edit_button_opens_one_row(self):
        url = "/admin/master/rebategroup/"
        resp = self.client.post(url, {"action": ["edit_selected", "delete_selected"], "index": "0",
                                      "_selected_action": [self.evi.pk]})
        self.assertRedirects(resp, f"/admin/master/rebategroup/{self.evi.pk}/change/", fetch_redirect_response=False)
        other = RebateGroup.objects.create(name="Other")
        resp = self.client.post(url, {"action": ["edit_selected", "delete_selected"], "index": "0",
                                      "_selected_action": [self.evi.pk, other.pk]}, follow=True)
        self.assertContains(resp, "Tick exactly one row")

    def test_delete_button_asks_to_confirm(self):
        g = RebateGroup.objects.create(name="Temp group")
        resp = self.client.post("/admin/master/rebategroup/", {"action": ["edit_selected", "delete_selected"],
                                                               "index": "1", "_selected_action": [g.pk]})
        self.assertContains(resp, "Are you sure")
        resp = self.client.post("/admin/master/rebategroup/", {"action": "delete_selected", "post": "yes",
                                                               "_selected_action": [g.pk]})
        self.assertFalse(RebateGroup.objects.filter(pk=g.pk).exists())

    def test_back_links(self):
        self.assertContains(self.client.get("/admin/master/codemapping/add/"), "Back to Code mappings")
        self.assertContains(self.client.get("/admin/master/codemapping/"), "Back to Edit data")
        resp = self.client.get("/admin/master/rebateline/add/?next=/lines/%3Fplatform%3D1")
        self.assertContains(resp, 'href="/lines/?platform=1"')
        # never send people off-site
        resp = self.client.get("/admin/master/rebateline/add/?next=https://example.com/")
        self.assertNotContains(resp, "example.com\"")

    def test_save_returns_to_next_page(self):
        resp = self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/?next=/rates/",
                                {"name": "Evidentia", "contact_emails": "", "payment_details": "", "notes": "x"})
        self.assertRedirects(resp, "/rates/", fetch_redirect_response=False)
        resp = self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/?next=/rates/",
                                {"name": "Evidentia", "contact_emails": "", "payment_details": "", "notes": "y",
                                 "_continue": "1"})
        self.assertNotEqual(resp.url, "/rates/")

    def test_history_records_demo_user(self):
        self.client.post(f"/admin/master/rebategroup/{self.evi.pk}/change/",
                         {"name": "Evidentia", "contact_emails": "a@b.com", "payment_details": "", "notes": ""})
        self.assertEqual(self.evi.history.latest().history_user.username, "demo")
