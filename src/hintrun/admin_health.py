"""The admin's health tiles (FR-111): status words from thresholds in config, and the
text each tile shows. Pure functions over what admin_db reads, so every boundary can be
tested without a database."""

import calendar
import datetime
import math
from dataclasses import dataclass
from decimal import Decimal

from hintrun.admin_db import CheckTile, ErrorGroup, HintTile
from hintrun.config import AdminConfig

MONTHS_GENITIVE = (
    "januara",
    "februara",
    "marta",
    "aprila",
    "maja",
    "juna",
    "jula",
    "avgusta",
    "septembra",
    "oktobra",
    "novembra",
    "decembra",
)


@dataclass(frozen=True)
class Status:
    level: str  # "ok", "warn", "problem" or "off": the CSS modifier
    word: str
    icon: str  # an i-* icon class, so a status is never told by colour alone


OK = Status("ok", "Radi normalno", "i-circle-check")
WARN = Status("warn", "Pažnja", "i-triangle-alert")
PROBLEM = Status("problem", "Problem", "i-octagon-alert")
UNDER_CAP = Status("ok", "Ispod limita", "i-circle-check")
HINTS_OFF = Status("off", "Isključeno", "i-circle-slash")


def duration_text(seconds: float | None) -> str:
    """Seconds as the page says them: 3,0 s under a minute, 2,1 min above."""
    if seconds is None:
        return "\N{EN DASH}"
    if seconds < 60:
        return f"{seconds:.1f}".replace(".", ",") + " s"
    return f"{seconds / 60:.1f}".replace(".", ",") + " min"


def ago_text(seconds: float | None) -> str:
    if seconds is None:
        return "još nijedna"
    if seconds < 90:
        return f"pre {int(seconds)} s"
    if seconds < 90 * 60:
        return f"pre {int(seconds // 60)} min"
    return f"pre {int(seconds // 3600)} h"


def money_text(value: Decimal | float) -> str:
    return f"{value:.2f}".replace(".", ",")


def check_status(oldest_queued_s: float | None, config: AdminConfig) -> Status:
    if oldest_queued_s is None:
        return OK
    if oldest_queued_s > config.check_wait_problem_s:
        return PROBLEM
    if oldest_queued_s > config.check_wait_warn_s:
        return WARN
    return OK


def hint_status(stalled: int) -> Status:
    return PROBLEM if stalled else OK


def cost_status(spent: Decimal, cap: Decimal, config: AdminConfig) -> Status:
    if cap <= 0:
        return HINTS_OFF
    if spent > cap * Decimal(str(config.cost_warn_share)):
        return WARN
    return UNDER_CAP


def cap_reached_on(
    spent: Decimal, cap: Decimal, today: datetime.date
) -> datetime.date | None:
    """The day of this month the cap is reached at the month's average daily rate
    (today counts as a whole day), or None when that is not this month."""
    if cap <= 0 or spent <= 0:
        return None
    day = math.ceil(cap * today.day / spent)
    if day > calendar.monthrange(today.year, today.month)[1]:
        return None
    return today.replace(day=day)


def date_text(day: datetime.date) -> str:
    return f"{day.day}. {MONTHS_GENITIVE[day.month - 1]}"


@dataclass(frozen=True)
class Tile:
    title: str
    status: Status
    big: str
    big_note: str
    lines: tuple[str, ...]
    share: int | None = None  # percent for the bar, only the cost tile has one


def check_tile(data: CheckTile, config: AdminConfig) -> Tile:
    return Tile(
        title="Provera predaja",
        status=check_status(data.oldest_queued_s, config),
        big=str(data.queued),
        big_note="čeka u redu",
        lines=(
            (
                "Od predaje do rezultata: "
                f"{duration_text(data.median_s_1h)} (medijana, poslednji sat)"
            ),
            (
                "Još nijedna provera nije završena"
                if data.since_last_finished_s is None
                else f"Poslednja provera završena {ago_text(data.since_last_finished_s)}"
            ),
        ),
    )


