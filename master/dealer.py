"""Dealer group names: company name only. ABN / ACN / AFSL / ARSN numbers and licensing text go in the line's Note.

The workbook often has the whole licensing block pasted into the Dealer group cell, e.g.

    Evidentia Group Pty Ltd
    ABN 39 626 048 520 AFSL 511802
    Halpin Wealth Partners Pty Ltd ABN 72 633 241 068 AFSL 517210

clean_dealer_group() turns that into the adviser firm ("Halpin Wealth Partners Pty Ltd"); details_note() gives the
original text for the Note. Where a cell names a licensee and an adviser firm, the adviser firm is kept (the
licensee is normally the line's rebate group). Most cells name the adviser firm first, so the general rule is
"cut at the first registration number"; ADVISER_FIRM lists the cells where the firm comes later.
"""
import re

NOTE_PREFIX = "Dealer group details: "

_REG = re.compile(r"[\s(]*\b(ABN|ACN|AFSL|ARSN)\b.*$", re.I | re.S)
_HAS_DETAILS = re.compile(r"\b(ABN|ACN|AFSL|ARSN|Authori[sz]ed Representative)\b|\n", re.I)

# cells (whitespace squashed, lower case) where the adviser firm is not the first name
ADVISER_FIRM = {
    "evidentia group pty ltd abn 39 626 048 520 afsl 511802 cervus private wealth pty ltd abn 54 609 367 517 "
    "corporate authorised representative of cervus wealth management pty ltd abn 47 651 705 743 afsl 534788":
        "Cervus Private Wealth Pty Ltd",
    "evidentia group pty ltd abn 39 626 048 520 afsl 511802 chalk capital pty ltd abn 62 010 815 568":
        "Chalk Capital Pty Ltd",
    "evidentia group pty ltd abn 39 626 048 520 afsl 511802 halpin wealth partners pty ltd abn 72 633 241 068 "
    "afsl 517210": "Halpin Wealth Partners Pty Ltd",
    "evidentia group pty ltd abn 39 626 048 520 afsl 511802 parker wealth management pty ltd abn 42 636 318 593 "
    "afsl 519344": "Parker Wealth Management Pty Ltd",
    "evidentia group pty ltd abn 39 626 048 520 afsl 511802 primewealth pty ltd abn 81 127 580 858":
        "PrimeWealth Pty Ltd",
    "evidentia investment partners pty ltd abn 63 645 879 134 corporate authorised representative of evidentia "
    "group pty ltd abn 39 626 048 520 afsl 511802 adrians wealth management pty ltd abn 13 640 216 539 "
    "afsl 522841": "Adrians Wealth Management Pty Ltd",
    "navegar managed portfolios (asset consultant – evidentia)": "Navegar Managed Portfolios",
}


def _squash(text):
    return " ".join(text.split())


def needs_cleaning(text):
    return bool(text and _HAS_DETAILS.search(text))


def clean_dealer_group(text):
    """The company name alone. Text with no registration details comes back unchanged."""
    if not needs_cleaning(text):
        return text
    flat = _squash(text)
    if flat.lower() in ADVISER_FIRM:
        return ADVISER_FIRM[flat.lower()]
    name = _REG.sub("", flat).strip(" ,;:-–(")
    return name or flat


def details_note(text):
    """The original cell on one line, lines joined with ' / ', for the Note."""
    parts = [_squash(p) for p in text.splitlines()]
    return NOTE_PREFIX + " / ".join(p for p in parts if p)


def add_details_to_note(note, text):
    extra = details_note(text)
    if extra in (note or ""):
        return note
    return f"{note.rstrip()}\n{extra}" if (note or "").strip() else extra


# words the workbook puts in the Dealer group column that describe the line type, not a dealer
PLACEHOLDERS = {"managed portfolio"}


def is_placeholder(text):
    return _squash(text or "").lower() in PLACEHOLDERS
