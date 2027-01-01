"""Library for data model for local calendar objects.

This library contains [pydantic](https://pydantic-docs.helpmanual.io/) models
for the Google Calendar API data model. These objects support all methods for
parsing and serialization supported by pydnatic.
"""

from __future__ import annotations

import datetime
import logging
import zoneinfo
from collections.abc import Iterable
from enum import Enum
from functools import cache
from typing import Any, Self

from ical.exceptions import CalendarParseError
from ical.recurrence import Recurrences
from ical.timespan import Timespan
from ical.types.recur import Frequency, Recur
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from .exceptions import CalendarParseException

__all__ = [
    "Calendar",
    "Event",
    "DateOrDatetime",
    "EventStatusEnum",
    "EventTypeEnum",
    "VisibilityEnum",
    "ResponseStatus",
    "Attendee",
    "Reminders",
    "ReminderOverride",
    "ReminderMethod",
    "AccessRole",
    "CalendarBasic",
    "ColorDefinition",
    "Colors",
    "EventLabel",
    "LabelProperties",
]

_LOGGER = logging.getLogger(__name__)


DATE_STR_FORMAT = "%Y-%m-%d"
EVENT_FIELDS = (
    "id,iCalUID,summary,start,end,description,location,colorId,eventLabelId,"
    "transparency,status,eventType,visibility,attendees,attendeesOmitted,"
    "recurrence,recurringEventId,originalStartTime,reminders"
)
MIDNIGHT = datetime.time()
ID_DELIM = "_"
RESOURCE_ID_SUFFIX = "@resource.calendar.google.com"


_AVAILABLE_TIMEZONES = zoneinfo.available_timezones()


@cache
def _create_zoneinfo(tz: str) -> zoneinfo.ZoneInfo:
    """Create a zoneinfo object for the given timezone."""
    if tz not in _AVAILABLE_TIMEZONES:
        raise zoneinfo.ZoneInfoNotFoundError(f"Timezone '{tz}' not available")
    return zoneinfo.ZoneInfo(tz)


# Pre-load all timezones to avoid blocking calls in async methods later. Catch
# any exceptions and make this best effort.
for tz in _AVAILABLE_TIMEZONES:
    try:
        _create_zoneinfo(tz)
    except zoneinfo.ZoneInfoNotFoundError:
        pass


class AccessRole(str, Enum):
    """The effective access role of the caller."""

    FREE_BUSY_READER = "freeBusyReader"
    """Provides read access to free/busy information."""

    READER = "reader"
    """Provides read access to the calendar."""

    WRITER = "writer"
    """Provides read and write access to the calendar."""

    OWNER = "owner"
    """Provides ownership of the calendar."""

    WRITER_WITHOUT_PRIVATE_ACCESS = "writerWithoutPrivateAccess"
    """Provides read and write access to the calendar without private event details."""

    UNKNOWN = "unknown"
    """An unknown access role."""

    @property
    def is_writer(self) -> bool:
        """Return if this role can create, delete, update events."""
        return self in (
            AccessRole.WRITER,
            AccessRole.OWNER,
            AccessRole.WRITER_WITHOUT_PRIVATE_ACCESS,
        )


def _raise_parse_exception(
    component: str, err: ValidationError
) -> CalendarParseException:
    """Raise a CalendarParseException for the given component and error."""
    message = [f"Failed to parse calendar {component} component"]
    for error in err.errors():
        if msg := error.get("msg"):
            message.append(msg)
    error_str = ": ".join(message)
    return CalendarParseException(error_str, detailed_error=str(err))


def _remove_self_fields(values: dict[str, Any]) -> dict[str, Any]:
    """Rename any 'self' fields from all child values of the dictionary."""
    if "self" in values:
        values["is_self"] = values["self"]
        del values["self"]

    # Mutate any children with "self" fields
    updates = {}
    for k, v in values.items():
        if isinstance(v, dict):
            updates[k] = _remove_self_fields(v)
        elif isinstance(v, list) and len(v) > 0 and isinstance(v[0], dict):
            updates[k] = [_remove_self_fields(item) for item in v]
    values.update(updates)

    return values


