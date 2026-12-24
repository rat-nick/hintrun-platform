-- migrate:up
-- FR-99 (ticket 129): each account keeps its theme, so it follows the user to any PC.
-- 'system' follows the device (no data-theme on the page), which is what every page did
-- before, so existing accounts look the same after the deploy. A theme is a display
-- preference, not personal data (D17, D22).
ALTER TABLE teachers ADD COLUMN theme text NOT NULL DEFAULT 'system'
    CONSTRAINT teachers_theme_check CHECK (theme IN ('system', 'light', 'dark'));
ALTER TABLE students ADD COLUMN theme text NOT NULL DEFAULT 'system'
    CONSTRAINT students_theme_check CHECK (theme IN ('system', 'light', 'dark'));

-- migrate:down
-- Loses only the users' theme choices; pages fall back to following the device.
ALTER TABLE students DROP COLUMN theme;
ALTER TABLE teachers DROP COLUMN theme;
