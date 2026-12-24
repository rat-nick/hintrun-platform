-- migrate:up
ALTER TABLE test_results ADD COLUMN stderr_tail TEXT;
ALTER TABLE test_results ADD COLUMN hidden BOOLEAN NOT NULL DEFAULT FALSE;

-- migrate:down
ALTER TABLE test_results DROP COLUMN stderr_tail;
ALTER TABLE test_results DROP COLUMN hidden;

