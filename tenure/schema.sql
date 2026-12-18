-- Idempotent: runs on every start.

DO $$ BEGIN
  CREATE TYPE stage AS ENUM ('sandbox', 'supervised', 'production', 'paused');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
  CREATE TYPE task_status AS ENUM (
    'queued', 'running',
    'awaiting_review',  -- supervised: a person approves, edits or rejects
    'held',             -- reviewer blocked it, or the harness wasn't sure
    'sent', 'rejected', 'sandboxed', 'failed');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS employees (
  id               text PRIMARY KEY,
  template         text NOT NULL,
  template_version int NOT NULL,
  stage            stage NOT NULL DEFAULT 'sandbox',
  paused_from      stage,
  streak           int NOT NULL DEFAULT 0,
  note             text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS stage_events (
  id          bigserial PRIMARY KEY,
  employee_id text NOT NULL REFERENCES employees(id),
  from_stage  stage,
  to_stage    stage NOT NULL,
  reason      text NOT NULL,
  at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tasks (
  id          bigserial PRIMARY KEY,
  employee_id text NOT NULL REFERENCES employees(id),
  idem_key    text NOT NULL UNIQUE,
  input       jsonb NOT NULL,
  is_eval     boolean NOT NULL DEFAULT false,
  status      task_status NOT NULL DEFAULT 'queued',
  attempts    int NOT NULL DEFAULT 0,
  run_after   timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz,
  worker_id   text,
  last_error  text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tasks_due ON tasks (run_after) WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS runs (
  id          bigserial PRIMARY KEY,
  task_id     bigint NOT NULL REFERENCES tasks(id),
  employee_id text NOT NULL,
  stage       stage NOT NULL,
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  outcome     text,
  error       text,
  trace       jsonb NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS model_calls (
  id          bigserial PRIMARY KEY,
  run_id      bigint REFERENCES runs(id),
  employee_id text NOT NULL,
  purpose     text NOT NULL,          -- 'work' or 'review'
  model       text NOT NULL,
  ok          boolean NOT NULL,
  error       text,
  tokens_in   int NOT NULL DEFAULT 0,
  tokens_out  int NOT NULL DEFAULT 0,
  cost_usd    numeric(10, 6) NOT NULL DEFAULT 0,
  latency_ms  int NOT NULL DEFAULT 0,
  at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS model_calls_spend ON model_calls (employee_id, at);

CREATE TABLE IF NOT EXISTS drafts (
  task_id      bigint PRIMARY KEY REFERENCES tasks(id),
  output       jsonb NOT NULL,
  review       jsonb NOT NULL,
  tool_results jsonb NOT NULL DEFAULT '[]',  -- what the reviewer checked figures against
  human_action text,                  -- approved / edited / rejected
  final_text   text,
  decided_by   text,
  decided_at   timestamptz
);

-- one row per message that left the building
CREATE TABLE IF NOT EXISTS outbox (
  task_id  bigint PRIMARY KEY REFERENCES tasks(id),
  channel  text NOT NULL,
  to_addr  text NOT NULL,
  body     text NOT NULL,
  sent_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS breakers (
  model      text PRIMARY KEY,
  failures   int NOT NULL DEFAULT 0,
  open_until timestamptz
);

CREATE TABLE IF NOT EXISTS eval_runs (
  id               bigserial PRIMARY KEY,
  employee_id      text NOT NULL REFERENCES employees(id),
  template_version int NOT NULL,
  cases            int NOT NULL,
  passed           int NOT NULL,
  cost_usd         numeric(10, 6) NOT NULL DEFAULT 0,
  details          jsonb NOT NULL,
  at               timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS heartbeats (
  worker_id text PRIMARY KEY,
  at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS alerts (
  key         text PRIMARY KEY,
  message     text NOT NULL,
  first_at    timestamptz NOT NULL DEFAULT now(),
  last_sent   timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz
);

-- scripted backend only: faults queued from the ops page, picked up by any worker
CREATE TABLE IF NOT EXISTS demo_faults (
  id    bigserial PRIMARY KEY,
  model text NOT NULL,
  fault text NOT NULL
);

-- what each employee is doing right now, step by step, for the floor view
CREATE TABLE IF NOT EXISTS events (
  id          bigserial PRIMARY KEY,
  at          timestamptz NOT NULL DEFAULT now(),
  actor       text NOT NULL,      -- employee id, or 'reviewer'
  employee_id text NOT NULL,
  task_id     bigint,
  kind        text NOT NULL,
  text        text NOT NULL
);
CREATE INDEX IF NOT EXISTS events_recent ON events (id DESC);
