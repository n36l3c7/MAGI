"""The TLP policy of the AT Field: which provider localities may read each TLP level.

Enforcement is SQL only (``magi.melchior.access.allowed_for`` and
``tlp_allowed_providers``), reading the ``tlp_policy`` row inside the statement that
selects material. ``get_policy`` serves reads that explain the policy (the API). Nothing
is cached, so a change applies to the very next query of every process.

``LEVEL_COLUMNS`` is the one place that maps a ``documents.tlp`` value to its policy
column.
"""

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import Locality, TlpPolicyRow, TlpRule
from magi.melchior.models import Tlp

# ``documents.tlp`` value -> ``tlp_policy`` column.
LEVEL_COLUMNS: dict[str, str] = {
    Tlp.RED.value: "red",
    Tlp.AMBER_STRICT.value: "amber_strict",
    Tlp.AMBER.value: "amber",
    Tlp.GREEN.value: "green",
    Tlp.CLEAR.value: "clear",
}
# How a level is named to people ("TLP:AMBER+STRICT").
LEVEL_LABELS: dict[str, str] = {
    Tlp.RED.value: "TLP:RED",
    Tlp.AMBER_STRICT.value: "TLP:AMBER+STRICT",
    Tlp.AMBER.value: "TLP:AMBER",
    Tlp.GREEN.value: "TLP:GREEN",
    Tlp.CLEAR.value: "TLP:CLEAR",
}
# The rule as ranks: a rule admits a locality when the locality's rank is not above the
# rule's. ``local`` admits local; ``trusted`` local and trusted; ``any`` all three. The
# SQL predicate (``access.tlp_allows``) and ``TlpPolicy.permits`` both use these.
RULE_RANKS: dict[str, int] = {
    TlpRule.LOCAL.value: 1,
    TlpRule.TRUSTED.value: 2,
    TlpRule.ANY.value: 3,
}
LOCALITY_RANKS: dict[str, int] = {
    Locality.LOCAL.value: 1,
    Locality.TRUSTED.value: 2,
    Locality.EXTERNAL.value: 3,
}


def admits(rule: str | None, locality: str) -> bool:
    """Python mirror of the SQL rule (unknown rule or locality: refused)."""
    rule_rank = RULE_RANKS.get(rule or "")
    locality_rank = LOCALITY_RANKS.get(locality)
    return rule_rank is not None and locality_rank is not None and locality_rank <= rule_rank


@dataclass(frozen=True, slots=True)
class TlpPolicy:
    red: str
    amber_strict: str
    amber: str
    green: str
    clear: str

    def rule_for(self, tlp: str) -> str | None:
        column = LEVEL_COLUMNS.get(tlp)
        return None if column is None else str(getattr(self, column))

    def permits(self, tlp: str, locality: str) -> bool:
        """Python mirror of the SQL rule (unknown level or rule: refused)."""
        return admits(self.rule_for(tlp), locality)

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


DEFAULT_POLICY = TlpPolicy(
    red=TlpRule.LOCAL.value,
    amber_strict=TlpRule.TRUSTED.value,
    amber=TlpRule.TRUSTED.value,
    green=TlpRule.ANY.value,
    clear=TlpRule.ANY.value,
)
# The strictest policy: what applies when the row is missing.
_CLOSED = TlpPolicy(*(TlpRule.LOCAL.value,) * 5)


def from_row(row: TlpPolicyRow) -> TlpPolicy:
    return TlpPolicy(row.red, row.amber_strict, row.amber, row.green, row.clear)


async def get_policy(db: AsyncSession) -> TlpPolicy:
    """The policy. A missing row (never expected: the migration inserts it and nothing
    deletes it) reads here as the strictest policy; the SQL rule then refuses every
    document."""
    row = (await db.execute(select(TlpPolicyRow).where(TlpPolicyRow.id == 1))).scalar_one_or_none()
    return from_row(row) if row is not None else _CLOSED
