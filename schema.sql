CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Financial invariant, enforced by the database:
--   One customer generation attempt must never produce two billable provider
--   generations without an independently authorized new attempt.
--
-- Enforced structurally: a billable provider call REQUIRES an authorization
-- row, and each authorization can be consumed exactly once. Neither Temporal
-- nor an ops script nor a manual psql session can bypass it.

CREATE TYPE submission_state AS ENUM (
    'SUBMITTING', 'SUBMITTED', 'UNKNOWN', 'FAILED', 'SUCCEEDED'
);

CREATE TYPE hold_state AS ENUM ('held', 'settled', 'released');

-- One row per customer request. idem_key = Temporal workflow_id.
CREATE TABLE generations (
    idem_key        text PRIMARY KEY,
    user_id         uuid        NOT NULL,
    provider        text        NOT NULL,
    quoted_credits  int         NOT NULL CHECK (quoted_credits > 0),
    state           submission_state NOT NULL DEFAULT 'SUBMITTING',
    escalated_at    timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- THE GATE. A billable provider call may only happen against one of these.
-- Row 1 is minted by the workflow when the customer presses Generate.
-- Any further row requires either:
--   (a) authoritative provider evidence of non-acceptance  (reason/evidence), or
--   (b) a named human  (authorized_by).
CREATE TABLE attempt_authorizations (
    id              bigserial PRIMARY KEY,
    idem_key        text        NOT NULL REFERENCES generations(idem_key),
    seq             int         NOT NULL CHECK (seq >= 1),
    reason          text        NOT NULL,
    evidence        text,
    authorized_by   text,
    created_at      timestamptz NOT NULL DEFAULT now(),

    UNIQUE (idem_key, seq),

    -- Only the first attempt is self-authorizing. Every later attempt must
    -- carry provider evidence or a human name. No silent retries.
    CONSTRAINT later_attempts_need_grounds CHECK (
        seq = 1 OR evidence IS NOT NULL OR authorized_by IS NOT NULL
    )
);

-- One row per actual provider submission that may cost money.
CREATE TABLE provider_submissions (
    id               bigserial PRIMARY KEY,
    idem_key         text   NOT NULL REFERENCES generations(idem_key),
    authorization_id bigint NOT NULL REFERENCES attempt_authorizations(id),
    external_task_id text   NOT NULL,
    provider_job_id  text,
    state            submission_state NOT NULL DEFAULT 'SUBMITTING',
    billable         boolean NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now(),

    -- THE INVARIANT. One authorization, at most one billable submission.
    -- A retry without a fresh authorization row fails here, loudly.
    CONSTRAINT one_billable_per_authorization
        EXCLUDE (authorization_id WITH =) WHERE (billable)
);

CREATE INDEX ON provider_submissions (idem_key);
CREATE UNIQUE INDEX ON provider_submissions (provider_job_id)
    WHERE provider_job_id IS NOT NULL;

-- Credits. Settled or released exactly once, keyed on idem_key.
CREATE TABLE credit_holds (
    hold_id     bigserial PRIMARY KEY,
    idem_key    text UNIQUE NOT NULL REFERENCES generations(idem_key),
    user_id     uuid NOT NULL,
    amount      int  NOT NULL CHECK (amount > 0),
    state       hold_state NOT NULL DEFAULT 'held',
    settled_amount int,
    CONSTRAINT settled_has_amount CHECK (
        (state = 'settled') = (settled_amount IS NOT NULL)
    ),
    CONSTRAINT settled_within_hold CHECK (
        settled_amount IS NULL OR settled_amount <= amount
    )
);

-- A hold in 'held' against an UNKNOWN generation is the stuck-hold queue.
CREATE VIEW unknown_holds AS
SELECT g.idem_key, g.user_id, g.provider, h.amount, g.escalated_at
FROM generations g
JOIN credit_holds h USING (idem_key)
WHERE g.state = 'UNKNOWN' AND h.state = 'held';

-- Customer balances and the append-only ledger the holds settle against.
CREATE TABLE user_credits (
    user_id uuid PRIMARY KEY,
    balance int NOT NULL DEFAULT 0 CHECK (balance >= 0)
);

CREATE TABLE credit_ledger (
    id       bigserial PRIMARY KEY,
    idem_key text UNIQUE NOT NULL,   -- one ledger row per generation, ever
    user_id  uuid NOT NULL,
    delta    int  NOT NULL,          -- negative for a charge
    reason   text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON credit_ledger (user_id, created_at DESC);
CREATE INDEX ON credit_holds (user_id) WHERE state = 'held';
