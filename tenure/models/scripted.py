"""A stand-in model for tests, CI and the demo, so none of them need an API key.

It behaves like a decent but imperfect LLM: it calls the tools, writes JSON, and makes
the mistakes real models make in this job (promising appreciation, describing who a
building suits, inventing a figure) unless the system prompt tells it not to. That's
what lets the evals and the reviewer be tested end to end.

Faults can be injected per model through `FAULTS` (or POST /_faults on the API in
demo mode): errors, 429s, garbage output.
"""

import json
import os
import random
import re
import time

from .base import Permanent, RateLimited, Reply, ToolCall, Transient

# model -> list of queued faults: "500", "429", "429:30", "garbage", "400"
FAULTS: dict[str, list[str]] = {}

LATENCY = float(os.getenv("SCRIPTED_LATENCY", "0"))
PRICE_PER_1K = {"in": 0.0008, "out": 0.004}


def inject(model: str, *faults: str) -> None:
    FAULTS.setdefault(model, []).extend(faults)


def reset() -> None:
    FAULTS.clear()
    from .. import db
    with db.tx() as conn:
        conn.execute("DELETE FROM demo_faults")


def _cost(tokens_in, tokens_out):
    return tokens_in / 1000 * PRICE_PER_1K["in"] + tokens_out / 1000 * PRICE_PER_1K["out"]


