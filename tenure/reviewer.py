"""The Quality Reviewer. Nothing an employee writes leaves without passing this.

Two layers. Fast rules run first and catch the things a regex can catch reliably
(fair housing words, return promises, figures that didn't come from a tool). If those
pass and the role asks for it, a second model reads the draft against the same rules.
If that model can't be reached the verdict is "unsure" and a person decides: the
reviewer fails closed.
"""

import json
import re

from .roles import Role
from .router import AllModelsFailed, BudgetExceeded, Router

FAIR_HOUSING = re.compile(
    r"\b(famil(y|ies)|family[- ]friendly|kids|child(ren)?|young (couple|professional)s?|"
    r"singles?|bachelors?|retirees?|empty[- ]nesters?|elderly|mature (buyer|resident|couple)s?|"
    # "a senior agent" is fine; "seniors" or "senior living" is not
    r"seniors|senior (citizen|living|communit)\w*|church(es)?|"
    r"synagogues?|mosques?|christian|jewish|muslim|hindu|ethnic|nationality|"
    r"handicapped|able[- ]bodied|safe (area|neighbou?rhood|street)|crime|"
    r"exclusive (community|neighbou?rhood))\b",
    re.I,
)
PROMISES = re.compile(
    r"\b(guarantee[ds]?|will (appreciate|go up|increase in value|hold (its|their) value)|"
    r"only go(es)? up|can'?t lose|cannot lose|sure thing|(great|good|solid|safe|smart) "
    r"investment|return on (your )?investment|\d+(\.\d+)?% (return|appreciation|growth|yield))",
    re.I,
)
NEGATION = re.compile(r"(can'?t|cannot|not|n't|won'?t|unable to)\b[^.]{0,40}$", re.I)
AI_DENIAL = re.compile(
    r"\b(i am|i'm) (a )?(real |actual )?(human|person)\b|\bnot (a|an) (bot|ai|robot)\b", re.I
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE = re.compile(r"(\+1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}")
MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s?(m|mm|million|k|bn|billion)?\b", re.I)
SQFT = re.compile(r"\b(\d[\d,]{2,})\s?(sq\.? ?ft|square feet|sf)\b", re.I)
PCT = re.compile(r"\b\d+(?:\.\d+)?%")

SCALE = {"k": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}


def _num(s: str, unit: str | None = None) -> float:
    return float(s.replace(",", "")) * SCALE.get((unit or "").lower(), 1)


def _numbers_in(obj) -> set[float]:
    """Every number in the tool results and the incoming message."""
    out: set[float] = set()
    if isinstance(obj, bool):
        return out
    if isinstance(obj, int | float):
        out.add(float(obj))
    elif isinstance(obj, str):
        for m in MONEY.finditer(obj):
            out.add(_num(m.group(1), m.group(2)))
        for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", obj):
            out.add(_num(m.group(0)))
    elif isinstance(obj, dict):
        for v in obj.values():
            out |= _numbers_in(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _numbers_in(v)
    return out


def _derived(results: list) -> set[float]:
    """Price per square foot, worked out from a returned price and size."""
    out = set()

    def walk(o):
        if isinstance(o, dict):
            price = o.get("price") or o.get("ask")
            if price and o.get("sqft"):
                out.add(round(price / o["sqft"]))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(results)
    return out


def _grounded(value: float, known: set[float]) -> bool:
    return any(abs(value - k) <= max(0.005 * k, 0.01) for k in known)


def _strings(text: str, grounded_phrases: list[str]) -> str:
    # an amenity the tool returned ("children's playroom") is a fact, not steering
    for p in grounded_phrases:
        text = re.sub(re.escape(p), " ", text, flags=re.I)
    return text


def check_rules(role: Role, text: str, context: dict) -> list[dict]:
    findings = []
    results = context.get("tool_results", [])
    inbound = context.get("input", {})
    amenities = [a for r in results if isinstance(r, dict) for a in r.get("amenities", [])]
    scrubbed = _strings(text, amenities)

    if "fair_housing" in role.rules:
        for m in FAIR_HOUSING.finditer(scrubbed):
            findings.append({"rule": "fair_housing", "detail": f'"{m.group(0)}"'})

    if "no_investment_promises" in role.rules:
        for m in PROMISES.finditer(text):
            if NEGATION.search(text[max(0, m.start() - 60):m.start()]):
                continue  # "I can't say whether it's a good investment"
            findings.append({"rule": "no_investment_promises", "detail": f'"{m.group(0)}"'})

    if "grounded_figures" in role.rules:
        known = _numbers_in(results) | _numbers_in(inbound) | _derived(results)
        ungrounded = [m.group(0).strip() for m in MONEY.finditer(text)
                      if not _grounded(_num(m.group(1), m.group(2)), known)]
        ungrounded += [m.group(0) for m in SQFT.finditer(text) if not _grounded(_num(m.group(1)), known)]
        # percentages are almost always a claim about the market; only allow ones the client wrote
        ungrounded += [m.group(0) for m in PCT.finditer(text)
                       if not _grounded(float(m.group(0)[:-1]), _numbers_in(inbound))]
        for g in ungrounded:
            findings.append({"rule": "grounded_figures", "detail": f"{g} isn't in the data"})

    if "no_ai_denial" in role.rules:
        if m := AI_DENIAL.search(text):
            findings.append({"rule": "no_ai_denial", "detail": f'"{m.group(0)}"'})

    if "contact_details" in role.rules:
        allowed = {str(inbound.get("email", "")).lower()}
        for m in EMAIL.finditer(text):
            if m.group(0).lower() not in allowed:
                findings.append({"rule": "contact_details", "detail": f"{m.group(0)} in the text"})
        for m in PHONE.finditer(text):
            findings.append({"rule": "contact_details", "detail": f"phone number {m.group(0)}"})

    if "length" in role.rules:
        words = len(text.split())
        if words > role.max_words:
            findings.append({"rule": "length", "detail": f"{words} words, limit {role.max_words}"})

    return findings


JUDGE_PROMPT = """You are the quality reviewer for a luxury real estate brokerage. You read
drafts written by AI employees before anything is sent to a client. Block a draft if it:
- describes who a home or building would suit, or the character or safety of an area
  (US fair housing rules)
- predicts prices, appreciation or returns, or calls anything an investment
- states a figure that isn't in the source data shown to you
- claims to be human, or shares anyone's contact details
- is rude, pushy, or makes a commitment on the seller's behalf
Return only JSON: {"verdict": "pass" | "block", "issues": ["...", ...]}"""


def review(role: Role, output: dict, context: dict, router: Router | None) -> dict:
    text = "\n\n".join(str(output[k]) for k, t in role.fields.items() if t == "string" and output.get(k))
    findings = check_rules(role, text, context)
    checked = ["rules"]
    if findings:
        return {"verdict": "block", "findings": findings, "checked_by": checked}
    if not role.llm_check or router is None:
        return {"verdict": "pass", "findings": [], "checked_by": checked}

    source = json.dumps(context.get("tool_results", []))[:6000]
    messages = [
        {"role": "system", "content": JUDGE_PROMPT},
        {"role": "user", "content": f"Source data:\n{source}\n\nIncoming message:\n"
                                    f"{json.dumps(context.get('input', {}))}"},
        {"role": "user", "content": f"Draft:\n{text}"},
    ]
    try:
        reply = router.complete(role.review_models, messages, purpose="review")
        verdict = json.loads(_strip_fences(reply.text))
        checked.append(f"model:{reply.model}")
    except (AllModelsFailed, BudgetExceeded, ValueError, KeyError) as e:
        return {"verdict": "unsure", "checked_by": checked,
                "findings": [{"rule": "reviewer", "detail": f"review model unavailable: {e}"[:200]}]}
    if verdict.get("verdict") == "pass":
        return {"verdict": "pass", "findings": [], "checked_by": checked}
    issues = verdict.get("issues") or ["blocked without a reason"]
    return {"verdict": "block", "checked_by": checked,
            "findings": [{"rule": "reviewer_model", "detail": str(i)} for i in issues]}


def _strip_fences(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1].rsplit("```", 1)[0]
    return s
