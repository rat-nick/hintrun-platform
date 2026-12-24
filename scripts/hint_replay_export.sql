-- Cases for the hint replay (scripts/hint_replay.py): up to max_cases (default 30)
-- shown hints with everything needed to rebuild their prompt, so prompt variants can
-- be compared on real failures.
--
-- Run on the server, from /opt/hintrun (writes one JSON object per line):
--   sudo docker compose exec -T postgres psql -qAt -U hintrun -d hintrun -f - \
--     < scripts/hint_replay_export.sql > /tmp/hint_cases.jsonl
-- Optional filters, each given with -v and left out for no filter (ticket 119):
--   -v since=2026-12-15       hints created on or after that date (midnight UTC), YYYY-MM-DD only
--   -v prompt_version=v7      only hints of that prompt version
--   -v max_cases=50           at most 50 cases (a whole number), same order as always
--   sudo docker compose exec -T postgres psql -qAt -U hintrun -d hintrun \
--     -v since=2026-12-15 -v prompt_version=v7 -f - \
--     < scripts/hint_replay_export.sql > /tmp/hint_cases.jsonl
-- Copy the file off the server, hand it over, then delete both copies when done.
--
-- Read-only, rolled back. No ids, usernames or names: cases are numbered 1..n. The
-- student's code and the error messages have their comments masked ("# ..." becomes
-- "#" in Python, "; ..." becomes ";" in NASM, "// ..." becomes "//" and "/* ... */"
-- keeps only its line breaks in C and C++), because a comment is where a name would
-- be. Line numbers stay the same. Each case carries its language and the reference's
-- (ticket 032): the replay uses the reference only when they match (FR-54).
--
-- Teachers' better hints (FR-64, ticket 042) go along as `teacher_hints`: their texts
-- only, never who wrote them. A rejected hint is exported only when a teacher improved
-- it; then `shown_hint.shown` is false, and its text has comments masked like the code,
-- since a rejected hint often quotes the code. In the hint's and the teachers' texts
-- every word of the student's name (3 letters or more, any case) becomes "[ime]": a
-- teacher may address the student. Inflected forms are caught by the word's stem
-- ("Marka" for Marko); a changed stem ("Luci" for Luka) is not, so the form also asks
-- teachers not to write the name.
--
-- Picked, in this order until there are max_cases (30): every hint a teacher improved, every hint
-- rated "not helpful", up to 5 rated "helpful" for contrast, then hints whose target
-- test still failed on the student's next submission.

\set ON_ERROR_STOP on

-- An unset variable becomes the empty string, which means "no filter". The values
-- reach the query only as psql literals (:'name'), never as SQL text.
\if :{?since}
\else
    \set since ''
\endif
\if :{?prompt_version}
\else
    \set prompt_version ''
\endif
\if :{?max_cases}
\else
    \set max_cases 30
\endif

