"""The TLP policy of the AT Field: read by any signed-in user (it explains exclusions),
changed with ``collections.manage``.

A change applies to the very next query: enforcement reads the ``tlp_policy`` row
inside each SQL statement (``magi.melchior.access.allowed_for``), never the cache that
serves ``GET``; the cache is dropped after every committed change.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends

from magi.balthasar import tlp_policy
from magi.balthasar.models import TlpPolicyRow
from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, hold_account, require, require_any
from magi.casper.schemas import StrictModel

router = APIRouter(prefix="/tlp-policy", tags=["tlp-policy"])

# Any signed-in member: the policy explains why material is left out of answers.
Member = Annotated[AuthContext, Depends(require_any(*sorted(permissions.ALL_PERMISSIONS)))]
Manager = Annotated[AuthContext, Depends(require(permissions.COLLECTIONS_MANAGE))]

TARGET_ID = "tlp_policy"

Rule = Literal["local", "trusted", "any"]


class TlpPolicyBody(StrictModel):
    """Every level, each ``local`` (only local providers), ``trusted`` (local or
    trusted) or ``any`` (every provider)."""

    red: Rule
    amber_strict: Rule
    amber: Rule
    green: Rule
    clear: Rule


def _body(policy: tlp_policy.TlpPolicy) -> TlpPolicyBody:
    return TlpPolicyBody.model_validate(policy.as_dict())


@router.get("")
async def get_tlp_policy(_: Member, db: DbSession) -> TlpPolicyBody:
    return _body(await tlp_policy.get_policy(db))


@router.put("")
async def put_tlp_policy(body: TlpPolicyBody, ctx: Manager, db: DbSession) -> TlpPolicyBody:
    await hold_account(db, ctx)
    row = await db.get(TlpPolicyRow, 1, with_for_update=True)
    wanted = body.model_dump()
    if row is None:
        # Never expected (seeded by the migration); recreated rather than failing.
        row = TlpPolicyRow(id=1, updated_by=ctx.user.id, **wanted)
        db.add(row)
        before: dict[str, str | None] = dict.fromkeys(wanted)
    else:
        before = tlp_policy.from_row(row).as_dict()  # type: ignore[assignment]
    changes = {
        level: {"before": before[level], "after": value}
        for level, value in wanted.items()
        if before[level] != value
    }
    if changes:
        for level, value in wanted.items():
            setattr(row, level, value)
        row.updated_by = ctx.user.id
        audit.record(
            db,
            ctx.user,
            AuditAction.TLP_POLICY_UPDATED,
            AuditTarget.SETTINGS,
            TARGET_ID,
            {"changed": sorted(changes), **changes},
            at=ctx.now,
        )
    await db.commit()
    tlp_policy.invalidate()
    return TlpPolicyBody.model_validate(wanted)
