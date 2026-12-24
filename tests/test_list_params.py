import datetime

import pytest
from psycopg import sql

from hintrun.list_params import (
    ListSpec,
    SortOption,
    one_of,
    page_count,
    parse_date,
    parse_positive_int,
    read_list_params,
)

SPEC = ListSpec(
    sorts={
        "time": SortOption((sql.SQL("a.created_at"),), "desc"),
        "student": SortOption(
            (sql.SQL("lower(st.name)"), sql.SQL("lower(st.username)")), "asc"
        ),
        "score": SortOption((sql.SQL("a.passed"),), "desc", nulls_last=True),
    },
    default_sort="time",
    default_direction="desc",
    filters={
        "student": parse_positive_int,
        "result": one_of("all_passed", "check_failed"),
        "from": parse_date,
    },
)
TIEBREAK = sql.SQL("a.id")


def order_text(args: dict[str, str]) -> str:
    return read_list_params(SPEC, args).order_by(TIEBREAK).as_string()


def test_defaults_when_the_url_has_nothing() -> None:
    params = read_list_params(SPEC, {})

    assert (params.page, params.sort, params.direction, dict(params.filters)) == (
        1,
        "time",
        "desc",
        {},
    )
    assert order_text({}) == "ORDER BY a.created_at DESC, a.id DESC"


def test_allowed_sort_and_direction_are_used() -> None:
    assert order_text({"sort": "student", "dir": "asc"}) == (
        "ORDER BY lower(st.name) ASC, lower(st.username) ASC, a.id ASC"
    )


@pytest.mark.parametrize(
    "sort",
    [
        "time; DROP TABLE submissions",
        "a.created_at",
        "1",
        "TIME",
        "time desc",
        "lower(st.username)",
        "",
    ],
)
def test_injection_in_sort_falls_back_to_the_default(sort: str) -> None:
    assert order_text({"sort": sort, "dir": "asc"}) == (
        "ORDER BY a.created_at DESC, a.id DESC"
    )


@pytest.mark.parametrize(
    "direction", ["desc; DROP TABLE x", "DESC", "asc,id", "sideways", "", "1"]
)
def test_injection_in_direction_falls_back_to_the_sorts_first_direction(
    direction: str,
) -> None:
    assert order_text({"sort": "student", "dir": direction}) == (
        "ORDER BY lower(st.name) ASC, lower(st.username) ASC, a.id ASC"
    )
    assert order_text({"dir": direction}) == "ORDER BY a.created_at DESC, a.id DESC"


@pytest.mark.parametrize(
    "page", ["0", "-1", "abc", "", "1.5", "²", "99999999999999999999", " 2", "2 "]
)
def test_bad_page_numbers_mean_page_one(page: str) -> None:
    assert read_list_params(SPEC, {"page": page}).page == 1


def test_page_number_is_read() -> None:
    assert read_list_params(SPEC, {"page": "3"}).page == 3


def test_filters_are_typed_and_bad_ones_are_dropped() -> None:
    params = read_list_params(
        SPEC,
        {
            "student": "7",
            "result": "all_passed",
            "from": "2026-11-03",
            "unknown": "x",
        },
    )

    assert dict(params.filters) == {
        "student": 7,
        "result": "all_passed",
        "from": datetime.date(2026, 11, 3),
    }

    bad = read_list_params(
        SPEC, {"student": "7 OR 1=1", "result": "everything", "from": "03.11.2026"}
    )
    assert dict(bad.filters) == {}


def test_links_keep_filters_and_leave_defaults_out() -> None:
    params = read_list_params(SPEC, {"student": "7", "result": "check_failed"})

    assert params.url_args() == {"student": "7", "result": "check_failed"}
    assert params.url_args(page=2) == {
        "student": "7",
        "result": "check_failed",
        "page": "2",
    }


def test_paging_link_keeps_sort_and_filters() -> None:
    params = read_list_params(
        SPEC, {"sort": "student", "dir": "desc", "from": "2026-11-03", "page": "2"}
    )

    assert params.url_args(page=3) == {
        "sort": "student",
        "dir": "desc",
        "from": "2026-11-03",
        "page": "3",
    }


def test_sort_header_link_flips_the_current_sort_and_resets_the_page() -> None:
    params = read_list_params(SPEC, {"student": "7", "page": "4"})

    # The current sort (time, desc) flips; the filter stays; the page goes back to 1.
    assert params.sort_link_args("time") == {
        "student": "7",
        "sort": "time",
        "dir": "asc",
    }
    # Another column starts in its own natural direction.
    assert params.sort_link_args("student") == {
        "student": "7",
        "sort": "student",
        "dir": "asc",
    }


def test_nulls_go_last_in_both_directions() -> None:
    assert order_text({"sort": "score", "dir": "desc"}) == (
        "ORDER BY a.passed DESC NULLS LAST, a.id DESC"
    )
    assert order_text({"sort": "score", "dir": "asc"}) == (
        "ORDER BY a.passed ASC NULLS LAST, a.id ASC"
    )


@pytest.mark.parametrize(
    ("total", "size", "pages"),
    [(0, 50, 1), (1, 50, 1), (50, 50, 1), (51, 50, 2), (100, 50, 2), (101, 50, 3)],
)
def test_page_count(total: int, size: int, pages: int) -> None:
    assert page_count(total, size) == pages


def test_link_to_the_first_page_and_default_sort_is_the_plain_url() -> None:
    params = read_list_params(SPEC, {"page": "3", "student": "7"})

    assert params.url_args(page=1) == {"student": "7"}
    assert params.url_args(page=None) == {"student": "7"}
    assert params.url_args(sort="time", dir="desc") == {"student": "7", "page": "3"}
    # Same sort, other direction is not the default.
    assert params.url_args(sort="time", dir="asc") == {
        "student": "7",
        "page": "3",
        "sort": "time",
        "dir": "asc",
    }


def test_sort_is_custom() -> None:
    assert not read_list_params(SPEC, {}).sort_is_custom()
    assert read_list_params(SPEC, {"sort": "time", "dir": "asc"}).sort_is_custom()


def test_spec_with_a_typo_fails_at_import() -> None:
    good = SortOption((sql.SQL("x"),), "asc")
    with pytest.raises(ValueError):
        ListSpec({"a": good}, "b", "asc", {})
    with pytest.raises(ValueError):
        ListSpec({"a": good}, "a", "up", {})
    with pytest.raises(ValueError):
        ListSpec({"a": SortOption((sql.SQL("x"),), "down")}, "a", "asc", {})
    with pytest.raises(ValueError):
        ListSpec({"a": good}, "a", "asc", {"page": parse_positive_int})
