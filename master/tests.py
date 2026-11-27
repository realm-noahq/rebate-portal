from datetime import date
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase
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
    @classmethod
    def setUpTestData(cls):
        RateEngineTests.setUpTestData.__func__(cls)
        cls.user = User.objects.create_superuser("tester", "t@example.com", "x")

    def test_login_required(self):
        resp = self.client.get(reverse("master:overview"))
        self.assertEqual(resp.status_code, 302)

    def test_pages_render(self):
        self.client.force_login(self.user)
        for name in ("overview", "lines", "rates", "checks", "quarter"):
            resp = self.client.get(reverse(f"master:{name}"), {"as_at": "2026-09-30", "year": 2026, "q": 3})
            self.assertEqual(resp.status_code, 200, name)
        resp = self.client.get(reverse("master:quarter"), {"year": 2026, "q": 3})
        self.assertContains(resp, "Rate change in quarter: 3 bps → 4 bps from 01/08")

    def test_excel_exports(self):
        self.client.force_login(self.user)
        for name, params in (("lines", {"format": "xlsx"}), ("quarter", {"year": 2026, "q": 3, "format": "xlsx"})):
            resp = self.client.get(reverse(f"master:{name}"), params)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.content.startswith(b"PK"))

    def test_admin_pages(self):
        self.client.force_login(self.user)
        for model in ("rebateline", "ratecardentry", "rebategroup", "codemapping", "ratechange", "platform"):
            self.assertEqual(self.client.get(f"/admin/master/{model}/").status_code, 200, model)
        self.assertEqual(self.client.get(f"/admin/master/rebateline/{self.line.pk}/change/").status_code, 200)
        self.assertContains(self.client.get("/admin/master/rebateline/add/"), 'value="R0003"')
