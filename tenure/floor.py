"""The floor: /ops

A live view of the employees at work. The page polls /ops/feed and draws each
employee's desk: what it's doing this second, where the current task is in
read -> look up -> draft -> review -> out, and how close it is to its next stage.
The Quality Reviewer gets a desk of its own.
"""

import random
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, RedirectResponse

from . import db, roles, tasks
from .config import settings
from .ops import NAV_CSS, PRESETS, auth, nav

router = APIRouter(prefix="/ops")

COLORS = ["#4f5bd5", "#0f8a7e", "#c2410c", "#7c3aed", "#be185d"]
REVIEWER_COLOR = "#b7791f"
ACTIVE_FOR_S = 5  # keep showing a finished task this long so you can see how it ended


@router.get("/feed")
def feed(_=Depends(auth)):
    with db.tx() as conn:
        emps = conn.execute("SELECT * FROM employees ORDER BY created_at, id").fetchall()
        open_models = {r["model"] for r in conn.execute(
            "SELECT model FROM breakers WHERE open_until > now()").fetchall()}
        agents = []
        for i, emp in enumerate(emps):
            role = roles.load(emp["template"])
            day = conn.execute(
                """
                SELECT
                  (SELECT coalesce(sum(cost_usd), 0) FROM model_calls
                    WHERE employee_id = %(e)s AND at >= date_trunc('day', now())) AS spent,
                  (SELECT count(*) FROM runs r JOIN tasks t ON t.id = r.task_id
                    WHERE r.employee_id = %(e)s AND r.finished_at IS NOT NULL AND NOT t.is_eval
                    AND r.started_at >= date_trunc('day', now())) AS handled,
                  (SELECT count(*) FROM tasks WHERE employee_id = %(e)s
                    AND status IN ('awaiting_review', 'held')) AS waiting,
                  (SELECT count(*) FROM tasks WHERE employee_id = %(e)s AND status = 'queued') AS queued
                """, {"e": emp["id"]}).fetchone()
            current = []
            for t in conn.execute(
                """
                SELECT DISTINCT ON (task_id) task_id FROM events
                WHERE employee_id = %s AND actor <> 'reviewer'
                  AND (task_id IN (SELECT id FROM tasks WHERE status = 'running')
                       OR at > now() - make_interval(secs => %s))
                ORDER BY task_id DESC LIMIT 2
                """, (emp["id"], ACTIVE_FOR_S)).fetchall():
                evs = conn.execute(
                    "SELECT kind, text, actor, extract(epoch FROM now() - at) AS age FROM events"
                    " WHERE task_id = %s ORDER BY id", (t["task_id"],)).fetchall()
                status = conn.execute("SELECT status FROM tasks WHERE id = %s",
                                      (t["task_id"],)).fetchone()["status"]
                current.append({"task_id": t["task_id"], "status": status,
                                "events": [{**ev, "age": float(ev["age"])} for ev in evs]})
            agents.append({
                "id": emp["id"], "persona": role.persona, "role": role.name, "summary": role.summary,
                "color": COLORS[i % len(COLORS)], "stage": emp["stage"],
                "paused_from": emp["paused_from"], "note": emp["note"],
                "streak": emp["streak"], "streak_needed": role.supervised_streak,
                "spent": float(day["spent"]), "budget": role.daily_usd,
                "handled": day["handled"], "waiting": day["waiting"], "queued": day["queued"],
                "models": [{"name": m.split("/")[-1], "down": m in open_models} for m in role.work_models],
                "current": current,
            })

        rv = conn.execute(
            """
            SELECT count(*) FILTER (WHERE kind IN ('passed', 'blocked')) AS checked,
                   count(*) FILTER (WHERE kind = 'blocked') AS blocked
            FROM events WHERE actor = 'reviewer' AND at >= date_trunc('day', now())
            """).fetchone()
        rv_now = conn.execute(
            "SELECT kind, text, extract(epoch FROM now() - at) AS age FROM events"
            " WHERE actor = 'reviewer' ORDER BY id DESC LIMIT 1").fetchone()
        recent = conn.execute(
            "SELECT id, actor, employee_id, task_id, kind, text, extract(epoch FROM now() - at) AS age"
            " FROM events ORDER BY id DESC LIMIT 40").fetchall()
        workers = conn.execute(
            "SELECT count(*) AS n FROM heartbeats WHERE at > now() - interval '90 seconds'").fetchone()["n"]
        sent = conn.execute(
            "SELECT count(*) AS n FROM outbox WHERE sent_at >= date_trunc('day', now())").fetchone()["n"]
        waiting = conn.execute(
            "SELECT count(*) AS n FROM tasks WHERE status IN ('awaiting_review', 'held')").fetchone()["n"]

    persona = {a["id"]: (a["persona"], a["color"]) for a in agents}
    return {
        "agents": agents,
        "reviewer": {
            "persona": "Quinn", "role": "Quality Reviewer", "color": REVIEWER_COLOR,
            "checked": rv["checked"], "blocked": rv["blocked"],
            "now": ({**rv_now, "age": float(rv_now["age"])} if rv_now else None),
        },
        "events": [{
            **ev, "age": float(ev["age"]),
            "persona": "Quinn" if ev["actor"] == "reviewer" else persona.get(ev["employee_id"], ("?",))[0],
            "color": REVIEWER_COLOR if ev["actor"] == "reviewer" else persona.get(ev["employee_id"], ("", "#888"))[1],
        } for ev in recent],
        "stats": {"workers": workers, "sent": sent, "waiting": waiting},
        "can_break": settings.model_backend == "scripted",
    }


