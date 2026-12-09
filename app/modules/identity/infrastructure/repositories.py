"""SQL implementations of the identity repository ports.

Plain reads/writes over one ``identity`` schema table each; business rules live in the application
service. Soft-deleted organizations and removed memberships are invisible here, which is what makes
a removed member get a 404 rather than a 403.
"""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row
from app.modules.identity.domain.entities import ApiToken, Membership, Organization, User
from app.modules.identity.infrastructure.models import (
    ApiTokenRow,
    MembershipRow,
    OrganizationRow,
    UserRow,
)


class SqlOrganizationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _one(self, condition: sa.ColumnElement[bool]) -> Organization | None:
        stmt = sa.select(OrganizationRow).where(condition, OrganizationRow.deleted_at.is_(None)).limit(1)
        row = await self._session.scalar(stmt)
        return to_entity(Organization, row) if row is not None else None

    async def get_by_id(self, org_id: UUID) -> Organization | None:
        return await self._one(OrganizationRow.id == org_id)

    async def get_by_slug(self, slug: str) -> Organization | None:
        return await self._one(OrganizationRow.slug == slug)

    async def create(self, organization: Organization) -> Organization:
        self._session.add(to_row(organization, OrganizationRow))
        await self._session.flush()
        return organization


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _one(self, condition: sa.ColumnElement[bool]) -> User | None:
        row = await self._session.scalar(sa.select(UserRow).where(condition).limit(1))
        return to_entity(User, row) if row is not None else None

    async def get_by_id(self, user_id: UUID) -> User | None:
        return await self._one(UserRow.id == user_id)

    async def get_by_external_subject(self, subject: str) -> User | None:
        return await self._one(UserRow.external_subject == subject)

    async def get_by_email(self, email: str) -> User | None:
        return await self._one(UserRow.email == email.lower())

    async def create(self, user: User) -> User:
        self._session.add(to_row(user, UserRow))
        await self._session.flush()
        return user

    async def touch_last_seen(self, user_id: UUID, seen_at: datetime) -> None:
        await self._session.execute(
            sa.update(UserRow).where(UserRow.id == user_id).values(last_seen_at=seen_at)
        )


class SqlMembershipRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, org_id: UUID, user_id: UUID) -> Membership | None:
        stmt = (
            sa.select(MembershipRow)
            .where(
                MembershipRow.org_id == org_id,
                MembershipRow.user_id == user_id,
                MembershipRow.removed_at.is_(None),
            )
            .limit(1)
        )
        row = await self._session.scalar(stmt)
        return to_entity(Membership, row) if row is not None else None

    async def list_for_user(self, user_id: UUID) -> list[Membership]:
        stmt = (
            sa.select(MembershipRow)
            .where(MembershipRow.user_id == user_id, MembershipRow.removed_at.is_(None))
            .order_by(MembershipRow.created_at)
        )
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Membership, row) for row in rows]

    async def create(self, membership: Membership) -> Membership:
        self._session.add(to_row(membership, MembershipRow))
        await self._session.flush()
        return membership


class SqlTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_prefix(self, prefix: str) -> ApiToken | None:
        row = await self._session.scalar(
            sa.select(ApiTokenRow).where(ApiTokenRow.token_prefix == prefix).limit(1)
        )
        return to_entity(ApiToken, row) if row is not None else None

    async def get_for_org(self, org_id: UUID, token_id: UUID) -> ApiToken | None:
        row = await self._session.scalar(
            sa.select(ApiTokenRow).where(ApiTokenRow.id == token_id, ApiTokenRow.org_id == org_id).limit(1)
        )
        return to_entity(ApiToken, row) if row is not None else None

    async def create(self, token: ApiToken) -> ApiToken:
        self._session.add(to_row(token, ApiTokenRow))
        await self._session.flush()
        return token

    async def list_for_org(self, org_id: UUID, *, creator_id: UUID | None = None) -> list[ApiToken]:
        stmt = sa.select(ApiTokenRow).where(ApiTokenRow.org_id == org_id)
        if creator_id is not None:
            stmt = stmt.where(ApiTokenRow.created_by == creator_id)
        rows = (await self._session.scalars(stmt.order_by(ApiTokenRow.created_at.desc()))).all()
        return [to_entity(ApiToken, row) for row in rows]

    async def revoke(self, org_id: UUID, token_id: UUID, revoked_at: datetime) -> bool:
        result = await self._session.execute(
            sa.update(ApiTokenRow)
            .where(
                ApiTokenRow.id == token_id,
                ApiTokenRow.org_id == org_id,
                ApiTokenRow.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
            .returning(ApiTokenRow.id)
        )
        return result.first() is not None

    async def touch_last_used(self, token_id: UUID, used_at: datetime) -> None:
        await self._session.execute(
            sa.update(ApiTokenRow).where(ApiTokenRow.id == token_id).values(last_used_at=used_at)
        )
