-- migrate:up
ALTER TABLE hints ADD COLUMN leak_check_reason VARCHAR(30)
    CONSTRAINT hints_leak_check_reason_values CHECK (leak_check_reason IN ('code_block', 'long_code_line', 'reference_similarity'));

-- A reason only makes sense for a hint that was obtained and then rejected.
ALTER TABLE hints ADD CONSTRAINT hints_leak_reason_only_when_rejected
    CHECK (leak_check_reason IS NULL OR (leak_check_passed IS FALSE AND error_reason IS NULL));

-- migrate:down
ALTER TABLE hints DROP CONSTRAINT hints_leak_reason_only_when_rejected;
ALTER TABLE hints DROP COLUMN leak_check_reason;
