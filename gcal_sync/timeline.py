"""A Timeline is a set of events on a calendar.

A timeline can be used to iterate over all events, including expanded
recurring events. A timeline also supports methods to scan ranges of events
like returning all events happening today or after a specific date.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Self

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
from ical.types.duration import add_duration
from ical.types.recur import Recur

from .model import (
    DateOrDatetime,
    Event,
    EventStatusEnum,
    Recurrence,
    SyntheticEventId,
)

__all__ = ["Timeline"]

type _DateValue = datetime.date | datetime.datetime


# Prototype of the proposed generic recurring timeline API for ical.timeline
# (https://github.com/allenporter/ical/issues/1132). Once available in ical,
# replace these definitions with imports from ical.timeline.
@dataclass(frozen=True, slots=True)
class TimelineItem[T]:
    """A single non-recurring domain item for timeline construction."""

    start: _DateValue
    end: _DateValue
    item: T


@dataclass(frozen=True, slots=True)
class RecurringSeries[T, DateT: datetime.date = _DateValue]:
    """A recurring series of domain items for timeline construction."""

    dtstart: DateT
    duration: datetime.timedelta
    recur: Recur | Sequence[Recur]
    factory: Callable[[DateT, DateT], T]
    exdates: Sequence[_DateValue] = ()
    rdates: Sequence[_DateValue] = ()


def _normalize_rrule(rule: Recur) -> Recur:
    """Normalize timezone-aware non-UTC UNTIL values to UTC per RFC 5545 §3.3.10."""
    if isinstance(rule.until, datetime.datetime) and rule.until.utcoffset():
        try:
            until_utc = rule.until.astimezone(datetime.UTC)
        except OverflowError as err:
            raise ValueError(
                f"UNTIL value out of range when converted to UTC: {rule.until}"
            ) from err
        return rule.model_copy(update={"until": until_utc})
    return rule


def _make_series_adapter[T, DateT: datetime.date](
    series: RecurringSeries[T, DateT],
    tzinfo: datetime.tzinfo | None,
) -> Callable[[_DateValue], SortableItem[Timespan, T]]:
    """Create a lazy SortableItem adapter for occurrences of a RecurringSeries."""
    duration = series.duration
    factory: Callable[[Any, Any], T] = series.factory

    def adapt(dtstart: _DateValue) -> SortableItem[Timespan, T]:
        is_floating_dt = (
            isinstance(dtstart, datetime.datetime) and dtstart.tzinfo is None
        )
        ts_end = add_duration(dtstart, duration, tzinfo)
        dtend: _DateValue = (
            ts_end.replace(tzinfo=None)
            if is_floating_dt and isinstance(ts_end, datetime.datetime)
            else ts_end
        )
        return LazySortableItem(
            Timespan.of(dtstart, ts_end, tzinfo),
            lambda: factory(dtstart, dtend),
        )

    return adapt


def _build_timeline_iterable[T](
    series: Iterable[RecurringSeries[T, Any]] = (),
    *,
    items: Iterable[TimelineItem[T]] = (),
    tzinfo: datetime.tzinfo | None = None,
) -> Iterable[SortableItem[Timespan, T]]:
    """Build the merged, seekable sortable-item iterable for a timeline."""
    iters: list[Iterable[SortableItem[Timespan, T]]] = []

    standalone_list = list(items)
    if standalone_list:

        def sortable_items() -> Iterable[SortableItem[Timespan, T]]:
            for entry in standalone_list:
                yield SortableItemValue(
                    Timespan.of(entry.start, entry.end, tzinfo),
                    entry.item,
                )

        iters.append(SortedItemIterable(sortable_items, tzinfo))

    for entry in series:
        if entry.duration < datetime.timedelta(0):
            continue
        raw_rules = (
            [entry.recur] if isinstance(entry.recur, Recur) else list(entry.recur)
        )
        rrules = [_normalize_rrule(rule) for rule in raw_rules]
        rdate: list[Any] = list(entry.rdates)
        recur_iter = Recurrences.model_construct(
            rrule=rrules,
            rdate=rdate,
            exdate=list(entry.exdates),
        ).as_rrule(entry.dtstart)
        iters.append(
            RecurIterable(
                _make_series_adapter(entry, tzinfo),
                recur_iter,
                duration=entry.duration,
            )
        )

    if not iters:
        return SortedItemIterable.from_sorted([], tzinfo)
    if len(iters) == 1:
        return iters[0]
    return MergedIterable(iters)


def recurring_timeline[T](
    series: Iterable[RecurringSeries[T, Any]] = (),
    *,
    items: Iterable[TimelineItem[T]] = (),
    tzinfo: datetime.tzinfo | None = None,
) -> SortableItemTimeline[T]:
    """Build a timeline from recurring series and optional standalone items."""
    return SortableItemTimeline(
        _build_timeline_iterable(series, items=items, tzinfo=tzinfo),
        tzinfo,
    )


class Timeline(SortableItemTimeline[Event]):
    """A set of events on a calendar.

    A timeline is created by the local sync API and not instantiated directly.
    """

    @classmethod
    def from_recurrences(
        cls,
        series: Iterable[RecurringSeries[Event, Any]] = (),
        *,
        items: Iterable[TimelineItem[Event]] = (),
        tzinfo: datetime.tzinfo | None = None,
    ) -> Self:
        """Build a timeline from recurring series and optional standalone items."""
        return cls(
            _build_timeline_iterable(series, items=items, tzinfo=tzinfo),
            tzinfo,
        )


def _make_recurring_event(
    event: Event,
    dtstart: datetime.date | datetime.datetime,
    dtend: datetime.date | datetime.datetime,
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


def calendar_timeline(
    events: list[Event], tzinfo: datetime.tzinfo = datetime.UTC
) -> Timeline:
    """Create a timeline for events on a calendar, including recurrence."""
    items: list[TimelineItem[Event]] = []
    recurring: list[tuple[Event, Recurrence]] = []
    recurring_skip: dict[str, set[datetime.date | datetime.datetime]] = {}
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
            items.append(TimelineItem(event.start.value, event.end.value, event))

    series: list[RecurringSeries[Event]] = []
    for event, recur in recurring:
        skip = recurring_skip.get(event.id or "")
        exdates = list(dict.fromkeys((*recur.exdate, *(skip or ()))))
        series.append(
            RecurringSeries(
                dtstart=event.start.value,
                duration=event.computed_duration,
                recur=recur.rrule,
                factory=partial(_make_recurring_event, event),
                exdates=exdates,
                rdates=recur.rdate,
            )
        )

    return Timeline.from_recurrences(series, items=items, tzinfo=tzinfo)
