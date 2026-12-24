-- migrate:up
-- FR-98 (ticket 123): the teacher chooses on the draft request form whether the task is
-- told as a story, and which functions and libraries its solution must not use. The
-- defaults are what every draft got before: no story, no bans, so existing drafts read
-- the same. The app validates the names (identifiers or dotted names, at most
-- drafts.forbidden_max_names of them) before it queues a draft; no CHECK here.
ALTER TABLE assignment_drafts ADD COLUMN story boolean NOT NULL DEFAULT false;
ALTER TABLE assignment_drafts ADD COLUMN forbidden text[] NOT NULL DEFAULT '{}';

-- migrate:down
ALTER TABLE assignment_drafts DROP COLUMN forbidden;
ALTER TABLE assignment_drafts DROP COLUMN story;