@router.post("/burst")
def burst(_=Depends(auth)):
    """Give the floor some work: a handful of inquiries and a market note."""
    with db.tx() as conn:
        ids = {r["id"]: r["template"] for r in conn.execute("SELECT id, template FROM employees").fetchall()}
        n = 0
        for emp, template in ids.items():
            role = roles.load(template)
            if role.channel == "email":
                for _label, p in random.sample(PRESETS, k=min(4, len(PRESETS))):
                    email = p["name"].split()[0].lower().strip(".") + "@example.com"
                    tasks.enqueue(conn, emp, f"burst:{uuid.uuid4().hex}", {**p, "email": email})
                    n += 1
            else:
                tower = random.choice(["The Aldermere", "Corvin Park Tower", "Halden 111"])
                tasks.enqueue(conn, emp, f"burst:{uuid.uuid4().hex}", {"tower": tower, "week": "this week"})
                n += 1
    return RedirectResponse("/ops", status_code=303)


@router.post("/break")
def break_primary(_=Depends(auth)):
    if settings.model_backend != "scripted":
        return RedirectResponse("/ops", status_code=303)
    # the first employee's main model; the others keep working as they were
    with db.tx() as conn:
        emp = conn.execute("SELECT template FROM employees ORDER BY created_at, id LIMIT 1").fetchone()
        if emp:
            model = roles.load(emp["template"]).work_models[0]
            for _i in range(6):
                conn.execute("INSERT INTO demo_faults (model, fault) VALUES (%s, '500')", (model,))
    return RedirectResponse("/ops", status_code=303)


