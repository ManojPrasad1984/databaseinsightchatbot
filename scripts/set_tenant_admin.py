"""Promote or demote one existing user within a specified tenant."""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import text, update

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.infrastructure.database.engine import create_database_engine
from app.infrastructure.database.models import User


async def set_admin(tenant_id: UUID, user_id: UUID, enabled: bool) -> None:
    engine = create_database_engine()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                {"tenant_id": str(tenant_id)},
            )
            result = await connection.execute(
                update(User.__table__)
                .where(
                    User.__table__.c.id == user_id,
                    User.__table__.c.tenant_id == tenant_id,
                    User.__table__.c.is_active.is_(True),
                )
                .values(is_tenant_admin=enabled)
            )
        if result.rowcount != 1:
            raise SystemExit("No active user matched both supplied IDs; no role was changed.")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, type=UUID)
    parser.add_argument("--user-id", required=True, type=UUID)
    parser.add_argument("--revoke", action="store_true", help="Remove tenant admin access.")
    args = parser.parse_args()
    asyncio.run(set_admin(args.tenant_id, args.user_id, not args.revoke))
    print("Tenant administrator access updated for the specified active user.")


if __name__ == "__main__":
    main()
