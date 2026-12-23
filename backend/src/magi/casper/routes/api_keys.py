"""The caller's own API keys, with a login session only (a key can never manage keys, see
``magi.casper.api_keys``). Creating one needs ``api_keys.use``; whoever lost it still
lists and revokes the keys they have. An administrator's view of someone
else's keys is in ``magi.casper.routes.users``."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from magi.casper import api_keys, instance_settings, live, permissions
from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import AuthContext, CurrentUser, DbSession, api_error, hold_account, require
from magi.casper.routes.common import ListPagination, raise_service_error
from magi.casper.schemas import ApiKeyCreate, ApiKeyCreatedOut, ApiKeyListOut, ApiKeyOut

router = APIRouter(prefix="/api-keys", tags=["api keys"])

Holder = Annotated[AuthContext, Depends(require(permissions.API_KEYS_USE))]


@router.get("")
async def list_own_keys(ctx: CurrentUser, db: DbSession, page: ListPagination) -> ApiKeyListOut:
    keys, total = await api_keys.list_keys(db, ctx.user.id, limit=page.limit, offset=page.offset)
    with_code = api_keys.mfa_code_needed(ctx.user, ctx.mfa_required)
    return ApiKeyListOut(
        items=[ApiKeyOut.model_validate(k) for k in keys],
        total=total,
        forbidden_scopes=sorted(permissions.ALL_PERMISSIONS - permissions.KEY_ALLOWED_PERMISSIONS),
        max_days=instance_settings.effective().api_key_max_days,
        max_keys=api_keys.MAX_ACTIVE_KEYS,
        mfa_required=with_code,
        password_required=not with_code,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_key(
    body: ApiKeyCreate, ctx: Holder, db: DbSession, response: Response
) -> ApiKeyCreatedOut:
    """The answer is the only place the key is ever shown."""
    try:
        key, plaintext = await api_keys.create(
            db,
            ctx.user,
            ctx.login_session,
            ctx.permissions,
            mfa_required=ctx.mfa_required,
            name=body.name,
            expires_in_days=body.expires_in_days,
            scopes=body.scopes,
            mfa_code=body.mfa_code,
            current_password=body.current_password,
            now=ctx.now,
        )
    except AuthServiceError as exc:
        if exc.persist:
            await db.commit()
        raise api_error(exc.status_code, exc.code, exc.message) from exc
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return ApiKeyCreatedOut(**ApiKeyOut.model_validate(key).model_dump(), key=plaintext)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_own_key(key_id: uuid.UUID, ctx: CurrentUser, db: DbSession) -> Response:
    await hold_account(db, ctx)
    try:
        await api_keys.revoke(db, owner_id=ctx.user.id, key_id=key_id, actor=ctx.user, now=ctx.now)
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    # Live streams and answers running through the key end now.
    live.hub.recheck_user(ctx.user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
