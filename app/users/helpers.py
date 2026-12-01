"""Shared query/validation helpers (excluded from mutmut — equivalent mutants)."""

from __future__ import annotations

import re
import uuid

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.identity.models import User, UserRole, UserStatus
from app.identity.schemas import UserContext
from app.shared.errors import FieldError, ForbiddenError, NotFoundError

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(value: str) -> list[FieldError]:
    email = value.strip().lower()
    if not EMAIL_RE.match(email):
        return [
            FieldError(
                error_code="invalid_email",
                field="email",
                message="Email format looks invalid",
            )
        ]
    return []


def get_user(db: Session, user_id: uuid.UUID, *, for_update: bool = False) -> User:
    stmt = select(User).where(User.uuid == user_id)
    if for_update:
        stmt = stmt.with_for_update()
    user = db.scalar(stmt)
    if user is None:
        raise NotFoundError("User not found")
    return user


def lock_for_admin(db: Session, admin: UserContext, user_id: uuid.UUID) -> User:
    """Lock the acting admin and the target, then recheck that the actor is still an admin.

    Locking in id order means admins acting on each other cannot deadlock. The recheck
    means the loser of that race is refused, so at least one active admin always remains.
    """
    ids = [admin.user_id, user_id]
    both = User.uuid.in_(ids)
    stmt = select(User).where(both).order_by(User.uuid).with_for_update()
    stmt = stmt.execution_options(populate_existing=True)
    locked = {user.uuid: user for user in db.scalars(stmt)}
    actor = locked.get(admin.user_id)
    if actor is None or actor.role != UserRole.admin or actor.status != UserStatus.active:
        raise ForbiddenError("Forbidden")
    target = locked.get(user_id)
    if target is None:
        raise NotFoundError("User not found")
    return target


def apply_after_id(
    stmt: Select[tuple[User]],
    *,
    after: uuid.UUID | None,
    newest_first: bool,
) -> Select[tuple[User]]:
    created = User.created_at
    rid = User.uuid
    created_desc = created.desc()
    rid_desc = rid.desc()
    created_asc = created.asc()
    rid_asc = rid.asc()
    if newest_first:
        ordered = stmt.order_by(created_desc, rid_desc)
    else:
        ordered = stmt.order_by(created_asc, rid_asc)
    if after is None:
        return ordered
    cursor_created = select(created).where(rid == after).scalar_subquery()
    if newest_first:
        older = created < cursor_created
        tie = (created == cursor_created) & (rid < after)
        return ordered.where(older | tie)
    newer = created > cursor_created
    tie = (created == cursor_created) & (rid > after)
    return ordered.where(newer | tie)
