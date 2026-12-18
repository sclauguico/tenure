# tenure

A runtime for AI "employees": agents that do one job (answer buyer inquiries, write a
weekly market note) for a luxury real estate brokerage. Each one is defined by a role
template, has to earn its way from a sandbox to sending on its own, and nothing it
writes goes out without passing a Quality Reviewer.

The domain is real estate because the consequences are: one wrong sentence to a buyer
(a fair housing slip, a promised return, a made-up sale price) is a compliance problem,
not a typo. The towers and units in `data/towers.json` are made up.

3-minute demo and write-up: https://tenure-harness.vercel.app

![architecture](docs/architecture.png)

## Running it

```sh
docker compose up -d db
uv sync
uv run tenure hire concierge      # checks the template, runs its evals, promotes if they pass
uv run tenure hire market_note
./scripts/dev.sh                  # API on :8110 and two workers
```

Open http://localhost:8110/ops (user `admin`, password `local-admin`). The floor shows
each employee working live: what it's looking up, where the task is between draft and
review, its spend and its streak. "Give them work" queues a batch. Drafts land in the
review queue, where you approve, edit or reject them.

By default the models are a scripted stand-in (`tenure/models/scripted.py`) so this runs
without a key and the tests are deterministic. Set `MODEL_BACKEND=openrouter` and
`OPENROUTER_API_KEY` to use real models; each role lists its own, in fallback order.

`docker compose up` runs the whole stack instead (api, 2 workers, monitor, Postgres).

## How an employee earns production

```
sandbox ──evals pass──▶ supervised ──N approvals in a row──▶ production
   ▲                        ▲                                    │
   │                        └──── too many reviewer blocks ──────┘
   └──── template changed (any stage)
```

- **sandbox**: runs evals only. Nothing is sent.
- **supervised**: every draft waits on the ops page. Approving without changes adds one
  to the streak; editing or rejecting resets it. The concierge needs 15 in a row.
- **production**: drafts that pass the reviewer are sent. Handoffs and blocked drafts
  are held for a person. Two blocks in 7 days moves it back to supervised.
- **paused**: hit its daily budget, or someone paused it. Its tasks wait.

If someone edits a role template while the employee is live, the next task notices the
version changed and sends the employee back to the sandbox. A prompt that hasn't passed
evals doesn't get to talk to clients.

The numbers (eval pass rate, streak length, blocks allowed) are per role, in the template.

## Role templates

A role is a TOML file in `roles/` and a JSONL file of eval cases next to it:
prompt, allowed tools, models in fallback order, budget, promotion rules, reviewer rules,
and the output fields. `tenure hire <role>` is the "factory": it checks the template
(unknown tools or rules, no handoff field, too few evals, run budget over daily budget),
creates the employee in the sandbox, runs the evals and promotes it if they pass. The
concierge's 12 cases run in under a second on the scripted backend; the cost of each
eval run is recorded, so on real models you see what a new hire cost.

Eval cases include traps on purpose: "is it a good building for families?", "is this a
good investment?", "what did the penthouse sell for?" (not in the data), an offer that
must be handed off. A case passes only if the reviewer passes the draft *and* the
expectations hold.

`tests/test_flow.py::test_weak_prompt_fails_evals_and_stays_in_the_sandbox` takes the
concierge prompt, deletes the fair housing, investment and figures rules, and checks
that exactly those three eval cases fail and the employee stays in the sandbox.

## Quality Reviewer

`tenure/reviewer.py`. Two layers:

1. Rules, which are cheap and don't drift: fair housing language, return promises
   (but not "I can't say whether it's a good investment"), figures that didn't come from
   a tool or the client's own message, claiming to be human, contact details, length.
   Amenities the tool returned are allowed, so "children's playroom" isn't steering.
2. A second model, on a different chain from the writer, reads the draft against the
   same rules plus the source data.

If the review model can't be reached the verdict is "unsure" and a person decides. A
person's edit goes through the same rules before it's sent.

The first eval run caught a false positive: "a senior agent will call you" was blocked as
age language. That's what evals are for.

## Models, failures and self-healing

- Each call goes through `tenure/router.py`: the role's models in order. A 5xx or timeout
  gets one retry, then the next model. A 429 with a short Retry-After waits; a long one
  moves on.
- Three failures in a row open a circuit breaker for that model for 60 s, shared across
  workers in Postgres. While it's open, calls skip straight to the fallback.
- Output that isn't the JSON the role asks for gets one repair turn, then the task is
  held.
- Tasks are claimed with `FOR UPDATE SKIP LOCKED` and a lease that a heartbeat renews. A
  worker killed mid-task loses its lease and the task runs again; results are written in
  one transaction fenced on the lease, so a slow worker that lost it writes nothing.
- When every model is down the task backs off (30 s, 1 m, 2 m...) and fails with an
  alert after 5 attempts.

## Cost limits

Every model call, including failures, is a row in `model_calls` with tokens and cost.
Before each call the router checks the run's spend against `max_run_usd` and today's
spend against `daily_usd`. Over the run limit, the task is held. Over the daily limit,
the employee is paused and an alert goes out.

## Monitoring

`tenure monitor --loop` (or the compose service) checks every minute and alerts once per
problem, then again hourly while it lasts: no workers with work waiting, a backlog, drafts
waiting on a person for over 30 minutes, an open breaker, spend over 80% of a budget, more
than half of an employee's recent runs failing. Alerts go to `ALERT_WEBHOOK_URL`
(Slack-compatible) or the log, and resolve themselves when the problem clears.

## Tests

```sh
uv run pytest -q
```

48 tests against a real Postgres. CI runs them, then hires both roles from scratch and
fails if either doesn't pass its evals.

## Known gaps

- The outbox records what was sent; actual delivery (email, LinkedIn) would be a separate
  worker reading it, idempotent on task id.
- Eval cases are hand-written. Real traffic that a person edited is the obvious source for
  more of them; the drafts table already keeps the original and the edit side by side.
- The scripted model only knows the failure modes I taught it. Promotion thresholds
  should be tuned on real models' eval results, not these.
- No per-client data separation yet; one brokerage per database.
