-- migrate:up
-- FR-95 (ticket 110): people from schools and universities who left their contact on the
-- landing page. Adults' contact data, kept only with consent and deleted on request
-- (requirements 5.2); never logged and never sent to the LLM. No IP address is stored.
CREATE TABLE waitlist_entries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- As typed (trimmed); one entry per address in any letter case (the index below).
    email varchar(254) NOT NULL,
    name varchar(200) NOT NULL,
    institution varchar(200) NOT NULL,
    role text NOT NULL
        CHECK (role IN ('teacher', 'school_leadership', 'university', 'other')),
    message varchar(1000),
    -- The page language the visitor used, so a reply can be in it.
    language text NOT NULL CHECK (language IN ('sr', 'en')),
    -- When the consent box was ticked; a repeated signup renews it.
    consented_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX idx_waitlist_entries_email_lower ON waitlist_entries (lower(email));

-- migrate:down
-- Destroys every waitlist entry: export the list from the admin page first.
DROP TABLE waitlist_entries;