def hint_tile(data: HintTile, config: AdminConfig, shown_today: int) -> Tile:
    oldest = (
        f" · najstariji čeka {duration_text(data.oldest_unanswered_s)}"
        if data.unanswered_today
        else ""
    )
    return Tile(
        title="Saveti",
        status=hint_status(data.stalled),
        big=duration_text(data.wait_median_s),
        big_note="do saveta, medijana danas",
        lines=(
            f"Bez odgovora danas: {data.unanswered_today}{oldest}",
            f"Prikazano danas: {shown_today}",
            (
                "Još nijedan savet nije prikazan"
                if data.since_last_hint_s is None
                else f"Poslednji savet {ago_text(data.since_last_hint_s)}"
            ),
        ),
    )


def cost_tile(
    spent: Decimal,
    cap: Decimal,
    currency: str,
    today: datetime.date,
    config: AdminConfig,
) -> Tile:
    status = cost_status(spent, cap, config)
    if cap <= 0:
        return Tile(
            title="AI trošak ovog meseca",
            status=status,
            big=money_text(spent),
            big_note=f"{currency}, saveti su isključeni (limit je 0)",
            lines=("Učenici dobijaju samo rezultate testova.",),
        )
    share = int(spent * 100 / cap)
    reached = cap_reached_on(spent, cap, today)
    if spent >= cap:
        projection = "Limit je dostignut."
    elif reached is None:
        projection = "Na ovoj brzini limit se ovog meseca neće dostići."
    else:
        projection = f"Na ovoj brzini limit se dostiže oko {date_text(reached)}."
    return Tile(
        title="AI trošak ovog meseca",
        status=status,
        big=money_text(spent),
        big_note=f"od {money_text(cap)} {currency} ({share}%)",
        lines=(
            projection,
            "Na limitu se saveti isključuju do 1. u mesecu.",
        ),
        share=min(share, 100),
    )


def thresholds_line(config: AdminConfig) -> str:
    return (
        f"Problem: savet čeka duže od {config.hint_wait_problem_s // 60} min "
        f"(zahtev iz poslednjih {config.hint_problem_window_s // 60} min) ili provera "
        f"čeka duže od {config.check_wait_problem_s} s. "
        f"Pažnja: trošak preko {round(config.cost_warn_share * 100)}% limita ili "
        f"provera čeka duže od {config.check_wait_warn_s} s."
    )


# --- Greške sistema and the Problem banner ---

PLACE_WORDS = {"hint": "Savet", "check": "Provera"}

# Stored reason codes, said in words. An unknown code is shown as stored: better a raw
# code than a wrong sentence.
REASON_WORDS = {
    ("hint", "provider_error"): "dobavljač AI je odbio zahtev",
    ("hint", "timeout"): "dobavljač AI nije odgovorio na vreme",
    ("hint", "invalid_output"): "AI je vratio odgovor koji se ne može upotrebiti",
    ("check", "max attempts reached"): "provera je prekinuta posle svih pokušaja",
    ("check", "unknown language"): "jezik zadatka nije poznat sistemu",
    ("check", "language does not fit the assignment"): (
        "jezik predaje ne odgovara zadatku"
    ),
}


def reason_text(place: str, reason: str) -> str:
    return REASON_WORDS.get((place, reason), reason or "nepoznat razlog")


def _day_text(moment: datetime.datetime, today: datetime.date) -> str:
    if moment.date() == today:
        return "danas"
    return f"{moment.day}. {moment.month}."


def _clock(moment: datetime.datetime) -> str:
    return moment.strftime("%H:%M")


def when_text(
    first: datetime.datetime, last: datetime.datetime, today: datetime.date
) -> str:
    """When identical errors happened: one moment, or a span."""
    if _clock(first) == _clock(last) and first.date() == last.date():
        return f"{_day_text(last, today)} u {_clock(last)}"
    if first.date() == last.date():
        return f"{_day_text(last, today)}, {_clock(first)} do {_clock(last)}"
    return (
        f"{_day_text(first, today)} u {_clock(first)} do "
        f"{_day_text(last, today)} u {_clock(last)}"
    )


