from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.main import BookingCreate


def test_booking_requires_timezone_aware_times():
    with pytest.raises(ValidationError):
        BookingCreate(
            room_id="room-id",
            title="Planning",
            booked_by="Sam",
            start=datetime(2026, 12, 14, 9),
            end=datetime(2026, 12, 14, 10),
        )


def test_booking_normalizes_times_to_utc():
    booking = BookingCreate(
        room_id="room-id",
        title="Planning",
        booked_by="Sam",
        start=datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        end=datetime(2026, 12, 14, 10, tzinfo=timezone.utc),
    )
    assert booking.start.utcoffset().total_seconds() == 0
