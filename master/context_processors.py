from .period import here_without_period, period


def quarter_picker(request):
    """The header's quarter picker, on every app page: the quarter in use and where to come back to."""
    if not request.resolver_match or request.resolver_match.app_name != "master":
        return {}
    p = period(request)
    return {"qp": {**p, "next": here_without_period(request)}}
