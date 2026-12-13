"""Idempotent Prisma database seed script for Alpha Butler."""

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def _ensure_venv_python() -> None:
    """Re-exec inside project .venv if invoked via a global Python interpreter."""
    try:
        import prisma  # noqa: F401
        return
    except ImportError:
        project_root = Path(__file__).resolve().parent.parent
        candidates = [
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / ".venv" / "bin" / "python",
        ]
        for candidate in candidates:
            if candidate.exists() and Path(sys.executable).resolve() != candidate.resolve():
                os.execv(str(candidate), [str(candidate), __file__, *sys.argv[1:]])
        raise


_ensure_venv_python()

from prisma import Prisma  # noqa: E402
from prisma.enums import RoomStatus, StaffRole  # noqa: E402

STAFF_SEED: list[tuple[str, StaffRole]] = [
    ("Elena", StaffRole.ATTENDANT),
    ("Marcus", StaffRole.ATTENDANT),
    ("Priya", StaffRole.SUPERVISOR),
]

ROOM_NUMBERS: list[str] = [str(num) for num in range(101, 111)]

ROOM_STATUS_OVERRIDES: dict[str, RoomStatus] = {
    "101": RoomStatus.DIRTY,
    "102": RoomStatus.OCCUPIED,
    "104": RoomStatus.DIRTY,
}


async def seed() -> None:
    """Seed 3 staff members and 10 rooms (101-110) matching Phase 2 initial state."""
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    db = Prisma()
    await db.connect()

    try:
        existing_staff = await db.staff.find_many()
        staff_by_name = {member.name: member for member in existing_staff}

        for name, role in STAFF_SEED:
            existing = staff_by_name.get(name)
            if existing is None:
                await db.staff.create(data={"name": name, "role": role})
            elif existing.role != role:
                await db.staff.update(where={"id": existing.id}, data={"role": role})

        for number in ROOM_NUMBERS:
            floor = int(number[0])
            status = ROOM_STATUS_OVERRIDES.get(number, RoomStatus.READY)
            await db.room.upsert(
                where={"number": number},
                data={
                    "create": {
                        "number": number,
                        "floor": floor,
                        "status": status,
                        "isArrivingToday": False,
                    },
                    "update": {
                        "floor": floor,
                        "status": status,
                        "isArrivingToday": False,
                        "assignedToId": None,
                        "lastBookingEventAt": None,
                    },
                },
            )

        total_rooms = await db.room.count()
        total_staff = await db.staff.count()
        print(f"Seed complete: {total_rooms} rooms, {total_staff} staff members.")
    finally:
        await db.disconnect()


if __name__ == "__main__":
    asyncio.run(seed())
