"""Every number a finance lead may want to change, in one place."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Policy:
    ceiling: int = 100_000_00           # at or above this amount a person always decides
    fee_tolerance: int = 25_00          # shortfall we accept as bank charges, if an invoice is quoted
    name_threshold: float = 0.80        # below this, a similar name is not evidence of identity
    max_items_no_reference: int = 3     # bigger unexplained bundles go to a person
    green_on_name_only: bool = True    # no ID, new bank account, only the name and the amount agree
    # Switches used by the ablation study. Leave them on.
    require_identity: bool = True
    require_unique: bool = True
    use_crm: bool = True
    use_aliases: bool = True
