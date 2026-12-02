from datetime import timedelta

import pytest

from calendar_mcp.service import CalendarError
from tests.conftest import next_monday


def iso(dt):
    return dt.isoformat(timespec="minutes")


def test_book_and_list(service):
    start = next_monday(10)
    appt = service.book("a", "Alice Martin", iso(start))
    page = service.list_appointments("a", iso(start - timedelta(days=1)), iso(start + timedelta(days=1)))
    assert page["total"] == 1
    assert page["items"][0] == appt.to_summary()


def test_double_booking_is_refused(service):
    start = iso(next_monday(10))
    service.book("a", "Alice", start)
    with pytest.raises(CalendarError) as err:
        service.book("a", "Bob", start)
    assert err.value.code == "SLOT_TAKEN"
    assert "list_available_slots" in err.value.hint  # l'erreur guide le LLM


def test_same_slot_allowed_for_another_tenant(service):
    start = iso(next_monday(10))
    service.book("a", "Alice", start)
    assert service.book("b", "Bob", start).tenant_id == "b"


def test_tenant_cannot_see_or_modify_other_tenant(service):
    appt = service.book("a", "Alice", iso(next_monday(10)))
    for action in (
        lambda: service.get("b", appt.id),
        lambda: service.reschedule("b", appt.id, iso(next_monday(11))),
        lambda: service.cancel("b", appt.id),
    ):
        with pytest.raises(CalendarError) as err:
            action()
        assert err.value.code == "APPOINTMENT_NOT_FOUND"  # ne révèle pas l'existence
    assert service.get("a", appt.id).status == "confirmed"


@pytest.mark.parametrize("bad, code", [
    ("demain 10h", "INVALID_DATETIME"),
    ("2020-01-06T10:00", "SLOT_IN_PAST"),
])
def test_invalid_inputs(service, bad, code):
    with pytest.raises(CalendarError) as err:
        service.book("a", "Alice", bad)
    assert err.value.code == code


def test_outside_opening_hours_and_bad_slot(service):
    monday = next_monday(10)
    for start, code in [
        (monday.replace(hour=8), "OUTSIDE_OPENING_HOURS"),
        (monday.replace(hour=17, minute=45), "INVALID_SLOT"),
        (monday + timedelta(days=5), "OUTSIDE_OPENING_HOURS"),  # samedi
    ]:
        with pytest.raises(CalendarError) as err:
            service.book("a", "Alice", iso(start))
        assert err.value.code == code


def test_reschedule_and_cancel(service):
    appt = service.book("a", "Alice", iso(next_monday(10)))
    moved = service.reschedule("a", appt.id, iso(next_monday(14, 30)))
    assert moved.start.hour == 14 and moved.start.minute == 30
    assert service.cancel("a", appt.id).status == "cancelled"
    with pytest.raises(CalendarError) as err:
        service.reschedule("a", appt.id, iso(next_monday(15)))
    assert err.value.code == "APPOINTMENT_CANCELLED"


def test_available_slots_exclude_booked(service):
    monday = next_monday(9)
    service.book("a", "Alice", iso(monday))
    slots = service.available_slots("a", monday.date().isoformat(), limit=3)
    assert iso(monday) not in slots
    assert len(slots) == 3


def test_pagination_caps_page_size(service):
    monday = next_monday(9)
    for i in range(6):
        service.book("a", f"Client {i}", iso(monday + timedelta(minutes=30 * i)))
    rng = (iso(monday), iso(monday + timedelta(days=1)))
    first = service.list_appointments("a", *rng, page=1, page_size=4)
    second = service.list_appointments("a", *rng, page=2, page_size=4)
    assert (len(first["items"]), first["has_more"]) == (4, True)
    assert (len(second["items"]), second["has_more"]) == (2, False)
    assert service.list_appointments("a", *rng, page_size=10_000)["total"] == 6
