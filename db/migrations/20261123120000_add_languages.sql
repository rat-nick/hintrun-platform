-- migrate:up
-- FR-52 to FR-54 (ticket 030): languages are profile names from the configuration.
-- The app accepts only names of configured profiles; the database checks the form only,
-- so a profile removed from the configuration never makes stored rows invalid.

-- FR-52: the languages a class allows. Empty means every configured language.
ALTER TABLE classes ADD COLUMN languages TEXT[] NOT NULL DEFAULT '{}';
-- Classes that exist before this migration were made for Python: they keep exactly the
-- pages they have, even once a second language is configured. New classes start with
-- the empty list (every configured language) until their teacher narrows it.
UPDATE classes SET languages = '{python}';
-- Every element in the same form as the two columns below. The joined text is checked;
-- splitting it again must give the array back, so an element holding a comma, or a
-- NULL one (array_to_string skips those), cannot pass as well-formed names.
ALTER TABLE classes ADD CONSTRAINT classes_languages_format
    CHECK (
        array_to_string(languages, ',') ~ '^([a-z][a-z0-9_-]{0,31}(,|$))*$'
        AND string_to_array(array_to_string(languages, ','), ',') = languages
    );

-- FR-53: the language of each submission. Every existing submission is Python.
ALTER TABLE submissions ADD COLUMN language TEXT NOT NULL DEFAULT 'python';
ALTER TABLE submissions ADD CONSTRAINT submissions_language_format
    CHECK (language ~ '^[a-z][a-z0-9_-]{0,31}$');

-- FR-54: the language of the reference solution; it reaches the prompt and the leak
-- check only for submissions in the same language.
ALTER TABLE assignments ADD COLUMN reference_language TEXT NOT NULL DEFAULT 'python';
ALTER TABLE assignments ADD CONSTRAINT assignments_reference_language_format
    CHECK (reference_language ~ '^[a-z][a-z0-9_-]{0,31}$');

-- migrate:down
ALTER TABLE assignments DROP CONSTRAINT assignments_reference_language_format;
ALTER TABLE assignments DROP COLUMN reference_language;
ALTER TABLE submissions DROP CONSTRAINT submissions_language_format;
ALTER TABLE submissions DROP COLUMN language;
ALTER TABLE classes DROP CONSTRAINT classes_languages_format;
ALTER TABLE classes DROP COLUMN languages;
