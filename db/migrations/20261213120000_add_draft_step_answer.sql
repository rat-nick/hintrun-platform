-- migrate:up
-- FR-90 (ticket 113): an LLM step keeps the model's answer, so a draft's run can be
-- read and evaluated afterwards. A draft prompt holds no student data (D67), so neither
-- does its answer. Cut to drafts.step_answer_max_chars before it is written (config,
-- not a schema bound: the setting may change). Existing steps keep null: their answer
-- was never kept. Only an LLM step has one.
ALTER TABLE draft_steps ADD COLUMN answer text;
ALTER TABLE draft_steps ADD CONSTRAINT draft_steps_answer_only_llm
    CHECK (kind = 'llm' OR answer IS NULL);

-- migrate:down
-- Destroys every stored answer (evaluation data, section 7): back up first.
ALTER TABLE draft_steps DROP CONSTRAINT draft_steps_answer_only_llm;
ALTER TABLE draft_steps DROP COLUMN answer;