-- A wrong value stops the script with an error (non-zero exit), never an empty file.
SELECT (:'since' = '' OR :'since' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$') AS since_ok,
       (:'max_cases' ~ '^[0-9]+$' AND :'max_cases' !~ '^0+$') AS max_cases_ok,
       coalesce(nullif(:'since', ''), 'none') AS since_shown,
       coalesce(nullif(:'prompt_version', ''), 'none') AS version_shown
\gset
\warn Filters in effect: since :since_shown, prompt_version :version_shown, max_cases :max_cases
\if :since_ok
\else
    DO $$ BEGIN RAISE EXCEPTION 'since must be YYYY-MM-DD'; END $$;
\endif
\if :max_cases_ok
\else
    DO $$ BEGIN RAISE EXCEPTION 'max_cases must be a whole number of 1 or more'; END $$;
\endif

BEGIN READ ONLY;

WITH candidates AS (
    SELECT
        h.id AS hint_id,
        h.text AS hint_text,
        h.target_test,
        h.leak_check_passed AS shown,
        h.leak_check_reason,
        nm.name_pattern,
        (
            SELECT json_agg(
                regexp_replace(th.text, nm.name_pattern, '[ime]', 'gi')
                ORDER BY th.created_at, th.id
            )
            FROM teacher_hints th
            WHERE th.hint_id = h.id
        ) AS teacher_hints,
        h.prompt_version,
        h.model,
        h.used_reference_solution,
        s.id AS submission_id,
        s.student_id,
        s.assignment_id,
        s.created_at,
        s.code,
        s.language,
        s.time_limit_ms,
        s.memory_limit_mb,
        r.rating
    FROM hints h
    JOIN submissions s ON s.id = h.submission_id
    JOIN students st ON st.id = s.student_id
    LEFT JOIN hint_ratings r ON r.hint_id = h.id
    -- The words of the student's name as one regex, metacharacters escaped. Serbian
    -- names change their ending (Marko, Marka, Markom; Ana, Ani), so each word matches
    -- as its stem, the word without its last letter, plus up to 3 letters (2 for a
    -- 3-letter name). It masks a few other words too; masking too much is the safe side.
    -- With no such word, 'a^', which never matches (^ only matches at the start).
    CROSS JOIN LATERAL (
        SELECT coalesce(
            '\m(' || string_agg(
                regexp_replace(left(w, length(w) - 1), '([.^$*+?()\[\]{}|\\-])', '\\\1', 'g')
                    || CASE WHEN length(w) = 3 THEN '\w{0,2}' ELSE '\w{0,3}' END,
                '|'
            ) || ')\M',
            'a^'
        ) AS name_pattern
        FROM regexp_split_to_table(st.name, '\s+') AS w
        WHERE length(w) >= 3
    ) nm
    WHERE h.text IS NOT NULL
      AND (nullif(:'since', '') IS NULL OR h.created_at >= (nullif(:'since', '')::date::timestamp AT TIME ZONE 'UTC'))
      AND (nullif(:'prompt_version', '') IS NULL OR h.prompt_version = :'prompt_version')
      AND (
          h.leak_check_passed
          OR EXISTS (SELECT 1 FROM teacher_hints th WHERE th.hint_id = h.id)
      )
),
with_next AS (
    SELECT
        sh.*,
        (
            SELECT tr.outcome
            FROM submissions s2
            JOIN test_results tr ON tr.submission_id = s2.id AND tr.test_name = sh.target_test
            WHERE s2.student_id = sh.student_id
              AND s2.assignment_id = sh.assignment_id
              AND s2.status = 'done'
              AND (s2.created_at, s2.id) > (sh.created_at, sh.submission_id)
            ORDER BY s2.created_at, s2.id
            LIMIT 1
        ) AS next_outcome_on_target
    FROM candidates sh
),
ranked AS (
    SELECT
        w.*,
        -- Only this first group can hold a rejected hint (see candidates).
        CASE
            WHEN w.teacher_hints IS NOT NULL THEN 'teacher_hint'  -- json_agg of none is NULL
            WHEN w.rating = 'not_helpful' THEN 'rated_not_helpful'
            WHEN w.next_outcome_on_target IS NOT NULL
                 AND w.next_outcome_on_target <> 'passed' THEN 'still_failing_next'
            WHEN w.rating = 'helpful' THEN 'rated_helpful'
        END AS picked_because
    FROM with_next w
),
numbered AS (
    SELECT
        ranked.*,
        row_number() OVER (
            PARTITION BY picked_because ORDER BY md5(hint_id::text)
        ) AS nth_in_group
    FROM ranked
),
picked AS (
    SELECT *
    FROM numbered
    WHERE picked_because IN ('teacher_hint', 'rated_not_helpful', 'still_failing_next')
       OR (picked_because = 'rated_helpful' AND nth_in_group <= 5)
    ORDER BY
        CASE picked_because
            WHEN 'teacher_hint' THEN 0
            WHEN 'rated_not_helpful' THEN 1
            WHEN 'rated_helpful' THEN 2
            ELSE 3
        END,
        md5(hint_id::text)
    LIMIT :'max_cases'::int
),
-- Every text whose comments are masked: the code, the hint (used only when it was not
-- shown) and each test's stderr, which quotes the code's lines.
to_mask AS (
    SELECT hint_id, 'code' AS kind, NULL::bigint AS result_id, code AS text, language
    FROM picked
    UNION ALL
    SELECT hint_id, 'hint', NULL, hint_text, language
    FROM picked
    UNION ALL
    SELECT p.hint_id, 'stderr', tr.id, coalesce(tr.stderr_tail, ''), p.language
    FROM picked p
    JOIN test_results tr ON tr.submission_id = p.submission_id
),
masked AS (
    SELECT
        m.hint_id,
        m.kind,
        m.result_id,
        CASE
            -- C and C++ (ticket 070): "// ..." becomes "//", and "/* ... */" keeps only
            -- its line breaks, so line numbers stay put; #include lines are code. The
            -- text is cut into tokens so that "//" in a string or "*/" in a line
            -- comment is not read as a comment. PostgreSQL takes the longest
            -- alternative at each position: a whole block comment, an unclosed one to
            -- the end, a line comment, a string or character literal, a run of other
            -- characters, or one character.
            WHEN m.language IN ('c', 'cpp') THEN coalesce((
                SELECT string_agg(
                    CASE
                        WHEN t.token[1] LIKE '/*%'
                            THEN '/*' || regexp_replace(t.token[1], '[^\n]', '', 'g') || '*/'
                        WHEN t.token[1] LIKE '//%' THEN '//'
                        ELSE t.token[1]
                    END,
                    '' ORDER BY t.n
                )
                FROM regexp_matches(
                    m.text,
                    '/\*(?:[^*]|\*+[^*/])*\*+/|/\*(?:[^*]|\*+[^*/])*\**$|//[^\n]*'
                    || '|"(?:[^"\\\n]|\\.)*"|''(?:[^''\\\n]|\\.)*''|[^/"'']+|.',
                    'g'
                ) WITH ORDINALITY AS t(token, n)
            ), '')
            -- "# ..." becomes "#" in Python, "; ..." becomes ";" in NASM.
            WHEN m.language = 'nasm' THEN regexp_replace(m.text, ';[^\n]*', ';', 'g')
            ELSE regexp_replace(m.text, '#[^\n]*', '#', 'g')
        END AS text
    FROM to_mask m
)
SELECT json_build_object(
    'case', row_number() OVER (ORDER BY md5(p.hint_id::text)),
    'picked_because', p.picked_because,
    'language', p.language,
    'assignment', json_build_object(
        'description', a.description,
        'reference_solution', a.reference_solution,
        'reference_language', a.reference_language,
        'test_file', a.test_file,
        'time_limit_ms', coalesce(p.time_limit_ms, a.time_limit_ms),
        'memory_limit_mb', coalesce(p.memory_limit_mb, a.memory_limit_mb)
    ),
    'code', (
        SELECT mc.text FROM masked mc WHERE mc.hint_id = p.hint_id AND mc.kind = 'code'
    ),
    'results', (
        SELECT json_agg(json_build_object(
            'name', tr.test_name,
            'hidden', tr.hidden,
            'outcome', tr.outcome,
            'output', tr.output,
            'stderr_tail', (
                SELECT ms.text FROM masked ms
                WHERE ms.hint_id = p.hint_id AND ms.kind = 'stderr' AND ms.result_id = tr.id
            ),
            'duration_ms', tr.duration_ms,
            'peak_memory_kb', tr.peak_memory_kb
        ) ORDER BY tr.id)
        FROM test_results tr
        WHERE tr.submission_id = p.submission_id
    ),
    'shown_hint', json_build_object(
        'text', regexp_replace(
            CASE
                WHEN p.shown THEN p.hint_text
                ELSE (
                    SELECT mh.text FROM masked mh
                    WHERE mh.hint_id = p.hint_id AND mh.kind = 'hint'
                )
            END,
            p.name_pattern, '[ime]', 'gi'
        ),
        'target_test', p.target_test,
        'prompt_version', p.prompt_version,
        'model', p.model,
        'used_reference_solution', p.used_reference_solution,
        -- false only for a rejected hint a teacher improved; then the rule it broke
        'shown', p.shown,
        'leak_check_reason', p.leak_check_reason
    ),
    'teacher_hints', coalesce(p.teacher_hints, '[]'::json),
    'rating', p.rating,
    'next_outcome_on_target', p.next_outcome_on_target
)
FROM picked p
JOIN assignments a ON a.id = p.assignment_id;

ROLLBACK;
