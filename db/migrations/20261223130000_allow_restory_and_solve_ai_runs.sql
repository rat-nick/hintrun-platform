-- migrate:up
-- FR-119 and FR-120 (tickets 188, 189): two more assignment AI actions, "restory" (a
-- story opening, the task locked) and "solve" (a reference solution from the text).
-- Only the action list widens: every existing row passes the new check unchanged.
ALTER TABLE assignment_ai_runs
    DROP CONSTRAINT assignment_ai_runs_action_check,
    ADD CONSTRAINT assignment_ai_runs_action_check
        CHECK (action IN ('tests', 'clarity', 'own_check', 'restory', 'solve'));

-- migrate:down
-- Loses the runs of the two actions (their proposals and what they cost), then puts the
-- old list back.
DELETE FROM assignment_ai_runs WHERE action IN ('restory', 'solve');
ALTER TABLE assignment_ai_runs
    DROP CONSTRAINT assignment_ai_runs_action_check,
    ADD CONSTRAINT assignment_ai_runs_action_check
        CHECK (action IN ('tests', 'clarity', 'own_check'));
