import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shopping_server.auth.tokens import new_invite_code, normalize_email, normalize_invite_code
from shopping_server.clock import utcnow
from shopping_server.config import Settings
from shopping_server.models import Household, Invite, User
from shopping_server.services.errors import Conflict, Forbidden, NotFound, ServiceError
from shopping_server.services.sql import rowcount

DEFAULT_STAPLES = ["salt", "pepper", "black pepper", "kosher salt", "sea salt", "water", "ice"]
INVITE_TTL = timedelta(days=7)


def can_create_household(settings: Settings, email: str) -> bool:
    if settings.signup_mode == "open":
        return True
    return normalize_email(email) in {normalize_email(e) for e in settings.admin_emails}


def clean_staples(staples: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in staples:
        name = " ".join(raw.split())
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            result.append(name)
    return result


async def find_valid_invite(session: AsyncSession, code: str, now: datetime) -> Invite | None:
    code = normalize_invite_code(code)
    if not code:
        return None
    return await session.scalar(
        select(Invite).where(Invite.code == code, Invite.revoked_at.is_(None), Invite.expires_at > now)
    )


async def apply_invite(session: AsyncSession, user: User, code: str, now: datetime) -> Household | None:
    """Joins `user` to the invite's household if the invite is valid and the user has none yet."""
    if user.household_id is not None:
        return None
    invite = await find_valid_invite(session, code, now)
    if invite is None:
        return None
    user.household_id = invite.household_id
    return await session.get(Household, invite.household_id)


@dataclass(frozen=True)
class HouseholdView:
    household: Household
    members: list[User]

    @property
    def staples(self) -> list[str]:
        return list(json.loads(self.household.staples_json))


class HouseholdService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._clock = clock

    def invite_url(self, code: str) -> str:
        return f"{self._settings.public_base_url.rstrip('/')}/invite/{code}"

    # ------------------------------------------------------------------ account

    async def get_user(self, user_id: str) -> tuple[User, Household | None]:
        async with self._session_factory() as s:
            user = await s.get(User, user_id)
            if user is None:
                raise NotFound("User not found")
            household = await s.get(Household, user.household_id) if user.household_id else None
            return user, household

    async def rename_user(self, user_id: str, name: str) -> None:
        async with self._session_factory() as s, s.begin():
            await s.execute(update(User).where(User.id == user_id).values(name=name))

    def can_create_household(self, email: str) -> bool:
        return can_create_household(self._settings, email)

    # ------------------------------------------------------------------ membership

    async def create_household(self, user_id: str, name: str) -> Household:
        async with self._session_factory() as s, s.begin():
            user = await s.get(User, user_id)
            if user is None:
                raise NotFound("User not found")
            if user.household_id is not None:
                raise Conflict("You already belong to a household")
            if not can_create_household(self._settings, user.email):
                raise Forbidden("Ask a household member for an invite")
            household = Household(
                id=str(uuid.uuid4()),
                name=name,
                staples_json=json.dumps(DEFAULT_STAPLES),
                created_at=self._clock(),
            )
            s.add(household)
            await s.flush()
            user.household_id = household.id
            return household

    async def join(self, user_id: str, code: str) -> Household:
        async with self._session_factory() as s, s.begin():
            user = await s.get(User, user_id)
            if user is None:
                raise NotFound("User not found")
            invite = await find_valid_invite(s, code, self._clock())
            if invite is None:
                raise ServiceError("Invalid or expired invite code")
            if user.household_id == invite.household_id:
                household = await s.get(Household, invite.household_id)
                assert household is not None
                return household
            if user.household_id is not None:
                raise Conflict("Leave your current household before joining another one")
            joined = await apply_invite(s, user, code, self._clock())
            assert joined is not None
            return joined

    async def leave(self, user_id: str) -> None:
        # The household (and its list) stays even when its last member leaves; it can be rejoined by invite.
        async with self._session_factory() as s, s.begin():
            user = await s.get(User, user_id)
            if user is not None and user.household_id is not None:
                await self._revoke_invites_by(s, user.household_id, user_id)
            await s.execute(update(User).where(User.id == user_id).values(household_id=None))

    async def remove_member(self, household_id: str, actor_id: str, member_id: str) -> None:
        if member_id == actor_id:
            raise ServiceError("Use leave to remove yourself")
        async with self._session_factory() as s, s.begin():
            result = await s.execute(
                update(User).where(User.id == member_id, User.household_id == household_id).values(household_id=None)
            )
            if rowcount(result) == 0:
                raise NotFound("Member not found")
            # A removed member's outstanding invites would let them (or whoever holds them) back in.
            await self._revoke_invites_by(s, household_id, member_id)

    async def _revoke_invites_by(self, s: AsyncSession, household_id: str, user_id: str) -> None:
        await s.execute(
            update(Invite)
            .where(Invite.household_id == household_id, Invite.created_by == user_id, Invite.revoked_at.is_(None))
            .values(revoked_at=self._clock())
        )

    # ------------------------------------------------------------------ household

    async def get_household(self, household_id: str) -> HouseholdView:
        async with self._session_factory() as s:
            household = await s.get(Household, household_id)
            if household is None:
                raise NotFound("Household not found")
            members = (
                await s.scalars(select(User).where(User.household_id == household_id).order_by(User.created_at))
            ).all()
            return HouseholdView(household, list(members))

    # Any member may change the household settings (including `llm_cleanup`): the model has no owner/admin role, all
    # members are equal. The Claude API cost is bounded by `LLM_CALLS_PER_HOUSEHOLD_PER_DAY` and the line caps instead,
    # and personal access tokens can't reach this (app sessions only).
    async def update_household(
        self,
        household_id: str,
        *,
        name: str | None = None,
        staples: Sequence[str] | None = None,
        llm_cleanup: bool | None = None,
    ) -> HouseholdView:
        values: dict[str, object] = {}
        if name is not None:
            values["name"] = name
        if staples is not None:
            values["staples_json"] = json.dumps(clean_staples(staples))
        if llm_cleanup is not None:
            values["llm_cleanup"] = llm_cleanup
        if values:
            async with self._session_factory() as s, s.begin():
                await s.execute(update(Household).where(Household.id == household_id).values(**values))
        return await self.get_household(household_id)

    # ------------------------------------------------------------------ invites

    async def create_invite(self, household_id: str, user_id: str) -> Invite:
        now = self._clock()
        async with self._session_factory() as s, s.begin():
            while True:
                code = new_invite_code()
                if await s.get(Invite, code) is None:
                    break
            invite = Invite(
                code=code,
                household_id=household_id,
                created_by=user_id,
                expires_at=now + INVITE_TTL,
                created_at=now,
            )
            s.add(invite)
            return invite

    async def list_invites(self, household_id: str) -> list[Invite]:
        async with self._session_factory() as s:
            rows = await s.scalars(
                select(Invite)
                .where(
                    Invite.household_id == household_id,
                    Invite.revoked_at.is_(None),
                    Invite.expires_at > self._clock(),
                )
                .order_by(Invite.created_at)
            )
            return list(rows.all())

    async def revoke_invite(self, household_id: str, code: str) -> None:
        async with self._session_factory() as s, s.begin():
            result = await s.execute(
                update(Invite)
                .where(
                    Invite.code == normalize_invite_code(code),
                    Invite.household_id == household_id,
                    Invite.revoked_at.is_(None),
                )
                .values(revoked_at=self._clock())
            )
            if rowcount(result) == 0:
                raise NotFound("Invite not found")

    async def invite_landing(self, code: str) -> tuple[Invite, Household] | None:
        """For the public `/invite/{code}` page: the invite and household name if the invite is usable."""
        async with self._session_factory() as s:
            invite = await find_valid_invite(s, code, self._clock())
            if invite is None:
                return None
            household = await s.get(Household, invite.household_id)
            return (invite, household) if household else None
