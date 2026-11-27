from django import template

from master.rates import bps as _bps

register = template.Library()


@register.filter
def bps(rate):
    """0.0004 -> '4'; None -> ''."""
    return _bps(rate)
