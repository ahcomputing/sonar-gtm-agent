"""Virtual clock for the simulated world.

``world/clock.py`` owns virtual time.  Nothing in ``world/`` may call
``datetime.now()``; every timestamp derives from the virtual clock.

``t0`` is fixed by the seed: ``datetime(2026, 1, 1, 8, 0) + timedelta(hours=seed % 720)``.
``advance(hours)`` moves time forward and returns the new virtual time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


class Clock:
    """Deterministic, seed-derived virtual clock.

    Parameters
    ----------
    seed : int
        The simulation seed.  ``t0`` is derived from it so the same seed
        always starts at the same virtual time.
    """

    def __init__(self, seed: int) -> None:
        self._now: datetime = (
            datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
            + timedelta(hours=seed % 720)
        )

    @property
    def now(self) -> datetime:
        """Current virtual time (UTC-aware)."""
        return self._now

    def advance(self, hours: float) -> datetime:
        """Move the clock forward by *hours* and return the new time."""
        self._now += timedelta(hours=hours)
        return self._now
