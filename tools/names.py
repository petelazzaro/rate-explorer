"""Payer grouping for the explorer's filter panel. Name cleanup itself is reused from the workbook
build (Rates/build/model.py: clean_name, short_payer), imported by build_data.py."""
from __future__ import annotations

import re

# Three groups (see the payer coverage review, 2026-12-04):
#   Major: the payers present across many states; State Blue plans: each in its own state; Regional & other.
MAJOR = {"Aetna", "Cigna Corporation", "Blue Card", "Optum", "UnitedHealthcare", "Anthem", "Beacon Health Options",
         "UMR", "Humana", "Carelon Behavioral Health", "Magellan"}
BLUE_WORDS = re.compile(r"\bBlue|Highmark|Regence|Premera|Wellmark|CareFirst|Excellus|Horizon", re.I)


def payer_group(p: str) -> str:
    if p in MAJOR:
        return "Major"
    if BLUE_WORDS.search(p):
        return "State Blue plans"
    return "Regional & other"
