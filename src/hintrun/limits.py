"""The range an assignment's time and memory limits may take (FR-41).

One check for the teacher form and the CLI, so the numbers live only in config.toml.
"""

from hintrun.config import LanguageProfile, SandboxConfig


def default_limits(sandbox: SandboxConfig, profile: LanguageProfile) -> tuple[int, int]:
    """The (time ms, memory MB) a new assignment in this profile starts with: the
    profile's defaults, else the sandbox's limits, never above what the sandbox gives
    a case (sandbox.py caps a run at sandbox.timeout_s and memory at memory_mb)."""
    max_time_ms, max_memory_mb = sandbox.timeout_s * 1000, sandbox.memory_mb
    return (
        min(profile.default_time_limit_ms or max_time_ms, max_time_ms),
        min(profile.default_memory_limit_mb or max_memory_mb, max_memory_mb),
    )


def limit_problems(
    sandbox: SandboxConfig,
    time_limit_ms: int | None,
    memory_limit_mb: int | None,
    stored: tuple[int, int] | None = None,
) -> list[str]:
    """Problem codes for limits; a None (not a valid number, reported elsewhere) is skipped.

    `stored` is the (time ms, memory MB) of an assignment being edited: an old value
    below the minimum is kept, so saving it unchanged is not refused.
    """
    stored_time, stored_memory = stored if stored else (None, None)
    problems: list[str] = []
    if time_limit_ms is None:
        pass
    elif time_limit_ms > sandbox.timeout_s * 1000:
        problems.append("time_too_high")
    elif time_limit_ms < sandbox.min_time_limit_ms and time_limit_ms != stored_time:
        problems.append("time_too_low")
    if memory_limit_mb is None:
        pass
    elif memory_limit_mb > sandbox.memory_mb:
        problems.append("memory_too_high")
    elif (
        memory_limit_mb < sandbox.min_memory_limit_mb
        and memory_limit_mb != stored_memory
    ):
        problems.append("memory_too_low")
    return problems
