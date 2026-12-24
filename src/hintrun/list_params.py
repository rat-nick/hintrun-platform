"""Sort, filter and page parameters of a list page, read from the URL (D10, FR-45).

This is the SQL-injection boundary of the list pages. Rules:

- A sort name from the URL is only a key into a fixed mapping defined in code; the SQL
  text comes from that mapping (psycopg.sql constants), never from the request.
- The direction is one of two constants.
- Filter values are parsed into typed Python values (int, date, one of a fixed set of
  words) and reach SQL only as query parameters.
- Anything unknown or malformed falls back to the default, silently: a bookmarked URL
  with a stale value must show the default page, not a 500.
"""

import datetime
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from psycopg import sql

PAGE_PARAM = "page"
SORT_PARAM = "sort"
DIRECTION_PARAM = "dir"

DIRECTIONS: Mapping[str, sql.SQL] = {"asc": sql.SQL("ASC"), "desc": sql.SQL("DESC")}


@dataclass(frozen=True)
class SortOption:
    # Fixed SQL fragments, defined in code. Several columns sort by the first and break
    # ties with the next ones, all in the chosen direction.
    columns: tuple[sql.SQL, ...]
    first_direction: str  # direction a header link switches to first: "asc" or "desc"
    # Rows whose value is NULL go last in both directions (unchecked attempts have no
    # score; they must not rank as 0).
    nulls_last: bool = False


FilterParser = Callable[[str], Any]


def page_count(total_rows: int, page_size: int) -> int:
    """Pages needed for `total_rows`; an empty list still has one (empty) page."""
    full_pages, rest = divmod(total_rows, page_size)
    return max(1, full_pages + (1 if rest else 0))


def parse_positive_int(text: str) -> int | None:
    # isdecimal, not isdigit: isdigit accepts superscripts that int() rejects. The
    # length cap keeps the value inside the integer range of the database column.
    if not text.isascii() or not text.isdecimal() or len(text) > 9:
        return None
    value = int(text)
    return value if value >= 1 else None


def parse_date(text: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def one_of(*words: str) -> FilterParser:
    def parse(text: str) -> str | None:
        return text if text in words else None

    return parse


@dataclass(frozen=True)
class ListSpec:
    """What one list page allows. Defined once per page, as a module constant."""

    sorts: Mapping[str, SortOption]
    default_sort: str
    default_direction: str
    filters: Mapping[str, FilterParser]

    def __post_init__(self) -> None:
        # A typo here should fail at import, not on the first unusual request.
        if self.default_sort not in self.sorts:
            raise ValueError(f"default_sort {self.default_sort!r} is not in sorts")
        if self.default_direction not in DIRECTIONS:
            raise ValueError(f"bad default_direction {self.default_direction!r}")
        for name, option in self.sorts.items():
            if option.first_direction not in DIRECTIONS:
                raise ValueError(f"bad first_direction for sort {name!r}")
            if not option.columns:
                raise ValueError(f"sort {name!r} has no columns")
        reserved = {PAGE_PARAM, SORT_PARAM, DIRECTION_PARAM} & set(self.filters)
        if reserved:
            raise ValueError(f"filter names clash with paging and sorting: {reserved}")


@dataclass(frozen=True)
class ListParams:
    spec: ListSpec
    page: int = 1
    sort: str = ""
    direction: str = ""
    filters: Mapping[str, Any] = field(default_factory=dict)

    def order_by(self, tiebreak: sql.SQL) -> sql.Composed:
        """ORDER BY from the fixed fragments. `tiebreak` (the row id) makes paging
        deterministic when many rows share the sort value."""
        option = self.spec.sorts[self.sort]
        direction = DIRECTIONS[self.direction]
        nulls = sql.SQL(" NULLS LAST") if option.nulls_last else sql.SQL("")
        terms = [
            sql.SQL("{column} {direction}{nulls}").format(
                column=column, direction=direction, nulls=nulls
            )
            for column in option.columns
        ]
        terms.append(
            sql.SQL("{tiebreak} {direction}").format(
                tiebreak=tiebreak, direction=direction
            )
        )
        return sql.SQL("ORDER BY ") + sql.SQL(", ").join(terms)

    def with_page(self, page: int) -> "ListParams":
        return replace(self, page=page)

    def sort_is_custom(self) -> bool:
        return (
            self.sort != self.spec.default_sort
            or self.direction != self.spec.default_direction
        )

    def url_args(self, **overrides: str | int | None) -> dict[str, str]:
        """Query arguments for a link that keeps everything except `overrides`.
        Values equal to the defaults (page 1, the default sort and direction) are left
        out, so the plain page keeps its plain URL. A None override removes that
        parameter."""
        values: dict[str, Any] = {
            PAGE_PARAM: self.page,
            SORT_PARAM: self.sort,
            DIRECTION_PARAM: self.direction,
            **self.filters,
        }
        values.update(overrides)
        if values.get(PAGE_PARAM) in (1, "1"):
            values[PAGE_PARAM] = None
        if (
            values.get(SORT_PARAM) == self.spec.default_sort
            and values.get(DIRECTION_PARAM) == self.spec.default_direction
        ):
            values[SORT_PARAM] = values[DIRECTION_PARAM] = None
        return {k: str(v) for k, v in values.items() if v is not None and v != ""}

    def sort_link_args(self, sort: str) -> dict[str, str]:
        """Link for a column header: flips the direction of the current sort, or
        switches to `sort` in its natural first direction. Back to page 1."""
        if sort == self.sort:
            direction = "asc" if self.direction == "desc" else "desc"
        else:
            direction = self.spec.sorts[sort].first_direction
        return self.url_args(
            **{PAGE_PARAM: None, SORT_PARAM: sort, DIRECTION_PARAM: direction}
        )


def read_list_params(spec: ListSpec, args: Mapping[str, str]) -> ListParams:
    """Validate request.args against `spec`. Never raises."""
    sort = args.get(SORT_PARAM, "")
    direction = args.get(DIRECTION_PARAM, "")
    if sort not in spec.sorts:
        # A bad sort name resets the direction too: the pair is one choice.
        sort, direction = spec.default_sort, spec.default_direction
    elif direction not in DIRECTIONS:
        direction = spec.sorts[sort].first_direction

    filters: dict[str, Any] = {}
    for name, parse in spec.filters.items():
        parsed = parse(args.get(name, ""))
        if parsed is not None:
            filters[name] = parsed

    page = parse_positive_int(args.get(PAGE_PARAM, "")) or 1
    return ListParams(spec, page, sort, direction, filters)
