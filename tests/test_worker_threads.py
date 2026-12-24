import threading

from hintrun.worker import start_threads, wait_until_one_dies


def test_start_threads_runs_the_target_once_per_thread() -> None:
    calls = []
    lock = threading.Lock()

    def target() -> None:
        with lock:
            calls.append(threading.current_thread().name)

    threads = start_threads("job", 3, target)
    for thread in threads:
        thread.join(timeout=5)

    assert sorted(calls) == ["job-0", "job-1", "job-2"]
    # Daemon threads do not keep the process alive after main() exits.
    assert all(thread.daemon for thread in threads)


def test_wait_returns_the_thread_that_stopped_while_others_keep_running() -> None:
    release = threading.Event()
    stop_job_1 = threading.Event()

    def target() -> None:
        if threading.current_thread().name == "job-1":
            stop_job_1.wait(timeout=5)
            return  # a job loop that died
        release.wait(timeout=5)

    threads = start_threads("job", 3, target)
    stop_job_1.set()
    try:
        dead = wait_until_one_dies(threads, poll_interval_s=0.01)
    finally:
        release.set()

    assert dead.name == "job-1"