class CalendarBaseModel(BaseModel):
    """Base class for calendar models."""

    def __init__(self, **data: Any) -> None:
        """Initialize the model."""
        try:
            super().__init__(**data)
        except ValidationError as err:
            raise _raise_parse_exception(self.__class__.__name__.upper(), err) from err

    @model_validator(mode="before")
    @classmethod
    def _remove_self(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Rename any 'self' fields from all child values of the dictionary."""
        return _remove_self_fields(values)


class Calendar(CalendarBaseModel):
    """Metadata associated with a calendar from the CalendarList API."""

    id: str
    """Identifier of the calendar."""

    summary: str = ""
    """Title of the calendar."""

    description: str | None = None
    """Description of the calendar."""

    location: str | None = None
    """Geographic location of the calendar as free-form text."""

    timezone: str | None = Field(alias="timeZone", default=None)
    """The time zone of the calendar."""

    access_role: AccessRole = Field(alias="accessRole")
    """The effective access role that the authenticated user has on the calendar."""

    selected: bool = False
    """Whether the calendar content shows up in the calendar UI."""

    primary: bool = False
    """Whether the calendar is the primary calendar of the authenticated user."""

    background_color: str | None = Field(alias="backgroundColor", default=None)
    """The main color of the calendar in the hexadecimal format "#0088aa"."""

    foreground_color: str | None = Field(alias="foregroundColor", default=None)
    """The foreground color of the calendar in the hexadecimal format "#ffffff"."""

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _adjust_unknown_access_role(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Validate the access role."""
        key = "accessRole" if "accessRole" in values else "access_role"
        if (
            (access_role := values.get(key))
            and isinstance(access_role, str)
            and access_role not in [member.value for member in AccessRole]
        ):
            _LOGGER.debug("Unknown access role: %s", access_role)
            values[key] = AccessRole.UNKNOWN
        return values


class ColorDefinition(CalendarBaseModel):
    """A single color definition used by a `Calendar` or `Event`."""

    background: str
    """The background color in the hexadecimal format "#0088aa"."""

    foreground: str
    """The foreground color that can be used to write on top of the background color, in the hexadecimal format "#ffffff"."""


class Colors(CalendarBaseModel):
    """The set of colors defined for `Calendar` and `Event` entities.

    Returned by `GoogleCalendarService.async_get_colors`. Use the `calendar_id`
    of a `Calendar` or the `color_id` of an `Event` as the key into `calendar`
    or `event` respectively to resolve the hexadecimal color values.
    """

    updated: datetime.datetime | None = None
    """Last modification time of the color palette, as a RFC3339 timestamp."""

    calendar: dict[str, ColorDefinition] = Field(default_factory=dict)
    """A map from a `Calendar` colorId to its `ColorDefinition`."""

    event: dict[str, ColorDefinition] = Field(default_factory=dict)
    """A map from an `Event` `color_id` to its `ColorDefinition`."""


class EventLabel(CalendarBaseModel):
    """A custom event color label defined on a calendar.

    Part of the newer `eventLabelId`-based color mechanism that supersedes
    the older index-based `Event.color_id`/`colors` API mechanism, giving
    calendars up to 200 custom colors instead of a fixed shared palette.
    """

    id: str
    """Identifier for this label, referenced by an Event's `event_label_id`."""

    background_color: str = Field(alias="backgroundColor")
    """The background color for this label, in the hexadecimal format "#0088aa"."""

    name: str | None = None
    """A human readable name for this label, e.g. "Work" or "Personal"."""

    model_config = ConfigDict(populate_by_name=True)


class LabelProperties(CalendarBaseModel):
    """The set of custom event labels defined on a calendar."""

    event_labels: list[EventLabel] = Field(alias="eventLabels", default_factory=list)
    """The custom event color labels available on this calendar."""

    model_config = ConfigDict(populate_by_name=True)


class CalendarBasic(CalendarBaseModel):
    """Metadata associated with a calendar from the Get API."""

    id: str
    """Identifier of the calendar."""

    summary: str = ""
    """Title of the calendar."""

    description: str | None = None
    """Description of the calendar."""

    location: str | None = None
    """Geographic location of the calendar as free-form text."""

    timezone: str | None = Field(alias="timeZone", default=None)
    """The time zone of the calendar."""

    label_properties: LabelProperties | None = Field(
        alias="labelProperties", default=None
    )
    """The calendar's custom event color labels, if any are defined.

    Use an `Event.event_label_id` as the key into this to resolve a hex
    background color, preferring it over the older `Event.color_id`/
    `GoogleCalendarService.async_get_colors` mechanism when both are present.
    """

    model_config = ConfigDict(populate_by_name=True)


class DateOrDatetime(CalendarBaseModel):
    """A date or datetime."""

    date: datetime.date | None = Field(default=None)
    """The date, in the format "yyyy-mm-dd", if this is an all-day event."""

    date_time: datetime.datetime | None = Field(alias="dateTime", default=None)
    """The time, as a combined date-time value."""

    # Note: timezone is only used for creating new events
    timezone: str | None = Field(alias="timeZone", default=None)
    """The time zone in which the time is specified."""

    @classmethod
    def parse(cls, value: datetime.date | datetime.datetime) -> DateOrDatetime:
        """Create a DateOrDatetime from a raw date or datetime value."""
        if isinstance(value, datetime.datetime):
            return cls(dateTime=value)
        return cls(date=value)

    @property
    def value(self) -> datetime.date | datetime.datetime:
        """Return either a datetime or date representing the Datetime.

        This only replace tzinfo/offset in the datetime when the API response
        did not specify one separately, preferring the offset specified in the
        event response.
        """
        if self.date is not None:
            return self.date
        if self.date_time is not None:
            if self.timezone is not None:
                # Always use the timezone when there isn't one, otherwise only
                # override when using to start recurring events. Otherwise, just
                # use the simple offset specified in the event.
                try:
                    use_tzinfo = _create_zoneinfo(self.timezone)
                except zoneinfo.ZoneInfoNotFoundError:
                    _LOGGER.debug("Timezone '%s' not found; ignoring", self.timezone)
                    return self.date_time
                if self.date_time.tzinfo is None:
                    return self.date_time.replace(tzinfo=use_tzinfo)
                return self.date_time.astimezone(tz=use_tzinfo)
            return self.date_time
        raise ValueError("Datetime has invalid state with no date or date_time")

    def normalize(self, tzinfo: datetime.tzinfo | None = None) -> datetime.datetime:
        """Convert date or datetime to a value that can be used for comparison."""
        value = self.value
        if not isinstance(value, datetime.datetime):
            value = datetime.datetime.combine(value, MIDNIGHT)
        if value.tzinfo is None:
            value = value.replace(tzinfo=(tzinfo if tzinfo else datetime.UTC))
        return value

    @model_validator(mode="after")
    def _check_date_or_datetime(self) -> Self:
        """Validate the date or datetime fields are set properly."""
        if not self.date and not self.date_time:
            raise ValueError("Unexpected missing date or dateTime value")
        # Truncate microseconds for datetime serialization back to json
        if datetime_value := self.date_time:
            if isinstance(datetime_value, datetime.datetime):
                self.date_time = datetime_value.replace(microsecond=0)
        elif self.timezone:
            raise ValueError("Timezone with date (only) not supported")
        return self

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class EventStatusEnum(str, Enum):
    "Status of the event."

    CONFIRMED = "confirmed"
    """The event is confirmed."""

    TENTATIVE = "tentative"
    """The event is tentatively confirmed."""

    CANCELLED = "cancelled"
    """The event is cancelled (deleted)."""


class EventTypeEnum(str, Enum):
    """Type of the event."""

    DEFAULT = "default"
    """A regular event or not further specified."""

    OUT_OF_OFFICE = "outOfOffice"
    """An out-of-office event."""

    FOCUS_TIME = "focusTime"
    """A focus-time event."""

    WORKING_LOCATION = "workingLocation"
    """A working location event."""

    FROM_GMAIL = "fromGmail"
    """An event from Gmail."""

    BIRTHDAY = "birthday"
    """A special all-day event with an annual recurrence."""

    UNKNOWN = "unknown"
    """An unknown event type."""


class VisibilityEnum(str, Enum):
    """Visibility of the event."""

    DEFAULT = "default"
    """Uses the default visibility for events on the calendar."""

    PUBLIC = "public"
    """The event is public and event details are visible to all readers."""

    PRIVATE = "private"  # Same as confidential
    """The event is private and only event attendees may view event details."""


class ResponseStatus(str, Enum):
    """The attendee's response status."""

    NEEDS_ACTION = "needsAction"
    """The attendee has not responded to the invitation (recommended for new events)."""

    DECLINED = "declined"
    """The attendee has declined the invitation."""

    TENTATIVE = "tentative"
    """The attendee has tentatively accepted the invitation."""

    ACCEPTED = "accepted"
    """The attendee has accepted the invitation."""


class Attendee(CalendarBaseModel):
    """An attendee of an event."""

    id: str | None = None
    """The attendee's Profile ID, if available."""

    email: str = ""
    """The attendee's email address, if available."""

    display_name: str | None = Field(alias="displayName", default=None)
    """The attendee's name, if available."""

    optional: bool = False
    """Whether this is an optional attendee."""

    is_self: bool = False
    """Whether this entry represents the calendar on which this copy of the event appears."""

    comment: str | None = None
    """The attendee's response comment."""

    organizer: bool = False
    """Whether the attendee is the organizer of the event."""

    resource: bool = False
    """Whether the attendee is a resource."""

    response_status: ResponseStatus = Field(
        alias="responseStatus", default=ResponseStatus.NEEDS_ACTION
    )
    """The attendee's response status."""

    model_config = ConfigDict(populate_by_name=True)


class SyntheticEventId:
    """Used to generate a event ids for synthetic recurring events.

    A `gcal_sync.timeline.Timeline` will create synthetic events for each instance
    of a recurring event. The API returns the original event id of the underlying
    event as `recurring_event_id`. This class is used to create the synthetic
    unique `event_id` that includes the date or datetime value of the event instance.

    This class does not generate values in the `recurring_event_id` field.
    """

    def __init__(
        self, event_id: str, dtstart: datetime.date | datetime.datetime
    ) -> None:
        self._event_id = event_id
        self._dtstart = dtstart

    @classmethod
    def of(  # pylint: disable=invalid-name]
        cls,
        event_id: str,
        dtstart: datetime.date | datetime.datetime,
    ) -> SyntheticEventId:
        """Create a SyntheticEventId based on the event instance."""
        return SyntheticEventId(event_id, dtstart)

    @classmethod
    def parse(cls, synthetic_event_id: str) -> SyntheticEventId:
        """Parse a SyntheticEventId from the event id string."""
        parts = synthetic_event_id.rsplit(ID_DELIM, maxsplit=1)
        if len(parts) != 2:
            raise ValueError(
                f"id was not a valid synthetic_event_id: {synthetic_event_id}"
            )
        dtstart: datetime.date | datetime.datetime
        if len(parts[1]) != 8:
            if len(parts[1]) == 0 or parts[1][-1] != "Z":
                raise ValueError(
                    f"SyntheticEventId had invalid date/time or timezone: "
                    f"{synthetic_event_id}"
                )

            dtstart = datetime.datetime.strptime(
                parts[1][:-1], "%Y%m%dT%H%M%S"
            ).replace(tzinfo=datetime.UTC)
        else:
            dtstart = (
                datetime.datetime.strptime(parts[1], "%Y%m%d")
                .replace(tzinfo=datetime.UTC)
                .date()
            )
        return SyntheticEventId(parts[0], dtstart)

    @classmethod
    def is_valid(cls, synthetic_event_id: str) -> bool:
        """Return true if the value is a valid SyntheticEventId string."""
        try:
            cls.parse(synthetic_event_id)
        except ValueError:
            return False
        return True

    @property
    def event_id(self) -> str:
        """Return the string value of the new event id."""
        if isinstance(self._dtstart, datetime.datetime):
            utc = self._dtstart.astimezone(datetime.UTC)
            return f"{self._event_id}{ID_DELIM}{utc.strftime('%Y%m%dT%H%M%SZ')}"
        return f"{self._event_id}{ID_DELIM}{self._dtstart.strftime('%Y%m%d')}"

    @property
    def original_event_id(self) -> str:
        """Return the underlying/original event id."""
        return self._event_id

    @property
    def dtstart(self) -> datetime.date | datetime.datetime:
        """Return the date value for the event id."""
        return self._dtstart


class Recurrence(BaseModel):
    """A pydantic model that captures the objects in a Google Calendar recurrence."""

    rrule: list[Recur] = Field(default_factory=list)
    """A recurrence rule specification.

    Defines a rule for specifying a repeated event. The recurrence set is the complete
    set of recurrence instances for a calendar component (based on rrule, rdate,
    exdate).

    The recurrence set is generated by gathering the rrule and rdate properties then
    excluding any times specified by exdate. The recurrence is generated with
    the dtstart property defining the first instance of the recurrence set.

    Typically a dtstart should be specified with a date local time and timezone to
    make sure all instances have the same start time regardless of time zone changing.
    """

    rdate: list[datetime.datetime | datetime.date] = Field(default_factory=list)
    """Defines the list of date/time values for recurring events.

    Can appear along with the rrule property to define a set of repeating
    occurrences of the event. The recurrence set is the complete set of recurrence
    instances for a calendar component (based on rrule, rdate, exdate). The recurrence
    set is generated by gathering the rrule and rdate properties then excluding
    any times specified by exdate.
    """

    exdate: list[datetime.datetime | datetime.date] = Field(default_factory=list)
    """Defines the list of exceptions for recurring events.

    The exception dates are used in computing the recurrence set. The recurrence set is
    the complete set of recurrence instances for a calendar component (based on
    rrule, rdate, exdate). The recurrence set is generated by gathering the rrule
    and rdate properties then excluding any times specified by exdate.
    """

    @classmethod
    def from_recurrence(cls, recurrence: list[str]) -> Recurrence:
        """Parse a Recurrence object form calendar API list of recurrence rules."""
        try:
            recurrences = Recurrences.from_basic_contentlines(recurrence)
        except ValidationError as err:
            raise _raise_parse_exception(cls.__name__.upper(), err) from err
        try:
            return cls(
                rrule=recurrences.rrule,
                # Google Calendar does not support period objects in RDATE
                rdate=[
                    x
                    for x in recurrences.rdate
                    if isinstance(x, (datetime.datetime, datetime.date))
                ],
                exdate=recurrences.exdate,
            )
        except ValidationError as err:
            raise _raise_parse_exception(cls.__name__.upper(), err) from err

    def as_rrule(
        self, dtstart: datetime.date | datetime.datetime
    ) -> Iterable[datetime.date | datetime.datetime]:
        """Return the set of recurrences as a rrule that emits start times."""
        rdate: list[Any] = self.rdate
        return Recurrences.model_construct(
            rrule=self.rrule,
            rdate=rdate,
            exdate=self.exdate,
        ).as_rrule(dtstart)

    def as_recurrence(self) -> list[str]:
        """Serialize the recurrence rule as an API string."""
        rdate: list[Any] = self.rdate
        return Recurrences(
            rrule=self.rrule,
            rdate=rdate,
            exdate=self.exdate,
        ).ics()

    model_config = ConfigDict(validate_assignment=True, populate_by_name=True)


class ReminderMethod(str, Enum):
    """The method to use to send a reminder."""

    EMAIL = "email"
    """Reminders are sent via email."""

    POPUP = "popup"
    """Reminders are sent via a UI popup."""


class ReminderOverride(CalendarBaseModel):
    """Reminder settings to use instead of calendar default."""

    method: ReminderMethod
    """The method used by this reminder."""

    minutes: int
    """Number of minutes before the start of the event to trigger."""


class Reminders(CalendarBaseModel):
    """Information about the event's reminders for the authenticated user."""

    use_default: bool = Field(alias="useDefault", default=True)

    overrides: list[ReminderOverride] = Field(default_factory=list)
    """Reminders to use instead of the default reminders.

    If the event doesn't use the default reminders, this lists the reminders
    specific to the event, or, if not set, indicates that no reminders are
    set for this event. The maximum number of override reminders is 5.
    """

    model_config = ConfigDict(populate_by_name=True)


class Event(CalendarBaseModel):
    """A single event on a calendar."""

    id: str | None = None
    """Opaque identifier of the event."""

    ical_uuid: str | None = Field(alias="iCalUID", default=None)
    """Event unique identifier as defined in RFC5545.

    Note that the iCalUID and the id are not identical. One difference in
    their semantics is that in recurring events, all occurrences of one event
    have different ids while they all share the same iCalUIDs.
    """

    summary: str = ""
    """Title of the event."""

    start: DateOrDatetime
    """The (inclusive) start time of the event."""

    end: DateOrDatetime
    """The (exclusive) end time of the event."""

    description: str | None = None
    """Description of the event, which can contain HTML."""

    location: str | None = None
    """Geographic location of the event as free-form text."""

    color_id: str | None = Field(alias="colorId", default=None)
    """The color of the event.

    This is an id referring to an entry in the `event` section of the response
    returned by `GoogleCalendarService.async_get_colors`, which contains the
    corresponding hexadecimal background and foreground color values.

    This is superseded by `event_label_id` when present; see `event_label_id`.
    """

    event_label_id: str | None = Field(alias="eventLabelId", default=None)
    """The custom color label assigned to the event, if any.

    Supersedes `color_id`. This is an id referring to an entry in the calendar's
    own `CalendarBasic.label_properties.event_labels` (see
    `GoogleCalendarService.async_get_calendar`), which contains the
    corresponding hexadecimal background color. Prefer this over `color_id`
    when both are present.
    """

    transparency: str = Field(default="opaque")
    """Whether the event blocks time on the calendar.

    Will either be `opaque` which means the calendar does block time on the
    calendar or `transparent` which means it does not block time on the calendar.
    """

    status: EventStatusEnum = EventStatusEnum.CONFIRMED
    """Status of the event.

    Note that deleted events are only returned in some scenarios based on request
    options such as enabling incremental sync or explicitly asking for deleted items.
    That is, most use cases should not need to involve checking the status.
    """

    event_type: EventTypeEnum = Field(
        alias="eventType",
        default=EventTypeEnum.DEFAULT,
    )
    """Specific type of the event."""

    visibility: VisibilityEnum = VisibilityEnum.DEFAULT
    """Visibility of the event."""

    attendees: list[Attendee] = []
    """The attendees of the event."""

    attendees_omitted: bool = Field(alias="attendeesOmitted", default=False)
    """Whether attendees may have been omitted from the event's representation."""

    recurrence: list[str] = []
    """List of RRULE, EXRULE, RDATE and EXDATE lines for a recurring event.

    See RFC5545 for more details."""

    recur: Recurrence | None = Field(default=None, exclude=True)

    recurring_event_id: str | None = Field(alias="recurringEventId", default=None)
    """The id of the primary even to which this recurring event belongs."""

    original_start_time: DateOrDatetime | None = Field(
        alias="originalStartTime", default=None
    )
    """A unique identifier event start in the original recurring event."""

    reminders: Reminders | None = None

    private_calendar_id: str | None = Field(default=None, exclude=True)
    """The calendar id of the calendar this event belongs to.

    This attribute is used internally and not part of the event API.
    """

    @property
    def computed_duration(self) -> datetime.timedelta:
        """Return the event duration."""
        start = self.start.value
        end = self.end.value
        if (
            isinstance(start, datetime.datetime)
            and isinstance(end, datetime.datetime)
            and start.tzinfo is not None
            and end.tzinfo is not None
        ):
            return end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC)
        return end - start

    @property
    def rrule(self) -> Iterable[datetime.date | datetime.datetime]:
        """Return the recurrence rules as a set of rules."""
        if len(self.recurrence) == 0 or not self.recur:
            return []
        return self.recur.as_rrule(self.start.value)

    @model_validator(mode="before")
    @classmethod
    def _allow_cancelled_events(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Special case for canceled event tombstones missing required fields."""
        if values.get("status") == EventStatusEnum.CANCELLED:
            if "start" not in values:
                values["start"] = DateOrDatetime(date=datetime.date.min)
            if "end" not in values:
                values["end"] = DateOrDatetime(date=datetime.date.min)
        return values

    @model_validator(mode="before")
    @classmethod
    def _adjust_visibility(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Convert legacy visibility types to new types."""
        if values.get("visibility") == "confidential":
            values["visibility"] = "private"
        return values

    @model_validator(mode="before")
    @classmethod
    def _validate_recur(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Remove rrule property parameters not supported by dateutil.rrule."""
        if not values.get("recurrence"):
            return values
        try:
            values["recur"] = Recurrence.from_recurrence(values["recurrence"])
        except CalendarParseError as err:
            raise ValueError(f"Failed to parse recurrence: {err}") from err
        return values

    @model_validator(mode="before")
    @classmethod
    def _adjust_invalid_recurrence_rules(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Fix invalid rrule parameters not supported by dateutil.rrule."""
        if not (recurrence_values := values.get("recurrence")):
            return values
        updated = []
        for recurrence_value in recurrence_values:
            if recurrence_value.startswith("RRULE:DATE;"):
                recurrence_value = "RDATE;" + recurrence_value.removeprefix(
                    "RRULE:DATE;"
                )
            updated.append(recurrence_value)
        values["recurrence"] = updated
        return values

    @model_validator(mode="after")
    def _adjust_duration(self) -> Self:
        """Fix events with invalid durations."""
        if (
            (dtstart := self.start)
            and (dtend := self.end)
            and self.computed_duration <= datetime.timedelta(seconds=0)
        ):
            if dtstart.date and dtend.date:
                dtend.date = dtstart.date + datetime.timedelta(days=1)
                self.end = dtend
            if dtstart.date_time and dtend.date_time:
                dtend.date_time = dtstart.date_time + datetime.timedelta(minutes=30)
                self.end = dtend
        return self

    @model_validator(mode="after")
    def _validate_rrule(self) -> Self:
        """The API returns invalid RRULEs that need to be coerced to valid."""
        # Rules may need updating of start time has a timezone
        if not (recur := self.recur) or not (dtstart := self.start):
            return self
        for rule in recur.rrule:
            self._adjust_rrule(rule, dtstart)
        recur.exdate = [
            self._adjust_recurrence_date(exdate, dtstart) for exdate in recur.exdate
        ]
        recur.rdate = [
            self._adjust_recurrence_date(rdate, dtstart) for rdate in recur.rdate
        ]
        return self

    @classmethod
    def _adjust_rrule(cls, rule: Recur, dtstart: DateOrDatetime) -> Recur:
        """Apply fixes to the rrule."""
        if rule.until:
            dtstart_value = dtstart.value
            if isinstance(dtstart_value, datetime.datetime) and not isinstance(
                rule.until, datetime.datetime
            ):
                # RFC 5545 §3.3.10 requires UNTIL to match DTSTART's value type.
                # Interpret a DATE UNTIL on a DATE-TIME event as end-of-day in
                # DTSTART's timezone so occurrences on the UNTIL day are kept.
                until: datetime.date | datetime.datetime = datetime.datetime.combine(
                    rule.until,
                    datetime.time(23, 59, 59),
                    tzinfo=dtstart_value.tzinfo,
                )
            else:
                until = cls._adjust_recurrence_date(rule.until, dtstart)
                if (
                    isinstance(dtstart_value, datetime.datetime)
                    and dtstart_value.tzinfo is not None
                    and isinstance(until, datetime.datetime)
                    and until.tzinfo is None
                ):
                    until = until.replace(tzinfo=dtstart_value.tzinfo)
            if isinstance(until, datetime.datetime) and until.tzinfo is not None:
                try:
                    until = until.astimezone(datetime.UTC)
                except OverflowError:
                    until = datetime.datetime.max.replace(tzinfo=datetime.UTC)
            rule.until = until
        if rule.freq == Frequency.YEARLY and rule.by_month_day and not rule.by_month:
            # A FREQ=YEARLY;BYMONTHDAY=N rule is ambiguous and expanded
            # differently by google calendar vs dateutil.rrule. Add a
            # BYMONTH=Y to make it more explicitl.
            _LOGGER.debug("Correcting BYMONTHDAY rule: %s", rule)
            rule.by_month = [dtstart.value.month]
        return rule

    @classmethod
    def _adjust_recurrence_date(
        cls, date_value: datetime.datetime | datetime.date, dtstart: DateOrDatetime
    ) -> datetime.datetime | datetime.date:
        """Apply fixes to the recurrence rule date."""
        dtstart_value = dtstart.value
        if isinstance(dtstart_value, datetime.datetime):
            if not isinstance(date_value, datetime.datetime):
                # Convert a date to a datetime
                return datetime.datetime.fromordinal(date_value.toordinal()).replace(
                    tzinfo=dtstart_value.tzinfo
                )
            if (
                dtstart_value.tzinfo is None
                and isinstance(date_value, datetime.datetime)
                and date_value.tzinfo is not None
            ):
                # Date should be floating
                return date_value.replace(tzinfo=None)
        elif isinstance(date_value, datetime.datetime):
            # UNTIL is a DATE-TIME but must be a DATE
            return date_value.date()
        return date_value

    @model_validator(mode="before")
    @classmethod
    def _adjust_unknown_event_type(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Validate the event type."""
        if (event_type := values.get("eventType")) and event_type not in [
            member.value for member in EventTypeEnum
        ]:
            _LOGGER.debug("Unknown event type: %s", event_type)
            values["eventType"] = EventTypeEnum.UNKNOWN
        return values

    @model_validator(mode="after")
    def _adjust_resource_all_day_event(self) -> Self:
        """Fix a bug in google calendar resources where all day events are incorrect."""
        if (
            (calendar_id := self.private_calendar_id)
            and calendar_id.endswith(RESOURCE_ID_SUFFIX)
            and (dtstart := self.start)
            and (dtend := self.end)
            and dtstart.date_time
            and dtend.date_time
            and dtstart.date_time.time() == MIDNIGHT
            and dtend.date_time.time() == MIDNIGHT
        ):
            _LOGGER.debug("Fixing all day event for resource calendar: %s", calendar_id)
            self.start = DateOrDatetime(date=dtstart.date_time.date())
            self.end = DateOrDatetime(date=dtend.date_time.date())
        return self

    @property
    def timespan(self) -> Timespan:
        """Return a timespan representing the event start and end."""
        return self.timespan_of(datetime.UTC)

    def timespan_of(self, tzinfo: datetime.tzinfo | None = None) -> Timespan:
        """Return a timespan representing the event start and end."""
        if tzinfo is None:
            tzinfo = datetime.UTC
        return Timespan.of(
            self.start.normalize(tzinfo),
            self.end.normalize(tzinfo),
        )

    def intersects(self, other: Event) -> bool:
        """Return True if this event overlaps with the other event."""
        return self.timespan.intersects(other.timespan)

    def includes(self, other: Event) -> bool:
        """Return True if the other event starts and ends within this event."""
        return self.timespan.includes(other.timespan)

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan < other.timespan

    def __gt__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan > other.timespan

    def __le__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan <= other.timespan

    def __ge__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan >= other.timespan

    model_config = ConfigDict(populate_by_name=True)