CSS = """
:root { --ink:#16181c; --soft:#5d636d; --faint:#989ea8; --rule:#e9e6df; --bg:#f4f2ee; --card:#fffdfa;
  --ok:#17784a; --okbg:#e3f2e9; --warn:#a35a00; --warnbg:#fdf0da; --bad:#b42318; --badbg:#fce8e6; }
* { box-sizing:border-box }
body { margin:0; font:14px/1.5 ui-sans-serif,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:var(--bg) }
header { background:var(--card); border-bottom:1px solid var(--rule); position:sticky; top:0; z-index:3 }
header .in { max-width:1240px; margin:0 auto; padding:14px 32px; display:flex; gap:22px; align-items:center; flex-wrap:wrap }
header b { font-size:16px; letter-spacing:-.01em }
.today { display:flex; gap:20px; color:var(--soft); font-size:13px; margin-left:auto; flex-wrap:wrap }
.today strong { color:var(--ink); font-weight:600 }
main { max-width:1240px; margin:0 auto; padding:28px 32px 80px; display:grid; grid-template-columns:minmax(0,1fr) 360px;
  gap:28px; align-items:start }
.intro { grid-column:1 / -1; display:flex; justify-content:space-between; align-items:end; gap:20px; flex-wrap:wrap }
.intro h1 { font-size:22px; margin:0; letter-spacing:-.02em } .intro p { margin:4px 0 0; color:var(--soft) }
.intro .btns { display:flex; gap:10px; flex-wrap:wrap }
button { font:inherit; font-size:13px; font-weight:500; padding:8px 14px; border-radius:8px; cursor:pointer;
  border:1px solid #d9d5cc; background:var(--card); color:var(--ink); min-height:36px }
button.primary { background:var(--ink); color:#fff; border-color:var(--ink) }
button:hover { border-color:var(--ink) }
.desks { display:grid; gap:20px; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); align-items:start }
.desk { background:var(--card); border:1px solid var(--rule); border-radius:14px; padding:22px 24px; display:grid; gap:18px;
  transition:box-shadow .3s, border-color .3s }
.desk.busy { border-color:color-mix(in srgb, var(--c) 45%, white); box-shadow:0 6px 24px -12px color-mix(in srgb, var(--c) 60%, transparent) }
.who { display:flex; gap:14px; align-items:center }
.av { width:46px; height:46px; border-radius:50%; background:var(--c); color:#fff; display:grid; place-items:center;
  font-weight:600; font-size:18px; position:relative; flex:0 0 46px }
.busy .av::after { content:""; position:absolute; inset:-5px; border-radius:50%; border:2px solid var(--c); opacity:.5;
  animation:pulse 1.6s ease-out infinite }
@keyframes pulse { from { transform:scale(.92); opacity:.6 } to { transform:scale(1.18); opacity:0 } }
.who .n { font-size:16px; font-weight:600 } .who .r { color:var(--soft); font-size:13px }
.stage { margin-left:auto; font-size:12px; padding:3px 10px; border-radius:10px; background:#efece6; color:var(--soft); white-space:nowrap }
.stage.supervised { background:#eaeefb; color:#3346a8 } .stage.production { background:var(--okbg); color:var(--ok) }
.stage.paused { background:var(--warnbg); color:var(--warn) }
.doing { display:flex; gap:10px; align-items:center; min-height:24px; font-size:14.5px }
.doing .txt { overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.idle { color:var(--faint) }
.dots { display:inline-flex; gap:3px } .dots i { width:5px; height:5px; border-radius:50%; background:var(--c);
  animation:blink 1.2s infinite } .dots i:nth-child(2) { animation-delay:.2s } .dots i:nth-child(3) { animation-delay:.4s }
@keyframes blink { 0%, 80%, 100% { opacity:.2 } 40% { opacity:1 } }
.task { background:#f7f5f0; border-radius:10px; padding:14px 16px; display:grid; gap:12px }
.task .q { font-size:13px; color:var(--soft); overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.track { display:grid; grid-template-columns:repeat(5,1fr); gap:6px }
.track div { font-size:11.5px; color:var(--faint); padding-top:7px; border-top:3px solid #e4e0d8; transition:all .3s }
.track div.done { border-color:color-mix(in srgb, var(--c) 45%, white); color:var(--soft) }
.track div.on { border-color:var(--c); color:var(--ink); font-weight:600 }
.track div.bad { border-color:var(--bad); color:var(--bad); font-weight:600 }
.track div.ok { border-color:var(--ok); color:var(--ok); font-weight:600 }
.track div.warn { border-color:var(--warn); color:var(--warn); font-weight:600 }
.foot { display:flex; flex-wrap:wrap; gap:10px 26px; font-size:12.5px; color:var(--soft) }
.foot b { display:block; font-size:17px; color:var(--ink); font-weight:600 }
.meter { display:grid; gap:5px; font-size:12.5px; color:var(--soft) }
.meter .l { display:flex; justify-content:space-between } .meter .l b { color:var(--ink); font-weight:500 }
.bar { height:5px; border-radius:3px; background:#ebe7df; overflow:hidden } .bar i { display:block; height:100%; background:var(--c); transition:width .4s }
.models { display:flex; gap:12px; flex-wrap:wrap; font-size:12px; color:var(--faint) }
.models .d { width:6px; height:6px; border-radius:50%; background:var(--ok); display:inline-block; margin-right:5px; vertical-align:1px }
.models .down { color:var(--bad) } .models .down .d { background:var(--bad) }
aside { position:sticky; top:84px; background:var(--card); border:1px solid var(--rule); border-radius:14px; overflow:hidden }
aside h2 { font-size:13px; margin:0; padding:16px 18px; border-bottom:1px solid var(--rule); display:flex; justify-content:space-between }
aside h2 span { color:var(--faint); font-weight:normal }
#log { max-height:calc(100vh - 170px); overflow-y:auto }
.ev { display:grid; grid-template-columns:24px 1fr; gap:10px; padding:10px 18px; border-bottom:1px solid #f1eee8; font-size:13px;
  animation:in .4s ease-out }
@keyframes in { from { background:#fff7e0 } to { background:transparent } }
.ev .mini { width:24px; height:24px; border-radius:50%; color:#fff; font-size:11px; font-weight:600; display:grid; place-items:center; background:var(--c) }
.ev .t { color:#3a3f47 } .ev .m { color:var(--faint); font-size:11.5px }
.ev.bad .t { color:var(--bad) } .ev.warn .t { color:var(--warn) } .ev.ok .t { color:var(--ok) }
.empty { color:var(--faint); padding:18px }
@media (max-width:980px) { main { grid-template-columns:1fr } aside { position:static } #log { max-height:420px } }
@media (max-width:1100px) { .desks { grid-template-columns:1fr } }
@media (max-width:640px) { header .in, main { padding-left:16px; padding-right:16px }
  .foot { grid-template-columns:repeat(2,auto) } .track div { font-size:10.5px } }
"""

