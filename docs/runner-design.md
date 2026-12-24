# Runner design

## Overview
The runner is a docker container that will run a certain code on a defined number of test cases with a global time limit for all test cases. Memory is measured per case, not limited by the runner (D49).

It knows no language (D55). How to build and run the code comes with each request, from the language profile in the host's `config.toml` (`[languages.<name>]`, FR-51), never from the student. Commands are argument lists run without a shell; in them `{source}` becomes the path of the source file and `{build_dir}` the build directory (`/build`). There is one image per profile (`hintrun-sandbox-<language>`, from `sandbox/<language>.Dockerfile`), each with a Python for the runner itself; `c` and `cpp` share `hintrun-sandbox-gcc` (`sandbox/c.Dockerfile`).


## Input
The input is a JSON containing the following fields:
- code
- time_limit_ms (per case, in milliseconds)
- memory_limit_mb (not enforced by the runner since D49; the worker compares each case's peak with it)
- output_limit_kb (per stream: stdout, and separately stderr)
- cases (of which each contains):
    - name
    - input
- program (from the language profile):
    - source_file: a plain file name the code is written to
    - run_command: what runs one case
    - baseline_command: an idle program of the language; it prints one line once started, then waits for stdin to close, and its peak memory is subtracted from every case. Measured once per request, before the first case, with `{source}` a copy of the code in its own directory. If it cannot start or prints nothing within `BASELINE_TIMEOUT_S` (1 s, inside the host's startup margin), the baseline is 0 and the runner writes one fixed warning on its stderr, which the host logs as `sandbox_baseline_failed image=...` (never the stderr text)
    - build_command: null, or what builds the program once before the cases
    - build_time_limit_ms: null, or the build's own time limit
    - fork_server_command: null (absent), or a process of the language that starts the run and baseline commands as copies of itself (D65, ticket 083; only `flask`). See "Fork server" below.
    - fork_server_start_timeout_ms, fork_server_reply_timeout_ms: with a fork server only, both required (the profile's keys in config.toml, 1000 and 500 for `flask`)

## Fork server (D65)

With a `fork_server_command`, the runner starts it once per request, after the build, in its own session, with a Unix `SOCK_SEQPACKET` socket as its stdin and nothing else open; it does its start-up (Flask's import) and sends `ready`. For each case (and once for the baseline probe) the runner makes the three pipes and sends the expanded command as JSON (`argv`, `cwd` the case directory, `env` `{"TMPDIR": cwd}`) with the pipe ends attached (`SCM_RIGHTS`); the server checks the command is its own file under its own interpreter, forks twice and answers `{"pid": N}` (or `{"refused": why}`). The middle process exits at once, so the case process is adopted by the runner (process 1 in the container; outside one the runner makes itself a child subreaper), and it is in its own session before the pid is sent. Its own setup (the pipes as 0, 1 and 2, nothing else open, the case directory, `TMPDIR`) also comes before the pid: if that fails it exits without one and the server refuses, so a harness failure is never a case's exit code. It then stops itself (`SIGSTOP`) and runs nothing until the runner, holding its pid, continues it (`SIGCONT`). The runner waits for that stop only until the reply timeout: a process found running or gone (a process an earlier case left behind can wake it first) may have run unwatched, so it is killed with its group and never used. Closing the server kills and reaps every child the runner still has (found in `/proc`): a started process whose pid never arrived, stopped or on its way there, a middle process the server's kill left, a process an earlier case left running. From there the case is supervised exactly like a program started with `Popen`: the clock starts before the request, the deadline, the output limits, the group kill, `wait4` for its exit status and `ru_maxrss`, the reaping of its orphans. The server itself never imports or runs the student's code and holds no pipe end after answering, so every case starts from the server's untouched state and no process of a case outlives it.

The baseline of a forked case is the baseline command started through the server (a trivial app's peak above the server's size), so `peak_memory_kb` of a forked case is its peak minus that, without the inherited-copy floor (the case starts as a copy of the server, not of the runner). This is exact from the first MB: a case that checks a password reads its 1.5 MB, which the old exec'd process hid under its import's high-water mark.

Any failure closes the server for good and every later case starts the usual way with the usual baseline: the server does not say `ready` or its baseline fails within `fork_server_start_timeout_ms` (1 s; the runner then writes `FORK_SERVER_WARNING` once on its stderr, logged by the host as `sandbox_fork_server_failed image=...`), or it does not answer a start (or the started process is not waiting stopped) within `fork_server_reply_timeout_ms` (0.5 s), dies or refuses. A case whose start failed gets a fresh clock before it starts the usual way, so the wait is never the student's time; for such profiles the host's container deadline has both timeouts on top of its startup margin (`runner.fork_server_allowance_s`, 1.5 s); the config check refuses a `worker.lease_margin_s` not above `CONTAINER_STARTUP_MARGIN_S` plus the largest such allowance. Both timeouts are profile keys, so a slower host needs a config change, not a new image. Only the student's own code can do that once the cases run (it can find, stop or kill the server, same uid): its later cases are slower, never judged differently.

## Example request
Example JSON (a profile without a fork server may leave `fork_server_command` out):
```json
{
    "code": "n = int(input())\ns = 0\nwhile n > 0:\n    s += n\n    n -= 1\nprint(s)\n",
    "time_limit_ms": 1000,
    "memory_limit_mb": 16,
    "output_limit_kb": 64,
    "cases": [
        {
            "name": "first",
            "input": "5\n"
        },
        {
            "name": "second",
            "input": "1000\n"
        },
        {
            "name": "third",
            "input": "1000000\n"
        }
    ],
    "program": {
        "source_file": "solution.py",
        "run_command": ["python3", "{source}"],
        "baseline_command": ["python3", "-c", "import sys; print('ready', flush=True); sys.stdin.read()"],
        "build_command": null,
        "build_time_limit_ms": null
    }
}
```

## Build step
With a `build_command`, the runner writes the code to `/build/<source_file>` and runs the command once, before any case, with `/build` as its working directory and `TMPDIR`, empty stdin, `build_time_limit_ms` as its time limit and the same output limits as a case. `/build` is a tmpfs of `sandbox.build_tmp_size_mb` with `exec`, mounted by the host only for profiles with a build: the only place in the container a program may be executed from (NFR-14). `/tmp` stays `noexec`. Python has no build and gets no `/build`.

The build reports one line before any case line:
```json
{"build": {"output": "", "stderr_tail": "solution.asm:3: error: ...\n", "exit_code": 1, "duration_ms": 41, "killed_by": null, "error": null}}
```
It succeeded when `exit_code` is 0, `killed_by` and `error` are null. `error` is the runner's: the command exited 0 but the run command's program in `/build` does not exist or is not executable (the message is also appended to `stderr_tail`). Then the cases run (each with the run command, typically `{build_dir}/program`). Otherwise it is the only line: no case runs. The host then gives every case a result with the build's `output`, `stderr_tail`, `exit_code` and `killed_by`, `duration_ms` 0 and `build_failed: true`; the worker judges it `compile_error` (FR-55). If the container is stopped during the build (deadline, container memory, host output limit), no build line arrives and every case gets `build_failed` with that reason as `killed_by`; with no reason at all it is a `SandboxError`. The build line is written before any student program runs, so it cannot be forged.

Every case starts from `/build` exactly as the build left it: after a successful build the runner keeps its contents in memory (at most `sandbox.build_tmp_size_mb`; memory because anything writable in the container is writable by the program too), and before every case it empties `/build` completely and writes them back. So a case that replaces the program or leaves files there cannot reach the next case.

A command that cannot be started (missing, not executable) is not a runner crash: the case (or the build) reports exit code 127 or 126 and `Could not start <program>: <reason>` on stderr.

## Output
The output represents the results of each test case for the given code. For each test case a single JSON line is returned since a container kill looses data for an entire run if its only a single JSON array.

Example JSON:
```json
{"name": "first", "output": "15\n", "stderr_tail": "", "exit_code": 0, "duration_ms": 87, "killed_by": null, "peak_memory_kb": 5264}
{"name": "second", "output": "500500\n", "stderr_tail": "", "exit_code": 0, "duration_ms": 678, "killed_by": null, "peak_memory_kb": 5264}
{"name": "third", "output": "", "stderr_tail": "", "exit_code": null, "duration_ms": 1001, "killed_by": "time", "peak_memory_kb": 5264}

```

A killed case has `exit_code: null` and keeps whatever it printed before the kill (at most the output limit; `stderr_tail` is at most the last 2 KB). `killed_by` is `time`, `memory` or `output`; `memory` means the container's memory limit killed the program (see below), never the assignment's limit.

`peak_memory_kb` is the program's own peak: `ru_maxrss` from `os.wait4` when the runner reaps the program, minus the peak of an idle program of the language (VmHWM of the profile's `baseline_command`, measured once), never below 0. Killed cases report it too. It has a floor: a new process starts as a copy of the runner and the kernel keeps that copy's peak (the runner forks instead of vforking to keep it low; with vfork it was the runner's whole size). The copy is the runner's anonymous memory (`RssAnon` in `/proc/self/status`), read per case just before the program starts, because the runner's own size moves from case to case (a case with a lot of output leaves it bigger). A case whose peak stays within `FORK_COPY_MARGIN_KB` (1 MB: the fork also copies the pages of the runner's private file mappings, about 0.5 MB) of that copy never rose above what it inherited and reads as 0: near the truth for the small programs that end there. Above it the reading is exact. The gap between the copy and the idle program is about 5 MB for Python and about 15 MB for NASM (whose idle program is only its libc); each profile's `min_memory_limit_mb` (8 and 16) is above it, and for a smaller limit the worker gives no memory verdict and the pages say so. The host treats a missing value as "not measured".

## Who enforces what

| Limit | Enforced by | How | Why there and not on the other side | What the result shows |
|---|---|---|---|---|
| Time per case | runner | timer of `time_limit_ms` per case (milliseconds, exactly as the teacher set it); on expiry `SIGKILL` the case's process group | the host can only kill the whole container, which would lose every other case | `killed_by: "time"` |
| Output size per case (stdout) | runner | bounded read of the pipe: stop at limit + 1 byte, kill the group. Limit is `sandbox.output_limit_kb` | a program printing forever must not fill memory or the pipe; the host can't tell which case is printing | `killed_by: "output"` |
| Output size per case (stderr) | runner | keep only the last N bytes (a traceback ends with the error); kill the group if the total passes the limit | same as stdout; the tail is what the student needs | `stderr_tail`; `killed_by: "output"` past the limit |
| Memory per case (the assignment's limit) | worker, not the runner (D49) | the runner only measures `peak_memory_kb` (above) when the program exits; the worker compares it with `memory_limit_mb`. Correct output over the limit is `correct_mle`, wrong output is `failed` whatever the memory; a case killed for time or output with a peak over the limit is `mle`. `ru_maxrss` covers child processes the program waited for (the largest single peak, not the sum); children it did not wait for are not counted, the container limit bounds them | a kill cannot say "your logic is right, your memory is not", and a peak read at exit cannot miss a spike the way polling could | `peak_memory_kb`; outcome `correct_mle` |
| Memory of the container (the only memory kill) | host (Docker flag) | `--memory` = `sandbox.memory_mb + sandbox.runner_overhead_mb` (256 + 64 MB), the same for every container whatever the assignment's limit, and `--memory-swap` equal to it. `memory_mb` is the highest limit a teacher may set, and the overhead holds the runner and the interpreter, so a program can really use it | the kernel enforces it, the student cannot | the kernel's OOM killer kills the biggest process, normally the program, and the runner survives: it sees the container cgroup's `oom_kill` counter (`/sys/fs/cgroup/memory.events`) go up during the case and reports `killed_by: "memory"`, so the other cases still run. If the runner itself dies, the cases without a result line are `mle` (the host reads Docker's OOM flag) |
| Total time for the submission | host | hard deadline on the container (the build's limit plus the cases', see below), then `docker rm --force` | the student can kill or hang the runner, so only the host can be trusted to stop everything | unfinished cases are `tle` |
| Number of processes | host (Docker flag) | `--pids-limit` (`sandbox.pids_limit`) | a fork bomb is a container-wide problem | the program gets "Resource temporarily unavailable", so a normal crash (`exit_code` ≠ 0) |
| CPU | host (Docker flag) | `--cpus` (`sandbox.cpus`) | cannot be enforced from inside | none; a slow case just hits its time limit |
| Network | host (Docker flag) | `--network none` | nothing inside should be trusted to turn it off | the program's own connection error |
| Filesystem | host (Docker flags) | `--read-only`, `/tmp` as a tmpfs of `sandbox.tmp_size_mb` with `noexec,nosuid`; for a profile with a build only, `/build` as a tmpfs of `sandbox.build_tmp_size_mb` with `exec,nosuid` | the image and the runner must not be modifiable | the program's own `OSError` |
| User and capabilities | host (Docker flags) | non-root `--user` (explicit, not only from the image), `--cap-drop ALL`, `--security-opt no-new-privileges` | privilege can only be removed from outside | the program's own `PermissionError` |
| Core dumps | host (Docker flag) | `--ulimit core=0` | a crash (a segmentation fault in native code) would otherwise be dumped through the host's `core_pattern`, a pipe to a host program on WSL and Ubuntu: over a second per crash, and the program's memory leaves the box | the signal, as a negative `exit_code` (the worker adds a readable line) |

### Invariants between the limits
- **Memory:** `docker --memory = sandbox.memory_mb + sandbox.runner_overhead_mb`, flat. The teacher's maximum is `memory_mb`, so even a program allowed that much fits next to the runner (about 21 MB) and the interpreter and is measured; beyond the container it is `mle` (D49). Worst case on the server: `worker.concurrency × (memory_mb + runner_overhead_mb)`.
- **Time:** `container deadline = build + min(cases × (time_limit_ms / 1000 + step margin), sandbox.timeout_s) + startup margin` (in seconds; the step margin, `runner.STEP_MARGIN_S` = `GROUP_REAP_TIMEOUT_S + 0.5 s`, covers the runner's work outside a step's clock; `build` is `build_time_limit_ms / 1000 + step margin`, or 0 without a build). The check in `config.py` requires `worker.job_timeout_s ≥ sandbox.timeout_s + the longest build of any profile (rounded up) + worker.lease_margin_s`; the startup margin and the container's removal fit inside `lease_margin_s`. The deadline counts from when the host writes the request: a job thread's ready container (NFR-18, ticket 086) may have waited up to `sandbox.ready_max_age_s` before it, with its runner blocked on reading stdin.
- **Output:** the host reads at most one bounded line per case, plus one for the build when there is one.

### What the runner does to stop a case
Each case starts with `start_new_session=True`, so the program is the leader of its own process group. On any limit, the runner sends `SIGKILL` to the whole group (`os.killpg`), waits for it, and reports the case. Every case runs in its own fresh scratch directory (its working directory and `TMPDIR`) that is deleted afterwards, and the code file is rewritten there for each case. After every case, however it ended, the whole group is killed once more so a background process cannot reach the next case. The runner then waits (at most 1 s) until every process of the group has been reaped: inside the container the runner is process 1 and inherits the orphans of a killed program, and a dead but unreaped process keeps occupying a slot of `--pids-limit`, so without this a fork bomb in one case would leave the following cases unable to start any process. A process that calls `setsid` leaves the group and survives until the container ends; the pids limit and the container deadline bound the damage (such a process could also change `/build` while a later case runs).

