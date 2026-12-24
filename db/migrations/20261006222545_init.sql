-- migrate:up

CREATE TABLE teachers (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    email VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX idx_teachers_email_lower on teachers(LOWER(email));

CREATE TABLE classes (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    teacher_id BIGINT NOT NULL REFERENCES teachers(id),
    name VARCHAR(255) NOT NULL,
    class_code VARCHAR(10) NOT NULL UNIQUE,
    CONSTRAINT classes_class_code_format CHECK (class_code ~ '^[A-Z0-9]{10}$'),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_classes_teacher_id on classes(teacher_id);

CREATE TABLE students (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    username VARCHAR(30) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login TIMESTAMPTZ
);

CREATE UNIQUE INDEX idx_students_username_lower on students(LOWER(username));

CREATE TABLE enrollments (
    student_id BIGINT NOT NULL REFERENCES students(id),
    class_id BIGINT NOT NULL REFERENCES classes(id),
    enrolled_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (student_id, class_id)
);

CREATE INDEX idx_enrollments_class_id on enrollments(class_id);

CREATE TABLE assignments (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    class_id BIGINT NOT NULL REFERENCES classes(id),
    title VARCHAR(255) NOT NULL,
    description TEXT NOT NULL,
    reference_solution TEXT,
    test_file TEXT NOT NULL,
    time_limit_ms INTEGER NOT NULL CHECK (time_limit_ms > 0),
    memory_limit_mb INTEGER NOT NULL CHECK (memory_limit_mb > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    open BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_assignments_class_id on assignments(class_id);

CREATE TABLE submissions (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    assignment_id BIGINT NOT NULL REFERENCES assignments(id),
    student_id BIGINT NOT NULL REFERENCES students(id),
    code TEXT NOT NULL CHECK (LENGTH(code) <= 20000),
    status VARCHAR(20) NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')) DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    error_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    locked_until TIMESTAMPTZ
);

CREATE INDEX idx_submissions_assignment_id on submissions(assignment_id);
CREATE INDEX idx_available_submissions on submissions(created_at) WHERE status IN ('queued', 'running');
CREATE INDEX idx_submissions_student_assignment_created on submissions(student_id, assignment_id, created_at);

CREATE TABLE test_results (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    submission_id BIGINT NOT NULL REFERENCES submissions(id),
    test_name TEXT NOT NULL,
    outcome VARCHAR(20) NOT NULL CHECK (outcome IN ('passed', 'failed', 'error', 'tle', 'mle', 'ole')),
    output TEXT,
    duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
    UNIQUE (submission_id, test_name)
);

CREATE TABLE hints (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    submission_id BIGINT NOT NULL REFERENCES submissions(id) UNIQUE,
    text TEXT,
    target_test TEXT,
    prompt_version VARCHAR(100) NOT NULL,
    model VARCHAR(100) NOT NULL,
    used_reference_solution BOOLEAN NOT NULL DEFAULT FALSE,
    latency_ms INTEGER CHECK (latency_ms >= 0), -- cumulative in milliseconds for all API calls made to generate the hint
    input_tokens INTEGER CHECK (input_tokens >= 0), -- cumulative number of input tokens for all API calls made to generate the hint
    output_tokens INTEGER CHECK (output_tokens >= 0), -- cumulative number of output tokens for all API calls made to generate the hint
    cost NUMERIC(10, 7) CHECK (cost >= 0), -- cumulative cost for all API calls made to generate the hint
    attempts INTEGER NOT NULL CHECK (attempts >= 1),
    currency VARCHAR(10),
    leak_check_passed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    error_reason TEXT CHECK (error_reason IN ('invalid_output', 'provider_error', 'timeout')),
    CONSTRAINT hints_error_xor_content CHECK ((error_reason IS NULL AND text IS NOT NULL AND target_test IS NOT NULL) OR (error_reason IS NOT NULL AND text IS NULL AND target_test IS NULL)),
    CONSTRAINT cost_requires_currency CHECK (cost IS NULL OR currency IS NOT NULL),
    CONSTRAINT leak_check_requires_non_error_row CHECK (leak_check_passed IS FALSE OR error_reason IS NULL)
);

CREATE TABLE hint_ratings (
    id BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    student_id BIGINT NOT NULL REFERENCES students(id),
    hint_id BIGINT NOT NULL REFERENCES hints(id),
    rating VARCHAR(20) NOT NULL CHECK (rating IN ('helpful', 'not_helpful')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (hint_id, student_id)
);

-- migrate:down
DROP TABLE IF EXISTS hint_ratings;
DROP TABLE IF EXISTS hints;
DROP TABLE IF EXISTS test_results;
DROP TABLE IF EXISTS submissions;
DROP TABLE IF EXISTS assignments;
DROP TABLE IF EXISTS enrollments;
DROP TABLE IF EXISTS students;
DROP TABLE IF EXISTS classes;
DROP TABLE IF EXISTS teachers;