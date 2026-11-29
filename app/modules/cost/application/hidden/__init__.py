"""Graph-based hidden-cost rules, run after every service's own cost is priced.

Each rule reads the whole graph (``scope.graph``) and emits ``is_hidden=True`` lines with a formula
and an optimization hint. Add a rule by writing a ``(PricingScope) -> None`` function and listing it
here.
"""

from collections.abc import Callable

from app.modules.cost.application.hidden.cross_az import cross_az_transfer
from app.modules.cost.application.hidden.egress import internet_egress
from app.modules.cost.application.hidden.logs import log_ingestion
from app.modules.cost.application.hidden.nat import nat_processing
from app.modules.cost.application.hidden.public_ipv4 import public_ipv4
from app.modules.cost.application.hidden.rds import rds_hidden
from app.modules.cost.application.scope import PricingScope

Rule = Callable[[PricingScope], None]

HIDDEN_RULES: tuple[Rule, ...] = (
    nat_processing,
    cross_az_transfer,
    internet_egress,
    public_ipv4,
    rds_hidden,
    log_ingestion,
)

__all__ = ["HIDDEN_RULES", "Rule"]
