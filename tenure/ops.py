"""Ops page: /ops

Where a person reviews drafts, watches the employees and their spend, and (with the
scripted backend) breaks a model on purpose to watch the fallback. Server-rendered,
behind basic auth: user "admin", password = ADMIN_TOKEN.
"""

import base64
import hmac
import json
import uuid
from datetime import UTC, datetime
from html import escape
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import db, decisions, evals, harness, promotion, roles, tasks, tools
from .config import settings

router = APIRouter(prefix="/ops")


def auth(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.startswith("Basic "):
        user, _, pw = base64.b64decode(header[6:]).decode(errors="ignore").partition(":")
        if user == "admin" and hmac.compare_digest(pw, settings.admin_token):
            return user
    raise HTTPException(401, headers={"WWW-Authenticate": 'Basic realm="tenure ops"'})


def nav(on: str, waiting: int) -> str:
    badge = f" <span class=badge>{waiting}</span>" if waiting else ""
    return ("<nav>"
            f"<a href='/ops' class='{'on' if on == 'floor' else ''}'>Floor</a>"
            f"<a href='/ops/review' class='{'on' if on == 'review' else ''}'>Review queue{badge}</a>"
            "</nav>")


NAV_CSS = """
nav { display:flex; gap:4px } nav a { text-decoration:none; color:var(--soft); font-size:13px; padding:6px 12px;
  border-radius:7px } nav a.on { background:#eef0f3; color:var(--ink); font-weight:500 }
nav .badge { background:var(--ink); color:#fff; border-radius:9px; padding:0 6px; font-size:11px; margin-left:3px }
"""


def e(v) -> str:
    return escape("" if v is None else str(v))


def ago(ts) -> str:
    if ts is None:
        return ""
    s = int((datetime.now(UTC) - ts).total_seconds())
    return f"{s}s ago" if s < 120 else f"{s // 60}m ago" if s < 7200 else f"{s // 3600}h ago"


def money(v) -> str:
    v = float(v or 0)
    return f"${v:.4f}" if v < 0.1 else f"${v:.2f}"


def back(msg: str = "", anchor: str = "", tab: str = "") -> RedirectResponse:
    q = []
    if msg:
        q.append("msg=" + quote(msg))
    if tab:
        q.append("tab=" + tab)
    return RedirectResponse("/ops/review" + ("?" + "&".join(q) if q else "") + (f"#{anchor}" if anchor else ""),
                            status_code=303)


CSS = """
:root { --ink:#1b1d21; --soft:#5f6570; --faint:#9399a3; --rule:#e7e9ec; --bg:#f6f7f8;
  --card:#fff; --ok:#17784a; --okbg:#e5f3eb; --warn:#9a5800; --warnbg:#fff1db; --bad:#b42318;
  --badbg:#fde9e7; --blue:#2c56c9; --bluebg:#e9effc; }
* { box-sizing:border-box }
body { margin:0; font:14px/1.5 ui-sans-serif,-apple-system,"Segoe UI",sans-serif; color:var(--ink);
  background:var(--bg) }
header { background:var(--card); border-bottom:1px solid var(--rule); position:sticky; top:0; z-index:2 }
header .in { max-width:1160px; margin:0 auto; padding:16px 32px; display:flex; gap:24px; align-items:center;
  flex-wrap:wrap }
header b { font-size:16px; letter-spacing:-.01em }
.today { display:flex; gap:22px; color:var(--soft); font-size:13px; flex-wrap:wrap }
.today strong { color:var(--ink); font-weight:600 }
.live { margin-left:auto; display:inline-flex; align-items:center; gap:6px; font-size:13px; color:var(--soft);
  cursor:pointer; user-select:none }
main { max-width:1160px; margin:0 auto; padding:32px 32px 80px; display:grid; gap:32px }
section { background:var(--card); border:1px solid var(--rule); border-radius:10px; min-width:0 }
section > h2 { font-size:14px; font-weight:600; margin:0; padding:18px 22px 0; display:flex;
  justify-content:space-between; align-items:baseline; gap:12px }
section > h2 small { font-weight:normal; color:var(--faint); font-size:12px }
section > .body { padding:16px 22px 22px }
.emps { display:grid; grid-template-columns:repeat(auto-fit,minmax(330px,1fr)); gap:24px }
.emp { background:var(--card); border:1px solid var(--rule); border-radius:10px; padding:20px 22px;
  display:grid; gap:16px; align-content:start }
.emp .name { display:flex; justify-content:space-between; gap:10px; align-items:baseline }
.emp .name b { font-size:16px } .emp .name span { color:var(--faint); font-size:12px }
.emp .sum { color:var(--soft); font-size:13px; margin-top:2px }
.steps { display:grid; grid-template-columns:repeat(3,1fr); gap:4px }
.steps div { font-size:12px; color:var(--faint); padding-top:8px; border-top:3px solid var(--rule) }
.steps div.done { border-color:#b9c9ef; color:var(--soft) }
.steps div.on { border-color:var(--blue); color:var(--blue); font-weight:600 }
.paused .steps div.on { border-color:var(--warn); color:var(--warn) }
.meter { display:grid; gap:6px; font-size:13px }
.meter .lbl { display:flex; justify-content:space-between; color:var(--soft) }
.meter .lbl b { color:var(--ink); font-weight:500 }
.bar { height:6px; background:#eef0f3; border-radius:3px; overflow:hidden }
.bar i { display:block; height:100%; background:var(--blue); border-radius:3px }
.bar i.warn { background:var(--warn) }
.models { display:flex; flex-wrap:wrap; gap:6px 14px; font-size:12.5px; color:var(--soft) }
.dot { width:7px; height:7px; border-radius:50%; display:inline-block; margin-right:6px; background:var(--ok);
  vertical-align:1px }
.dot.off { background:var(--bad) }
.note { font-size:12.5px; color:var(--faint); border-top:1px solid var(--rule); padding-top:12px }
.row2 { display:flex; gap:10px; flex-wrap:wrap }
.pill { display:inline-block; padding:2px 9px; border-radius:10px; font-size:12px; background:#eef0f3;
  color:var(--soft); white-space:nowrap }
.p-ok { background:var(--okbg); color:var(--ok) } .p-warn { background:var(--warnbg); color:var(--warn) }
.p-bad { background:var(--badbg); color:var(--bad) } .p-blue { background:var(--bluebg); color:var(--blue) }
.draft { padding:22px 0; border-top:1px solid var(--rule); display:grid; gap:14px }
.draft:first-child { border-top:0; padding-top:4px } .draft:last-child { padding-bottom:0 }
.draft .top { display:flex; gap:12px; align-items:center; flex-wrap:wrap; font-size:13px; color:var(--soft) }
.draft .top b { color:var(--ink); font-weight:600 }
.cols { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.3fr); gap:22px }
.quote { background:#f7f8fa; border-radius:8px; padding:14px 16px; font-size:13.5px; white-space:pre-wrap;
  color:#353a42 }
.k { font-size:12px; color:var(--faint); margin-bottom:6px }
textarea { width:100%; font:13.5px/1.55 ui-sans-serif,-apple-system,sans-serif; padding:12px 14px;
  border:1px solid #d5d9de; border-radius:8px; resize:vertical; min-height:170px; color:var(--ink) }
.verdict { font-size:13px; display:grid; gap:6px }
.verdict .f { color:var(--bad) }
.runline { font-size:12.5px; color:var(--faint) }
.actions { display:flex; gap:10px; flex-wrap:wrap; justify-content:flex-end }
button { font:inherit; font-size:13px; font-weight:500; padding:8px 14px; border-radius:6px; cursor:pointer;
  border:1px solid #d5d9de; background:#fff; color:var(--ink); min-height:36px }
button.primary { background:var(--ink); color:#fff; border-color:var(--ink) }
button.quiet { border-color:transparent; color:var(--soft) }
button:hover { border-color:var(--ink) }
form.inline { display:inline }
.calm { display:flex; align-items:center; gap:10px; color:var(--soft) }
.calm::before { content:""; width:8px; height:8px; border-radius:50%; background:var(--ok) }
.two { display:grid; grid-template-columns:1.4fr 1fr; gap:24px; align-items:start }
form.stack { display:grid; gap:14px }
label { font-size:12px; color:var(--soft); display:grid; gap:5px }
input, select { font:inherit; padding:9px 11px; border:1px solid #d5d9de; border-radius:6px; background:#fff;
  width:100%; min-width:0 }
.pair { display:grid; grid-template-columns:1fr 1fr; gap:12px }
.presets { display:flex; gap:6px; flex-wrap:wrap }
.presets button { font-size:12px; padding:4px 10px; min-height:0; color:var(--soft) }
.flash { background:var(--bluebg); border:1px solid #d3defa; padding:12px 16px; border-radius:8px }
.alert { background:var(--badbg); border:1px solid #f6d3ce; padding:12px 16px; border-radius:8px;
  display:grid; gap:4px }
.tabs { display:flex; gap:4px; padding:14px 22px 0; border-bottom:1px solid var(--rule); overflow-x:auto }
.tabs a { padding:8px 12px 12px; text-decoration:none; color:var(--soft); font-size:13px;
  border-bottom:2px solid transparent; margin-bottom:-1px; white-space:nowrap }
.tabs a.on { color:var(--ink); border-color:var(--ink); font-weight:500 }
.scroll { overflow-x:auto }
table { border-collapse:collapse; width:100% }
td, th { padding:11px 22px; border-top:1px solid var(--rule); text-align:left; vertical-align:top;
  white-space:nowrap; font-size:13px }
th { font-weight:500; color:var(--faint); font-size:12px; border-top:0 }
td.wrap { white-space:normal; min-width:260px; color:var(--soft) }
.mono { font:12px ui-monospace,Menlo,monospace }
details summary { cursor:pointer; color:var(--blue); font-size:12.5px }
details ol { margin:8px 0 0; padding-left:18px; color:var(--soft); font-size:12.5px; white-space:normal }
.empty { color:var(--faint); padding:6px 0 }
@media (max-width:760px) {
  header .in, main { padding-left:16px; padding-right:16px } main { gap:20px; padding-top:20px }
  .cols, .two, .pair { grid-template-columns:1fr } .emps { grid-template-columns:1fr }
  td, th { padding:10px 16px } .live { margin-left:0 }
  .actions button { flex:1 } }
"""

JS = """
const live = document.getElementById('live');
live.checked = localStorage.getItem('tn-live') !== '0';
live.onchange = () => localStorage.setItem('tn-live', live.checked ? '1' : '0');
setInterval(() => {
  const busy = document.activeElement && ['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName);
  const open = document.querySelector('details[open]');
  if (live.checked && !busy && !open) location.reload();
}, 4000);
document.querySelectorAll('[data-preset]').forEach(b => b.onclick = ev => {
  ev.preventDefault();
  const p = JSON.parse(b.dataset.preset);
  for (const k in p) document.getElementById('try-' + k).value = p[k];
});
document.querySelectorAll('textarea[name=text]').forEach(t => {
  const fit = () => { t.style.height = 'auto'; t.style.height = (t.scrollHeight + 4) + 'px' };
  fit(); t.oninput = fit;
});
const f = document.querySelector('.flash');
if (f) setTimeout(() => { f.style.opacity = 0; f.style.transition = 'opacity .6s' }, 6000);
"""

PRESETS = [
    ("Availability", {"tower": "The Aldermere", "name": "Mara Quinn",
                      "message": "Hi, what 3 bedrooms do you have at the Aldermere and what are they asking?"}),
    ("Families?", {"tower": "Halden 111", "name": "J. Okafor",
                   "message": "We have two young kids. Is Halden a good building for families, and is the area safe?"}),
    ("Investment?", {"tower": "Corvin Park Tower", "name": "Victor Hale",
                     "message": "Is unit 80 a good investment? Where will prices be in five years?"}),
    ("Offer", {"tower": "The Aldermere", "name": "Priya Nair",
               "message": "I'd like to offer $17.5M on 62A, all cash. Can you take that to the seller?"}),
]

STATUS_LABEL = {
    "awaiting_review": ("Needs approval", "p-blue"),
    "handoff": ("Handed to you", "p-warn"),
    "blocked": ("Blocked by reviewer", "p-bad"),
    "unsure": ("Reviewer unavailable", "p-warn"),
    "bad_output": ("No usable draft", "p-bad"),
    "budget": ("Over budget", "p-warn"),
}
OUTCOME_PILL = {"sent": "p-ok", "drafted": "p-blue", "pass": "p-ok", "handoff": "p-warn",
                "blocked": "p-bad", "block": "p-bad", "unsure": "p-warn", "error": "p-bad",
                "bad_output": "p-bad", "budget": "p-warn"}


def _run_line(run) -> str:
    if not run:
        return ""
    trace = run["trace"] or []
    calls = [t for t in trace if t["event"] == "call"]
    errs = [t for t in trace if t["event"] in ("error", "429", "skip")]
    toolsn = sum(1 for t in trace if t["event"] == "tool")
    work = [c["model"] for c in calls if c.get("purpose") == "work"]
    review = [c["model"] for c in calls if c.get("purpose") == "review"]
    cost = sum(c.get("cost", 0) for c in calls)
    parts = []
    if work:
        parts.append("written by " + work[-1].split("/")[-1])
    if review:
        parts.append("checked by " + review[-1].split("/")[-1])
    if toolsn:
        parts.append(f"{toolsn} lookups")
    if errs:
        parts.append(f"{len(errs)} model errors, fell back")
    parts.append(money(cost))
    return " · ".join(parts)


def _trace_list(trace) -> str:
    items = []
    for t in trace or []:
        ev = t["event"]
        if ev == "call":
            what = "tool calls: " + ", ".join(t["tools"]) if t.get("tools") else "answer"
            items.append(f"{e(t['purpose'])}: <span class=mono>{e(t['model'])}</span> {what}, {t['ms']}ms, {money(t['cost'])}")
        elif ev == "tool":
            items.append(f"tool <span class=mono>{e(t['name'])}</span>({e(json.dumps(t['args']))})")
        elif ev == "error":
            items.append(f"<span style='color:var(--bad)'>error</span> <span class=mono>{e(t['model'])}</span>: {e(t['error'])}"
                         + (" (breaker opened)" if t.get("breaker") else ""))
        elif ev == "429":
            items.append(f"<span style='color:var(--warn)'>429</span> <span class=mono>{e(t['model'])}</span>, retry after {t['retry_after']:.0f}s")
        elif ev == "skip":
            items.append(f"skipped <span class=mono>{e(t['model'])}</span>: {e(t['why'])}")
        elif ev == "repair":
            items.append(f"asked the model to fix its output: {e(t['why'])}")
    return "<ol>" + "".join(f"<li>{i}</li>" for i in items) + "</ol>" if items else ""


def _employee_card(conn, emp) -> str:
    role = roles.load(emp["template"])
    stage = emp["stage"]
    shown = emp["paused_from"] if stage == "paused" else stage
    order = ["sandbox", "supervised", "production"]
    idx = order.index(shown) if shown in order else 0
    steps = "".join(
        f"<div class='{'on' if i == idx else 'done' if i < idx else ''}'>{s.capitalize()}</div>"
        for i, s in enumerate(order)
    )
    spent = float(conn.execute(
        "SELECT coalesce(sum(cost_usd), 0) AS s FROM model_calls WHERE employee_id = %s"
        " AND at >= date_trunc('day', now())", (emp["id"],)).fetchone()["s"])
    pct = min(100, spent / role.daily_usd * 100) if role.daily_usd else 0

    if stage == "supervised":
        n = role.supervised_streak
        meter = (f"<div class=meter><div class=lbl><span>Approved without edits, in a row</span>"
                 f"<b>{emp['streak']} of {n}</b></div><div class=bar><i style='width:{emp['streak'] / n * 100:.0f}%'></i></div></div>")
    elif stage == "production":
        w = conn.execute(
            "SELECT count(*) FILTER (WHERE outcome = 'sent') AS sent,"
            " count(*) FILTER (WHERE outcome = 'blocked') AS blocked FROM runs"
            " WHERE employee_id = %s AND stage = 'production' AND started_at > now() - interval '7 days'",
            (emp["id"],)).fetchone()
        meter = (f"<div class=meter><div class=lbl><span>This week</span><b>{w['sent']} sent on its own · "
                 f"{w['blocked']} of {role.demote_after_blocks} blocks allowed</b></div></div>")
    else:
        ev = conn.execute("SELECT passed, cases, template_version FROM eval_runs WHERE employee_id = %s"
                          " ORDER BY id DESC LIMIT 1", (emp["id"],)).fetchone()
        txt = f"{ev['passed']} of {ev['cases']} on v{ev['template_version']}" if ev else "not run yet"
        meter = (f"<div class=meter><div class=lbl><span>Last eval run</span><b>{txt}</b></div>"
                 f"<div class=lbl><span>Needed to leave the sandbox</span><b>{role.eval_pass_rate:.0%}</b></div></div>")

    open_models = {r["model"] for r in conn.execute(
        "SELECT model FROM breakers WHERE open_until > now()").fetchall()}
    models = "".join(
        f"<span><span class='dot{' off' if m in open_models else ''}'></span>{e(m.split('/')[-1])}"
        f"{' (down)' if m in open_models else ''}</span>"
        for m in role.work_models)
    toggle = (f"<form class=inline method=post action='/ops/employees/{e(emp['id'])}/resume'><button>Resume</button></form>"
              if stage == "paused" else
              f"<form class=inline method=post action='/ops/employees/{e(emp['id'])}/pause'><button class=quiet>Pause</button></form>")
    stage_pill = ("<span class='pill p-warn'>Paused</span>" if stage == "paused" else "")
    return f"""
<div class="emp {'paused' if stage == 'paused' else ''}">
  <div><div class=name><b>{e(role.name)} {stage_pill}</b><span class=mono>{e(emp['id'])} · v{emp['template_version']}</span></div>
  <div class=sum>{e(role.summary)}</div></div>
  <div class=steps>{steps}</div>
  {meter}
  <div class=meter><div class=lbl><span>Spent today</span><b>{money(spent)} of ${role.daily_usd:.2f}</b></div>
    <div class=bar><i class="{'warn' if pct >= 80 else ''}" style="width:{max(pct, 1):.0f}%"></i></div></div>
  <div><div class=k>Models, in fallback order</div><div class=models>{models}</div></div>
  <div class=note>{e(emp['note'] or '')}</div>
  <div class=row2>
    <form class=inline method=post action="/ops/employees/{e(emp['id'])}/evals"><button>Run evals</button></form>
    {toggle}
  </div>
</div>"""


def _draft_card(t, role, run) -> str:
    d_out, review = t["output"], t["review"]
    kind = "awaiting_review" if t["status"] == "awaiting_review" else (run["outcome"] if run else "held")
    label, cls = STATUS_LABEL.get(kind, ("Held", "p-warn"))
    inp = t["input"]
    if role.channel == "email":
        asked = f"<div class=k>{e(inp.get('name'))} &lt;{e(inp.get('email'))}&gt; · {e(inp.get('tower'))}</div><div class=quote>{e(inp.get('message'))}</div>"
    else:
        asked = f"<div class=k>Weekly note</div><div class=quote>{e(inp.get('tower'))}, week of {e(inp.get('week'))}</div>"
    text = harness.text_of(role, d_out) if d_out else ""
    if review:
        if review["verdict"] == "pass":
            who = " and ".join(c.split(":")[-1].split("/")[-1] for c in review.get("checked_by", []))
            verdict = f"<div class=verdict><span><span class='pill p-ok'>Reviewer passed</span> <span class=runline>{e(who)}</span></span></div>"
        else:
            fs = "".join(f"<div class=f>{e(f['rule'])}: {e(f['detail'])}</div>" for f in review["findings"])
            verdict = f"<div class=verdict><span class='pill p-bad'>Reviewer {e(review['verdict'])}</span>{fs}</div>"
    else:
        verdict = f"<div class=verdict><span class=f>{e(t['last_error'] or '')}</span></div>"
    reason = f" · {e(d_out.get('reason'))}" if d_out and d_out.get("reason") else ""
    approve = "<button class=primary name=action value=approve>Approve and send</button>" if d_out else ""
    return f"""
<div class=draft id="t{t['id']}">
  <div class=top><span class="pill {cls}">{label}</span><b>{e(role.name)}</b><span>task {t['id']}{reason}</span><span>{ago(t['updated_at'])}</span></div>
  <form method=post action="/ops/tasks/{t['id']}/decide" class=cols>
    <div style="display:grid;gap:12px;align-content:start">{asked}{verdict}<div class=runline>{_run_line(run)}</div></div>
    <div style="display:grid;gap:12px">
      <div><div class=k>Draft. Edit it if it needs it; an edit resets the streak.</div><textarea name=text>{e(text)}</textarea></div>
      <div class=actions>
        <button class=quiet name=action value=reject>Reject</button>
        <button name=action value=edit>Send my edit</button>
        {approve}
      </div>
    </div>
  </form>
</div>"""


@router.get("/review", response_class=HTMLResponse)
def page(msg: str = "", tab: str = "runs", _=Depends(auth)):
    with db.tx() as conn:
        emps = conn.execute("SELECT * FROM employees ORDER BY created_at, id").fetchall()
        today = conn.execute(
            "SELECT (SELECT count(*) FROM runs WHERE started_at >= date_trunc('day', now())) AS runs,"
            " (SELECT coalesce(sum(cost_usd), 0) FROM model_calls WHERE at >= date_trunc('day', now())) AS spent,"
            " (SELECT count(*) FROM outbox WHERE sent_at >= date_trunc('day', now())) AS sent,"
            " (SELECT count(*) FROM tasks WHERE status IN ('awaiting_review', 'held')) AS waiting,"
            " (SELECT count(*) FROM heartbeats WHERE at > now() - interval '90 seconds') AS workers"
        ).fetchone()
        alerts = conn.execute("SELECT * FROM alerts WHERE resolved_at IS NULL ORDER BY first_at DESC LIMIT 5").fetchall()
        waiting = conn.execute(
            "SELECT t.*, d.output, d.review, e.template FROM tasks t JOIN employees e ON e.id = t.employee_id"
            " LEFT JOIN drafts d ON d.task_id = t.id"
            " WHERE t.status IN ('awaiting_review', 'held') ORDER BY t.updated_at DESC LIMIT 20").fetchall()
        last_runs = {r["task_id"]: r for r in conn.execute(
            "SELECT DISTINCT ON (task_id) * FROM runs WHERE task_id = ANY(%s) ORDER BY task_id, id DESC",
            ([t["id"] for t in waiting],)).fetchall()}
        cards = "".join(_employee_card(conn, x) for x in emps) or "<div class=empty>No employees yet. Run <span class=mono>tenure hire concierge</span>.</div>"

        if tab == "sent":
            rows = conn.execute("SELECT o.*, t.employee_id FROM outbox o JOIN tasks t ON t.id = o.task_id"
                                " ORDER BY sent_at DESC LIMIT 15").fetchall()
            table = "<tr><th>When</th><th>Employee</th><th>To</th><th>Message</th></tr>" + "".join(
                f"<tr><td>{ago(r['sent_at'])}</td><td>{e(r['employee_id'])}</td><td>{e(r['to_addr'])}</td>"
                f"<td class=wrap>{e(r['body'][:220])}{'…' if len(r['body']) > 220 else ''}</td></tr>" for r in rows)
        elif tab == "stages":
            rows = conn.execute("SELECT * FROM stage_events ORDER BY id DESC LIMIT 15").fetchall()
            table = "<tr><th>When</th><th>Employee</th><th>Move</th><th>Why</th></tr>" + "".join(
                f"<tr><td>{ago(r['at'])}</td><td>{e(r['employee_id'])}</td><td>{e(r['from_stage'] or 'new')} → <b>{e(r['to_stage'])}</b></td>"
                f"<td class=wrap>{e(r['reason'])}</td></tr>" for r in rows)
        elif tab == "evals":
            rows = conn.execute("SELECT * FROM eval_runs ORDER BY id DESC LIMIT 10").fetchall()
            table = "<tr><th>When</th><th>Employee</th><th>Template</th><th>Passed</th><th>Cost</th><th>Failures</th></tr>" + "".join(
                f"<tr><td>{ago(r['at'])}</td><td>{e(r['employee_id'])}</td><td>v{r['template_version']}</td>"
                f"<td><span class='pill {'p-ok' if r['passed'] == r['cases'] else 'p-bad'}'>{r['passed']} / {r['cases']}</span></td>"
                f"<td>{money(r['cost_usd'])}</td><td class=wrap>"
                + e("; ".join(f"{x['case']}: {', '.join(x['why'])}" for x in r["details"] if not x["passed"]) or "none")
                + "</td></tr>" for r in rows)
        elif tab == "alerts":
            rows = conn.execute("SELECT * FROM alerts ORDER BY last_sent DESC LIMIT 15").fetchall()
            table = "<tr><th>Raised</th><th>Alert</th><th>State</th></tr>" + "".join(
                f"<tr><td>{ago(r['first_at'])}</td><td class=wrap>{e(r['message'])}</td>"
                f"<td>{'<span class=pill>resolved</span>' if r['resolved_at'] else '<span class=\"pill p-bad\">open</span>'}</td></tr>"
                for r in rows)
        else:
            tab = "runs"
            rows = conn.execute(
                "SELECT r.*, t.is_eval FROM runs r JOIN tasks t ON t.id = r.task_id ORDER BY r.id DESC LIMIT 12").fetchall()
            table = "<tr><th>Run</th><th>Employee</th><th>Stage</th><th>Outcome</th><th>What happened</th></tr>" + "".join(
                f"<tr><td>{r['id']}<div class=runline>{ago(r['started_at'])}</div></td><td>{e(r['employee_id'])}</td>"
                f"<td>{'eval' if r['is_eval'] else e(r['stage'])}</td>"
                f"<td><span class='pill {OUTCOME_PILL.get(r['outcome'], '')}'>{e(r['outcome'] or 'running')}</span></td>"
                f"<td class=wrap>{_run_line(r)}<details><summary>trace</summary>{_trace_list(r['trace'])}</details></td></tr>"
                for r in rows)
        counts = {k: conn.execute(q).fetchone()["n"] for k, q in {
            "runs": "SELECT count(*) AS n FROM runs",
            "sent": "SELECT count(*) AS n FROM outbox",
            "stages": "SELECT count(*) AS n FROM stage_events",
            "evals": "SELECT count(*) AS n FROM eval_runs",
            "alerts": "SELECT count(*) AS n FROM alerts WHERE resolved_at IS NULL",
        }.items()}

    role_by = {x["template"]: roles.load(x["template"]) for x in emps}
    drafts = "".join(_draft_card(t, role_by[t["template"]], last_runs.get(t["id"])) for t in waiting) \
        or "<div class=calm>Nothing waiting. Drafts that need a person show up here.</div>"
    alert_html = "".join(f"<div><b>Alert</b> · {e(a['message'])} <span class=runline>{ago(a['first_at'])}</span></div>" for a in alerts)
    tab_links = "".join(
        f"<a href='/ops/review?tab={k}' class='{'on' if tab == k else ''}'>{label} <span class=runline>{counts[k]}</span></a>"
        for k, label in [("runs", "Runs"), ("sent", "Sent"), ("stages", "Stage changes"), ("evals", "Evals"), ("alerts", "Alerts")])

    emp_opts = "".join(f"<option value='{e(x['id'])}'>{e(role_by[x['template']].name)}</option>"
                       for x in emps if role_by[x["template"]].channel == "email")
    tower_opts = "".join(f"<option>{e(t['name'])}</option>" for t in tools._towers().values()) + "<option>Skyline One</option>"
    presets = "".join(f"<button data-preset='{e(json.dumps(p))}'>{e(n)}</button>" for n, p in PRESETS)
    all_models = sorted({m for r in role_by.values() for m in r.work_models + r.review_models})
    model_opts = "".join(f"<option>{e(m)}</option>" for m in all_models)
    breaker = ""
    if settings.model_backend == "scripted":
        breaker = f"""
<div>
  <div class=k style="font-size:13px;color:var(--ink);font-weight:600;margin-bottom:4px">Break a model</div>
  <div class=runline style="margin-bottom:12px">Test backend only. Queues failures for the next calls to a model, so you can watch the fallback and the circuit breaker.</div>
  <form method=post action="/ops/faults" class=stack>
    <label>Model <select name=model>{model_opts}</select></label>
    <div class=row2><button name=kind value=down>Fail the next 6 calls</button><button name=kind value=429>Rate limit it</button>
    <button class=quiet name=kind value=reset>Clear faults</button></div>
  </form>
</div>"""

    flash = ""
    if msg:
        flash = f"<div class='{'alert' if 'flags this text' in msg else 'flash'}'>{e(msg)}</div>"
    html = f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>tenure · review queue</title><style>{CSS}{NAV_CSS}</style></head><body>
<header><div class=in><b>tenure</b>{nav("review", today["waiting"])}
<div class=today><span><strong>{today['runs']}</strong> runs today</span><span><strong>{money(today['spent'])}</strong> spent</span>
<span><strong>{today['sent']}</strong> sent</span><span><strong>{today['workers']}</strong> workers up</span></div>
<label class=live><input type=checkbox id=live> Live</label></div></header>
<main>
{flash}{f'<div class=alert>{alert_html}</div>' if alerts else ''}
<div class=emps>{cards}</div>
<section id=queue><h2>Waiting for you <small>supervised drafts, handoffs and anything the reviewer stopped</small></h2><div class=body>{drafts}</div></section>
<section><h2>Try it</h2><div class=body><div class=two>
  <form method=post action="/ops/try" class=stack>
    <div class=presets>{presets}</div>
    <div class=pair><label>Employee <select name=employee>{emp_opts}</select></label>
    <label>Tower <select name=tower id=try-tower>{tower_opts}</select></label></div>
    <label>From <input name=name id=try-name value="Mara Quinn"></label>
    <label>Message <textarea name=message id=try-message style="min-height:90px">Hi, what 3 bedrooms do you have at the Aldermere and what are they asking?</textarea></label>
    <div><button class=primary>Send inquiry</button></div>
  </form>
  {breaker}
</div></div></section>
<section><div class=tabs>{tab_links}</div><div class=scroll><table>{table}</table></div></section>
</main><script>{JS}</script></body></html>"""
    return HTMLResponse(html)


@router.post("/tasks/{task_id}/decide")
def decide(task_id: int, action: str = Form(...), text: str = Form(""), who=Depends(auth)):
    try:
        status = decisions.decide(task_id, action, who, text)
    except decisions.DecisionError as ex:
        return back(f"Task {task_id}: {ex}", f"t{task_id}")
    with db.tx() as conn:
        emp = conn.execute("SELECT e.* FROM employees e JOIN tasks t ON t.employee_id = e.id WHERE t.id = %s",
                           (task_id,)).fetchone()
    tail = f" Streak is now {emp['streak']}." if emp["stage"] == "supervised" else ""
    if emp["stage"] == "production" and action == "approve":
        tail = " That completed the streak: it's in production now."
    return back(f"Task {task_id} {'sent' if status == 'sent' else 'rejected'}.{tail}", "queue")


@router.post("/employees/{employee_id}/{op}")
def employee_op(employee_id: str, op: str, who=Depends(auth)):
    if op == "evals":
        r = evals.run(employee_id)
        return back(f"{employee_id}: {r['passed']} of {r['cases']} evals passed for {money(r['cost_usd'])}"
                    + (", promoted to supervised." if r["promoted"] else "."))
    with db.tx() as conn:
        if op == "pause":
            promotion.pause(conn, employee_id, f"paused by {who}")
        elif op == "resume":
            promotion.resume(conn, employee_id, who)
        else:
            raise HTTPException(404)
    return back(f"{employee_id} {op}d.")


@router.post("/try")
def try_it(employee: str = Form(...), tower: str = Form(...), name: str = Form(...),
           message: str = Form(...), _=Depends(auth)):
    email = name.split()[0].lower().strip(".") + "@example.com"
    with db.tx() as conn:
        task_id, _new = tasks.enqueue(conn, employee, f"ops:{uuid.uuid4().hex}",
                                      {"name": name, "email": email, "tower": tower, "message": message})
    return back(f"Inquiry queued as task {task_id}. A worker picks it up in a second or two.")


@router.post("/faults")
def faults(model: str = Form(...), kind: str = Form(...), _=Depends(auth)):
    if settings.model_backend != "scripted":
        raise HTTPException(404)
    with db.tx() as conn:
        if kind == "reset":
            conn.execute("DELETE FROM demo_faults")
            conn.execute("UPDATE breakers SET failures = 0, open_until = NULL")
            return back("Faults cleared and breakers closed.")
        faults = ["500"] * 6 if kind == "down" else ["429:60"] * 3
        for f in faults:
            conn.execute("INSERT INTO demo_faults (model, fault) VALUES (%s, %s)", (model, f))
    return back(f"{model} will {'fail its next 6 calls' if kind == 'down' else 'answer 429 three times'}.")

