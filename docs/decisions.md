# Decisions

The choices that shaped HintRun, what each one costs, and what would change it. Numbers match the `D` labels in code comments; gaps are decisions that only concern the private repository.

## Platform

**D9. Flask, not FastAPI.** The pages are server-rendered and slow work happens in a worker, so async buys little. *Cost:* no generated API docs, which nothing here needs.

**D10. Server-rendered HTML with htmx, no JavaScript framework.** The app is forms and tables. *Cost:* a few live pages need careful partial updates.

**D11. PostgreSQL as the job queue.** One system fewer to run, and `SKIP LOCKED` is correct at this scale. *Revisit if* one database can no longer keep up.

**D21. Plain SQL with psycopg, no ORM.** The queue needs raw SQL anyway, and the schema can be read as one file. *Cost:* more SQL to write by hand.

**D25. Jobs are claimed with fixed-length leases.** One query handles crashes and retries; no heartbeat, no reaper process. *Cost:* a crashed job waits for its lease to expire.

**D45. Threads in one worker process.** Jobs wait on Docker and the LLM, not on the CPU. In a local load test with 30 submissions in the same second, the 95th percentile from submit to result fell from 58 s to 10.6 s. Spread over a minute it was 2.1 s. *Cost:* one worker process only, because start-up cleanup removes every sandbox container.

**D44. The worker runs on the host, not in a container.** In a container it would need the Docker socket, so one bug in the worker could become a host compromise.

## Running untrusted code

**D12. Student code runs only in throwaway containers.** *Known limit:* Docker shares the host kernel and is not a strong security boundary. gVisor is the next step.

**D23. Teachers write input and expected output, not pytest.** Teachers don't write pytest, and a harness sharing a process with student code can be tampered with. Verdicts are computed on the host.

**D49. Memory over the limit is measured, not killed.** A student can be told "your logic is right, your memory use is not". *Cost:* hungry programs really use the memory, up to the container's limit.

**D53. The worker checks the image's runner hash.** A worker once ran against a stale image and every job failed. Now it refuses to start and says what to rebuild.

**D55. Languages are profiles in config.** One runner handles all of them; a language is a build command, a run command and an image. *Cost:* students can run native code, so the hostile-program suite also runs as native programs.

**D65. Flask tests fork from one warm process.** Importing Flask for every test dominated the run time. *Cost:* a more complex runner, with a fallback to the slow path.

## Hints

**D34, D47. Hints come after results, and only on request.** Results never wait for the LLM, students try first, and a daily limit caps the cost. *Cost:* hint data describes the students who ask, not the whole class.

**D35. A timed-out LLM call is not retried.** The provider is probably overloaded, and a retry would block the thread for nothing.

**D36. A hint that fails the leak check is not retried.** Otherwise the check becomes a filter the model can reroll. *Cost:* that student gets no hint for that attempt.

**D37. OpenAI, `gpt-4.1-mini`.** It replaced `gpt-4o-mini` after a replay on synthetic cases, where the smaller model misdiagnosed bugs or gave the fix away too often. *Cost:* student code goes to an outside vendor, which the school has to approve.

**D39. The model never sees hidden test names.** A name such as "negative numbers" describes the input, and a model that never saw it cannot repeat it. *Cost:* hints about hidden tests are vaguer.

**D57. Each language has its own prompt and leak rules.** `xor eax, eax` can be the whole fix and has none of the characters that mark Python code.

## The drafting agent

**D67. A fixed graph with a bounded loop, not a free tool-calling agent.** Drafting has a real verifier (the sandbox), so the steps are known in advance. A fixed graph is easier to test, to budget and to explain. *Next step:* letting the model choose its tools, if the fixed graph turns out to limit quality.

**Expected outputs of hidden tests come from running code.** In early runs the model miscounted longer examples and did not correct itself when shown the right output. *Cost:* hidden tests trust the reference, so the visible ones have to check it.

**A surviving wrong solution is reported, not hidden.** Some "wrong" solutions turn out to be correct, so the agent cannot always tell a weak test from a harmless variant. The teacher can.

**D69. Every AI result is a proposal.** Nothing changes until the teacher accepts it, and accepted changes can be undone.

## Privacy

**D17. Name and school username only.** No contact data, and only the internal ID in logs, prompts and exports.

**D42. Logging through an allowlist.** A careless log call should not be able to leak a minor's code or name. *Cost:* debugging has less to go on; tracebacks are reduced to the exception type.

**D46. Students must replace their first password.** The teacher who hands it out knows it.

## How it is built

**D48. Claude Code implements; I direct.** I wrote the first version of the core, then moved to writing specifications and deciding trade-offs. *Cost:* most code review is done by Claude too, so the automated checks (strict types, the hostile-program suite, browser tests) carry more weight.