JS = r"""
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const STEPS = ['Read', 'Look up', 'Draft', 'Review', 'Out'];
const OUTCOME = { sent:'ok', drafted:'on', handoff:'warn', blocked:'bad', unsure:'warn', sandboxed:'ok' };
const OUT_LABEL = { sent:'Sent', drafted:'Your turn', handoff:'To a person', blocked:'Held', unsure:'Held', sandboxed:'Eval done' };
const TONE = { blocked:'bad', fallback:'warn', handoff:'warn', unsure:'warn', sent:'ok', passed:'ok' };
const seen = new Set();

function progress(events) {
  let step = 0, end = null, last = events[events.length - 1];
  const looked = events.some(e => e.kind === 'tool');
  for (const e of events) {
    if (e.kind === 'tool') step = Math.max(step, 1);
    if (e.kind === 'thinking') step = Math.max(step, looked ? 2 : 1);
    if (['handover', 'reviewing', 'passed', 'blocked'].includes(e.kind)) step = 3;
    if (e.kind in OUTCOME) { step = 4; end = e.kind; }
  }
  return { step, end, last };
}

function track(p) {
  return STEPS.map((s, i) => {
    let cls = i < p.step ? 'done' : i === p.step ? 'on' : '';
    let label = s;
    if (i === 3 && p.step >= 3 && p.events.some(e => e.kind === 'blocked')) cls = 'bad';
    if (i === 4 && p.end) { cls = OUTCOME[p.end]; label = OUT_LABEL[p.end]; }
    return `<div class="${cls}">${esc(label)}</div>`;
  }).join('');
}

function money(v) { return v < 0.1 ? '$' + v.toFixed(4) : '$' + v.toFixed(2) }

function desk(a) {
  const cur = a.current[0];
  const busy = a.current.some(c => c.status === 'running');
  let doing = `<span class="idle">${a.stage === 'paused' ? 'Paused: ' + esc(a.note || '') : a.queued ? a.queued + ' waiting in the queue' : 'Idle, waiting for work'}</span>`;
  let taskHtml = '';
  if (cur) {
    const p = progress(cur.events); p.events = cur.events;
    const first = cur.events[0];
    const now = p.last.actor === 'reviewer' ? (p.last.kind === 'reviewing' ? 'With Quinn for review' : 'Quinn: ' + p.last.text) : p.last.text;
    doing = `${busy ? '<span class="dots"><i></i><i></i><i></i></span>' : ''}<span class="txt">${esc(now)}</span>`;
    taskHtml = `<div class="task"><div class="q">${esc(first ? first.text : '')}</div><div class="track">${track(p)}</div></div>`;
    if (a.current.length > 1) taskHtml += `<div class="m" style="font-size:12px;color:var(--faint)">+ ${a.current.length - 1} more task in progress</div>`;
  }
  const st = a.stage === 'paused' ? a.paused_from : a.stage;
  let meter = '';
  if (st === 'supervised') meter = `<div class="meter"><div class="l"><span>Approved without edits, in a row</span><b>${a.streak} of ${a.streak_needed}</b></div><div class="bar"><i style="width:${a.streak / a.streak_needed * 100}%"></i></div></div>`;
  else if (st === 'production') meter = `<div class="meter"><div class="l"><span>Sending on its own</span><b>reviewer checks every message</b></div></div>`;
  else meter = `<div class="meter"><div class="l"><span>In the sandbox</span><b>evals must pass first</b></div></div>`;
  const models = a.models.map(m => `<span class="${m.down ? 'down' : ''}"><span class="d"></span>${esc(m.name)}${m.down ? ' (down)' : ''}</span>`).join('');
  return `<div class="desk ${busy ? 'busy' : ''}" style="--c:${a.color}">
    <div class="who"><div class="av">${esc(a.persona[0])}</div><div><div class="n">${esc(a.persona)}</div><div class="r">${esc(a.role)}</div></div>
      <span class="stage ${esc(a.stage)}">${esc(a.stage[0].toUpperCase() + a.stage.slice(1))}</span></div>
    <div class="doing">${doing}</div>
    ${taskHtml}
    <div class="foot"><div><b>${a.handled}</b>handled today</div><div><b>${a.waiting}</b>waiting for you</div><div><b>${a.queued}</b>in queue</div><div><b>${money(a.spent)}</b>of $${a.budget.toFixed(2)} today</div></div>
    ${meter}
    <div class="models">${models}</div>
  </div>`;
}

function reviewerDesk(r) {
  const busy = r.now && r.now.kind === 'reviewing' && r.now.age < 6;
  const recent = r.now && r.now.age < 6;
  const doing = recent ? `${busy ? '<span class="dots"><i></i><i></i><i></i></span>' : ''}<span class="txt">${esc(r.now.text)}</span>`
                       : '<span class="idle">Nothing to check right now</span>';
  return `<div class="desk ${busy ? 'busy' : ''}" style="--c:${r.color}">
    <div class="who"><div class="av">Q</div><div><div class="n">${r.persona}</div><div class="r">${r.role} · checks every draft before it leaves</div></div>
      <span class="stage production">Always on</span></div>
    <div class="doing">${doing}</div>
    <div class="foot"><div><b>${r.checked}</b>checked today</div><div><b>${r.blocked}</b>blocked</div></div>
  </div>`;
}

function ago(s) { s = Math.round(s); return s < 60 ? s + 's ago' : Math.round(s / 60) + 'm ago' }

async function tick() {
  let d;
  try { d = await (await fetch('/ops/feed', { cache: 'no-store' })).json(); } catch { return; }
  document.getElementById('desks').innerHTML = d.agents.map(desk).join('') + reviewerDesk(d.reviewer);
  document.getElementById('s-workers').textContent = d.stats.workers;
  document.getElementById('s-sent').textContent = d.stats.sent;
  document.getElementById('s-waiting').textContent = d.stats.waiting;
  const log = document.getElementById('log');
  log.innerHTML = d.events.length ? d.events.map(e => {
    const fresh = !seen.has(e.id); seen.add(e.id);
    return `<div class="ev ${TONE[e.kind] || ''}" style="--c:${e.color};${fresh ? '' : 'animation:none'}">
      <div class="mini">${esc(e.persona[0])}</div>
      <div><div class="t"><b>${esc(e.persona)}</b> ${esc(e.text)}</div><div class="m">task ${e.task_id ?? ''} · ${ago(e.age)}</div></div></div>`;
  }).join('') : '<div class="empty">Nothing yet. Give them some work.</div>';
}
tick(); setInterval(tick, 800);
"""


@router.get("", response_class=HTMLResponse)
def floor(_=Depends(auth)):
    with db.tx() as conn:
        waiting = conn.execute(
            "SELECT count(*) AS n FROM tasks WHERE status IN ('awaiting_review', 'held')").fetchone()["n"]
    breaker = ("<form method=post action='/ops/break'><button>Break the main model</button></form>"
               if settings.model_backend == "scripted" else "")
    return HTMLResponse(f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>tenure · floor</title>
<style>{CSS}{NAV_CSS}</style></head><body>
<header><div class=in><b>tenure</b>{nav("floor", waiting)}
<div class=today><span><strong id=s-workers>0</strong> workers up</span><span><strong id=s-sent>0</strong> sent today</span>
<span><strong id=s-waiting>0</strong> waiting for you</span></div></div></header>
<main>
<div class=intro><div><h1>The floor</h1><p>Your AI employees, live. Every draft goes past Quinn before anyone sees it.</p></div>
<div class=btns><form method=post action="/ops/burst"><button class=primary>Give them work</button></form>{breaker}</div></div>
<div class=desks id=desks></div>
<aside><h2>Activity <span>live</span></h2><div id=log></div></aside>
</main><script>{JS}</script></body></html>""")

