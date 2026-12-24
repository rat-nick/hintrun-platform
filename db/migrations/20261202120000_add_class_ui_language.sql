-- migrate:up
-- FR-85 (ticket 073, D64): the language a class's students see their pages (and, from
-- 076, their hints) in. Existing classes become Serbian, which is what they show today;
-- nothing else changes.
ALTER TABLE classes ADD COLUMN ui_language text NOT NULL DEFAULT 'sr';
ALTER TABLE classes ADD CONSTRAINT classes_ui_language_known
    CHECK (ui_language IN ('sr', 'en'));

-- migrate:down
ALTER TABLE classes DROP CONSTRAINT classes_ui_language_known;
ALTER TABLE classes DROP COLUMN ui_language;
