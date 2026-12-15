from datetime import date

import pytest
from pydantic import ValidationError

from app.main import BookingCreate


def test_booking_uses_a_calendar_date():
    booking = BookingCreate(room_id="room-id", title="Planning", booking_date=date(2026, 12, 15))
    assert booking.booking_date == date(2026, 12, 15)


def test_booking_rejects_time_fields():
    with pytest.raises(ValidationError):
        BookingCreate(room_id="room-id", title="Planning", booking_date="2026-12-15", start="2026-12-15T09:00:00Z")
