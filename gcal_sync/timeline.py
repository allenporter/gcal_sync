"""A Timeline is a set of events on a calendar.

A timeline can be used to iterate over all events, including expanded
recurring events. A timeline also supports methods to scan ranges of events
like returning all events happening today or after a specific date.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Iterable
from typing import Any

from ical.iter import (
    LazySortableItem,
    MergedIterable,
    RecurIterable,
    SortableItem,
    SortableItemTimeline,
    SortableItemValue,
    SortedItemIterable,
)
from ical.recurrence import Recurrences
from ical.timespan import Timespan

from .model import (
    DateOrDatetime,
    Event,
    EventStatusEnum,
    Recurrence,
    SyntheticEventId,
)

__all__ = ["Timeline"]

type _DateValue = datetime.date | datetime.datetime


class Timeline(SortableItemTimeline[Event]):
    """A set of events on a calendar.

    A timeline is created by the local sync API and not instantiated directly.
    """

    def __init__(
        self,
        iterable: Iterable[SortableItem[Timespan, Event]],
        tzinfo: datetime.tzinfo | None = None,
    ) -> None:
        super().__init__(iterable, tzinfo)


def _add_duration(dtstart: _DateValue, duration: datetime.timedelta) -> _DateValue:
    """Add duration to dtstart using elapsed UTC time for aware datetimes."""
    if isinstance(dtstart, datetime.datetime) and dtstart.tzinfo is not None:
        return (dtstart.astimezone(datetime.UTC) + duration).astimezone(dtstart.tzinfo)
    return dtstart + duration


def _make_recurring_event(
    event: Event,
    dtstart: _DateValue,
    dtend: _DateValue,
) -> Event:
    """Create a synthetic Event instance for a single recurrence occurrence."""
    if not event.id:
        raise ValueError("Expected event to have event id")
    event_id = SyntheticEventId.of(event.id, dtstart)
    return event.model_copy(
        deep=True,
        update={
            "start": DateOrDatetime.parse(dtstart),
            "end": DateOrDatetime.parse(dtend),
            "id": event_id.event_id,
            "original_start_time": event.start,
            "recurring_event_id": event.id,
        },
    )


def _make_recur_adapter(
    event: Event,
    duration: datetime.timedelta,
    tzinfo: datetime.tzinfo | None,
) -> Callable[[_DateValue], SortableItem[Timespan, Event]]:
    """Create a lazy SortableItem adapter for occurrences of a recurring Event."""

    def adapt(dtstart: _DateValue) -> SortableItem[Timespan, Event]:
        dtend = _add_duration(dtstart, duration)
        return LazySortableItem(
            Timespan.of(dtstart, dtend, tzinfo),
            lambda: _make_recurring_event(event, dtstart, dtend),
        )

    return adapt


def calendar_timeline(
    events: list[Event], tzinfo: datetime.tzinfo = datetime.UTC
) -> Timeline:
    """Create a timeline for events on a calendar, including recurrence."""
    normal_events: list[Event] = []
    recurring: list[tuple[Event, Recurrence]] = []
    recurring_skip: dict[str, set[_DateValue]] = {}
    for event in events:
        if event.recurring_event_id and event.original_start_time:
            # The API returned a one-off instance of a recurring event. Keep track
            # of the original start time which is used to filter out from the
            # recurrence. The one-off is handled below.
            recurring_skip.setdefault(event.recurring_event_id, set()).add(
                event.original_start_time.value
            )

        if event.status == EventStatusEnum.CANCELLED:
            continue
        if event.recurrence and (recur := event.recur):
            recurring.append((event, recur))
        else:
            normal_events.append(event)

    iters: list[Iterable[SortableItem[Timespan, Event]]] = []
    if normal_events:

        def sortable_items() -> Iterable[SortableItem[Timespan, Event]]:
            for event in normal_events:
                yield SortableItemValue(
                    Timespan.of(event.start.value, event.end.value, tzinfo),
                    event,
                )

        iters.append(SortedItemIterable(sortable_items, tzinfo))

    for event, recur in recurring:
        skip = recurring_skip.get(event.id or "")
        exdates = list(dict.fromkeys((*recur.exdate, *(skip or ()))))
        rdate: list[Any] = list(recur.rdate)
        recur_iter = Recurrences.model_construct(
            rrule=recur.rrule,
            rdate=rdate,
            exdate=exdates,
        ).as_rrule(event.start.value)
        duration = event.computed_duration
        iters.append(
            RecurIterable(
                _make_recur_adapter(event, duration, tzinfo),
                recur_iter,
                duration=duration,
            )
        )

    if not iters:
        return Timeline(SortedItemIterable.from_sorted([], tzinfo), tzinfo)
    if len(iters) == 1:
        return Timeline(iters[0], tzinfo)
    return Timeline(MergedIterable(iters), tzinfo)
