CREATE TABLE users (
    id uuid PRIMARY KEY,
    username text NOT NULL UNIQUE,
    role text NOT NULL CHECK (role IN ('analyst','reviewer','reader')),
    active boolean NOT NULL DEFAULT true,
    password_hash text NOT NULL
);
CREATE TABLE datasets (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    checksum char(64) NOT NULL,
    rows jsonb NOT NULL CHECK (jsonb_typeof(rows) = 'array'),
    row_count integer NOT NULL CHECK (row_count BETWEEN 1 AND 5000),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE runs (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed')),
    request_key text,
    parameters jsonb NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    claim_token uuid,
    lease_until timestamptz,
    report jsonb,
    failure text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (created_by, request_key),
    CHECK ((state='running') = (lease_until IS NOT NULL AND claim_token IS NOT NULL)),
    CHECK ((state='succeeded') = (report IS NOT NULL)),
    CHECK ((state='failed') = (failure IS NOT NULL)),
    CHECK ((state IN ('succeeded','failed')) = (finished_at IS NOT NULL))
);
CREATE TABLE reviews (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    reviewer_id uuid NOT NULL REFERENCES users(id),
    verdict text NOT NULL CHECK (verdict IN ('approve','reject')),
    note text NOT NULL CHECK (char_length(note) BETWEEN 8 AND 600),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE audit_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id uuid REFERENCES users(id),
    action text NOT NULL,
    resource text NOT NULL,
    details jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX runs_dispatch ON runs (state, created_at, id) WHERE state IN ('queued','running');
CREATE INDEX audit_resource ON audit_events (resource, id DESC);
