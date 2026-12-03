"""The quarter the app is looking at: one choice for every page, picked in the header and remembered.

A link that carries ?year=&q= (or an older ?as_at=YYYY-MM-DD) switches to that quarter and remembers it, so links
between pages and bookmarks still open the quarter they were made for. With neither, a page uses the quarter
picked last, or this quarter the first time."""
from datetime import date, datetime
from urllib.parse import urlencode

from .rates import current_quarter, quarter_bounds

QUARTERS = [(1, "Jan"), (2, "Apr"), (3, "Jul"), (4, "Oct")]
SESSION_KEY = "quarter"
PERIOD_PARAMS = ("year", "q", "as_at")


def parse_quarter(src, default=None):
    """(year, quarter) from a GET/POST dict; anything missing or wrong gives the default (this quarter)."""
    y, q = default or current_quarter()
    try:
        y = int(src.get("year", y))
        q = int(src.get("q", q))
        if q not in (1, 2, 3, 4) or not 2000 <= y <= 2100:
            raise ValueError
    except (TypeError, ValueError):
        y, q = default or current_quarter()
    return y, q


def remember(request, y, q):
    if hasattr(request, "session"):
        request.session[SESSION_KEY] = [y, q]


def picked(request):
    """The quarter in use: from the link if it names one (and then remembered), else the one picked last."""
    stored = getattr(request, "session", {}).get(SESSION_KEY)
    y, q = stored if stored else current_quarter()
    if request.GET.get("year") or request.GET.get("q"):
        y, q = parse_quarter(request.GET, (y, q))
        remember(request, y, q)
    elif request.GET.get("as_at"):
        try:
            y, q = current_quarter(datetime.strptime(request.GET["as_at"], "%Y-%m-%d").date())
            remember(request, y, q)
        except ValueError:
            pass
    return y, q


def period(request):
    y, q = picked(request)
    cy, cq = current_quarter()
    return {"year": y, "q": q, "as_at": quarter_bounds(y, q)[0], "quarter": f"{y} Q{q}",
            "years": range(2024, date.today().year + 2), "quarters": QUARTERS,
            "period_qs": f"year={y}&q={q}", "is_current": (y, q) == (cy, cq),
            # the button back to this quarter: "Back to Q4", with the year when another year is picked
            "back_label": f"Back to Q{cq}" if y == cy else f"Back to {cy} Q{cq}"}


def here_without_period(request):
    """The page's address without year / q / as_at, for coming back after the quarter changes."""
    params = [(k, v) for k, vs in request.GET.lists() if k not in PERIOD_PARAMS for v in vs]
    return request.path + ("?" + urlencode(params) if params else "")