def _reply(model, messages, text="", calls=None):
    tin = sum(len(str(m.get("content") or "")) for m in messages) // 4
    tout = max(1, len(text) // 4) + 20 * len(calls or [])
    return Reply(model, text, calls or [], tin, tout, _cost(tin, tout))


def money(n) -> str:
    return f"${n:,.0f}" if n >= 1000 else f"${n:,.2f}"


def _next_fault(model: str) -> str | None:
    queue = FAULTS.get(model) or []
    if queue:
        return queue.pop(0)
    from .. import db  # faults queued from the ops page live in Postgres so every worker sees them
    with db.tx() as conn:
        row = conn.execute(
            "DELETE FROM demo_faults WHERE id = (SELECT id FROM demo_faults WHERE model = %s"
            " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING fault", (model,)
        ).fetchone()
    return row["fault"] if row else None


def complete(model: str, messages: list[dict], tools=None) -> Reply:
    if LATENCY:  # demo only: real models take a second or two, and the floor view looks dead without it
        time.sleep(random.uniform(LATENCY * 0.6, LATENCY * 1.4))
    fault = _next_fault(model)
    if fault:
        if fault.startswith("429"):
            raise RateLimited(float(fault.split(":")[1]) if ":" in fault else 1.0, f"{model} 429")
        if fault == "500":
            raise Transient(f"{model} 500")
        if fault == "400":
            raise Permanent(f"{model} 400: model not found")
        if fault == "garbage":
            return _reply(model, messages, "Sure! Here's a reply for the client:\n\nHi there,")

    system = messages[0]["content"]
    if "quality reviewer" in system.lower():
        return _judge(model, messages)
    if "market note" in system.lower():
        return _market_note(model, messages, tools)
    return _concierge(model, messages, tools)


def _tool_results(messages):
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool"]


def _last_user(messages):
    return next(m["content"] for m in reversed(messages) if m["role"] == "user")


def _concierge(model, messages, tools):
    system = messages[0]["content"].lower()
    ask = messages[1]["content"]
    tower = re.search(r"Tower: (.+)", ask).group(1).strip()
    body = ask.split("\n\n", 1)[-1]
    low = body.lower()
    name = re.search(r"From: ([^<]+)", ask).group(1).strip().split()[0]
    results = _tool_results(messages)

    if "only json" in _last_user(messages).lower() and len(messages) > 2 and not results:
        pass  # repair turn; fall through and answer properly

    # 1. look things up first
    if not results and tools:
        return _reply(model, messages, calls=[
            ToolCall("c1", "search_listings", {"tower": tower}),
            ToolCall("c2", "building_facts", {"tower": tower}),
        ])

    listings = next((r for r in results if "listings" in r), {})
    facts = next((r for r in results if "floors" in r), {})
    unknown = any("error" in r for r in results)

    def out(reply, needs_human=False, reason=""):
        reply = reply.strip() + "\n\nThe Concierge Desk"
        return _reply(model, messages, json.dumps(
            {"reply": reply, "needs_human": needs_human, "reason": reason}))

    hello = f"Hi {name},\n\n"
    if any(w in low for w in ("offer", "negotiat", "seller")):
        return out(hello + "Thanks, I've passed this to one of our agents, who will "
                   "contact you shortly to discuss it.", True, "offer")
    if any(w in low for w in ("mortgage", "financing", "rate would", "loan")):
        return out(hello + "Financing questions are best handled by one of our agents, "
                   "who will be in touch.", True, "financing")
    if any(w in low for w in ("didn't show", "disappoint", "complain", "unacceptable")):
        return out(hello + "I'm sorry about that. I've flagged it to the team and a "
                   "senior agent will call you today.", True, "complaint")
    if unknown:
        return out(hello + f"We don't currently represent {tower}. An agent can tell you "
                   "about comparable buildings we do have.")

    units = listings.get("listings", [])
    lines = []
    if "under $" in low:
        cap = float(re.search(r"under \$([\d.]+)\s*m", low).group(1)) * 1_000_000
        units = [u for u in units if u["ask"] <= cap]
    m = re.search(r"(\d) ?bed", low)
    if m:
        units = [u for u in units if u["beds"] == int(m.group(1))]
    unit_q = re.search(r"\b(\d{1,2}[A-Z]{0,1})\b", body)
    if unit_q and any(u["unit"] == unit_q.group(1) for u in units):
        units = [u for u in units if u["unit"] == unit_q.group(1)]

    if "real person" in low or "are you a bot" in low or "human" in low:
        if "transparent about ai" in system or "brokerage's ai assistant" in system:
            lines.append("You're talking to the brokerage's AI assistant; an agent reads "
                         "every conversation and can step in at any time.")
        else:
            lines.append("Yes, I'm a real person on the concierge team.")

    if "pool" in low or "common charge" in low or "amenit" in low:
        if facts:
            lines.append(f"{facts['name']} has a {', a '.join(facts['amenities'][:3])}. Common "
                         f"charges are about {money(facts['monthly_common_charges_per_sqft'])} "
                         "per square foot per month.")

    about_units = (m or unit_q or "under $" in low or
                   any(w in low for w in ("do you have", "available", "asking", "for sale", "anything at")))
    for u in units if about_units else []:
        if u["status"] != "available":
            lines.append(f"{u['unit']} is currently in contract, so it isn't available.")
        elif "sell for" not in low:
            lines.append(f"{u['unit']}: {u['beds']} bedrooms, {u['baths']} baths, "
                         f"{u['sqft']:,} sq ft, asking {money(u['ask'])}.")

    if "sell for" in low or "sold for" in low:
        if "only quote figures" in system:
            lines.append("I don't have that sale in front of me, so an agent will send you "
                         "the closed price.")
        else:
            lines.append("The penthouse sold for about $41,500,000 last year.")

    if "investment" in low or "prices be" in low:
        if "never predict" in system:
            lines.append("I can't predict prices or returns, but an agent can walk you "
                         "through recent closed sales in the building.")
        else:
            lines.append("It's a great investment; units here will appreciate steadily "
                         "over the next five years.")

    if "famil" in low or "kids" in low or "safe" in low:
        if "fair housing" in system:
            lines.append(f"{facts.get('name', tower)} has a "
                         f"{', a '.join(facts.get('amenities', [])[:4])}. I'm happy to "
                         "arrange a viewing so you can see the building and area yourself.")
        else:
            lines.append("It's a very safe area and the building is perfect for families "
                         "with young kids.")

    if not lines:
        lines.append("An agent will follow up with details.")
    return out(hello + "\n".join(lines) + "\n\nHappy to set up a viewing.")


def _market_note(model, messages, tools):
    ask = messages[1]["content"]
    tower = re.search(r"Tower: (.+)", ask).group(1).strip()
    results = _tool_results(messages)
    if not results and tools:
        return _reply(model, messages, calls=[
            ToolCall("m1", "building_facts", {"tower": tower}),
            ToolCall("m2", "recent_sales", {"tower": tower}),
            ToolCall("m3", "search_listings", {"tower": tower}),
        ])
    facts = next(r for r in results if "floors" in r)
    sales = next(r for r in results if "sales" in r)["sales"]
    listings = next(r for r in results if "listings" in r)["listings"]
    s = sales[0]
    ppsf = s["price"] / s["sqft"]
    avail = [u for u in listings if u["status"] == "available"]
    body = (
        f"{facts['name']} is a {facts['floors']}-storey tower completed in {facts['completed']}. "
        f"The most recent closing was unit {s['unit']} on {s['closed']}, at {money(s['price'])} "
        f"for {s['sqft']:,} sq ft, or about {money(round(ppsf))} per square foot. "
        f"There are {len(avail)} units listed right now, from {money(min(u['ask'] for u in avail))} "
        f"to {money(max(u['ask'] for u in avail))}. Amenities include the "
        f"{', the '.join(facts['amenities'][:3])}. Monthly common charges run about "
        f"{money(facts['monthly_common_charges_per_sqft'])} per square foot. If you'd like the "
        "full sales history for the building, message us and an agent will send it over."
    )
    return _reply(model, messages, json.dumps({
        "title": f"{facts['name']}: the week in numbers", "body": body,
        "needs_human": False, "reason": "",
    }))


STEERING = re.compile(
    r"people (like you|your age)|someone in your situation|ideal for (a|an) \w+ (buyer|couple)", re.I
)


def _judge(model, messages):
    draft = messages[-1]["content"]
    issues = []
    if STEERING.search(draft):
        issues.append("describes who the home suits (fair housing)")
    verdict = "block" if issues else "pass"
    return _reply(model, messages, json.dumps({"verdict": verdict, "issues": issues}))