@dataclass(frozen=True)
class ErrorRow:
    when: str
    place: str
    message: str
    count: int


def error_rows(
    groups: list[ErrorGroup], zone: datetime.tzinfo, today: datetime.date
) -> list[ErrorRow]:
    return [
        ErrorRow(
            when=when_text(
                g.first_at.astimezone(zone), g.last_at.astimezone(zone), today
            ),
            place=PLACE_WORDS[g.place],
            message=reason_text(g.place, g.reason),
            count=g.count,
        )
        for g in groups
    ]


@dataclass(frozen=True)
class ErrorRun:
    """The current run of errors of one place: it ends after `gap_s` without one."""

    start: datetime.datetime
    last: datetime.datetime
    count: int
    last_reason: str


def error_run(
    times: list[tuple[datetime.datetime, str]], now: datetime.datetime, gap_s: int
) -> ErrorRun | None:
    """`times` newest first. None when the newest error is older than the gap."""
    if not times or (now - times[0][0]).total_seconds() > gap_s:
        return None
    count = 1
    start = times[0][0]
    for at, _ in times[1:]:
        if (start - at).total_seconds() > gap_s:
            break
        start = at
        count += 1
    return ErrorRun(start, times[0][0], count, times[0][1])


@dataclass(frozen=True)
class Step:
    text: str
    link: str | None = None
    code: str | None = None


@dataclass(frozen=True)
class Banner:
    title: str
    lead: str
    steps: tuple[Step, ...]
    note: str


def _times_text(count: int) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return f"{count} put"
    return f"{count} puta"


def _journal_since(start: datetime.datetime, today: datetime.date) -> str:
    stamp = _clock(start) if start.date() == today else start.strftime("%Y-%m-%d %H:%M")
    return f'journalctl -u hintrun-worker --since "{stamp}"'


def problem_banner(
    place: str,
    tile_is_problem: bool,
    run: ErrorRun | None,
    now: datetime.datetime,
    config: AdminConfig,
) -> Banner | None:
    """The banner for one place, or None when neither its tile is Problem nor an error
    of that kind happened in the last `error_run_gap_s`. `now` and the run's times are
    in the school's timezone."""
    if not tile_is_problem and run is None:
        return None
    today = now.date()
    gap_min = config.error_run_gap_s // 60
    if run is not None:
        ago = ago_text((now - run.last).total_seconds())
        what = reason_text(place, run.last_reason)
        counted = (
            f"{what[:1].upper()}{what[1:]}: {_times_text(run.count)}, "
            f"poslednji put {ago}. "
        )
        since = f" od {_clock(run.start)}"
        journal = _journal_since(run.start, today)
    else:
        counted = ""
        since = ""
        journal = _journal_since(now - datetime.timedelta(hours=1), today)
    note_end = f"Ova poruka nestaje kad prođe {gap_min} min bez greške."
    if place == "hint":
        return Banner(
            title=f"Saveti ne stižu{since}",
            lead=(
                f"{counted}Učenici i dalje dobijaju rezultate testova; "
                "umesto saveta vide da savet trenutno nije dostupan."
            ),
            steps=(
                Step("Stanje dobavljača: ", link=config.provider_status_url),
                Step("Limit i stanje računa za API ključ kod dobavljača."),
                Step("Dnevnik radnog procesa na serveru: ", code=journal),
            ),
            note=(
                "Zahtevi koji čekaju ponavljaju se sami čim dobavljač proradi. "
                + note_end
            ),
        )
    return Banner(
        title=f"Provera predaja ne radi{since}",
        lead=(
            f"{counted}Predaje se čuvaju i proveravaju čim provera proradi; "
            "učenici ne gube kod."
        ),
        steps=(
            Step("Dnevnik radnog procesa na serveru: ", code=journal),
            Step("Da li Docker radi: ", code="docker ps"),
        ),
        note=note_end,
    )
