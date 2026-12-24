-- migrate:up
-- TRUE by default: every account created by any path (import, CLI, a future one) must
-- choose its own password at the first login, because whoever created it knows the
-- initial one. Existing students get TRUE as well, for the same reason (D46).
ALTER TABLE students ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT TRUE;

-- migrate:down
ALTER TABLE students DROP COLUMN must_change_password;
