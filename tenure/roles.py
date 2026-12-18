"""Role templates: one TOML file per role, plus a JSONL file of eval cases."""

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .config import settings
from .tools import TOOLS

KNOWN_RULES = {
    "fair_housing", "no_investment_promises", "grounded_figures",
    "no_ai_denial", "contact_details", "length",
}


@dataclass
class Role:
    id: str
    name: str
    persona: str
    version: int
    summary: str
    work_models: list[str]
    review_models: list[str]
    tools: list[str]
    max_steps: int
    max_run_usd: float
    daily_usd: float
    eval_pass_rate: float
    supervised_streak: int
    demote_after_blocks: int
    channel: str
    fields: dict[str, str]
    rules: list[str]
    max_words: int
    llm_check: bool
    system: str
    input: str
    evals: list[dict]

    def render_input(self, data: dict) -> str:
        return self.input.strip().format_map(_Blank(data))


class _Blank(dict):
    def __missing__(self, key):
        return ""


def path(role_id: str) -> Path:
    return settings.roles_dir / f"{role_id}.toml"


def load(role_id: str) -> Role:
    file = path(role_id)
    raw = tomllib.loads(file.read_text())
    evals_file = file.with_name(f"{role_id}.evals.jsonl")
    evals = []
    if evals_file.exists():
        evals = [json.loads(line) for line in evals_file.read_text().splitlines() if line.strip()]
    r, m, lim, pro, out, rev, pr = (
        raw["role"], raw["models"], raw["limits"], raw["promotion"],
        raw["output"], raw["review"], raw["prompt"],
    )
    return Role(
        id=r["id"], name=r["name"], persona=r.get("persona", r["name"]),
        version=r["version"], summary=r.get("summary", ""),
        work_models=m["work"], review_models=m.get("review", []),
        tools=raw.get("tools", {}).get("allowed", []),
        max_steps=lim["max_steps"], max_run_usd=lim["max_run_usd"], daily_usd=lim["daily_usd"],
        eval_pass_rate=pro["eval_pass_rate"], supervised_streak=pro["supervised_streak"],
        demote_after_blocks=pro["demote_after_blocks"],
        channel=out["channel"], fields=out["fields"],
        rules=rev["rules"], max_words=rev.get("max_words", 200), llm_check=rev.get("llm_check", False),
        system=pr["system"].strip(), input=pr["input"],
        evals=evals,
    )


def problems(role: Role) -> list[str]:
    """What's wrong with a template, before it costs anything to run."""
    out = []
    if not role.work_models:
        out.append("no work models")
    if role.llm_check and not role.review_models:
        out.append("llm_check is on but there are no review models")
    for t in role.tools:
        if t not in TOOLS:
            out.append(f"unknown tool {t}")
    for rule in role.rules:
        if rule not in KNOWN_RULES:
            out.append(f"unknown rule {rule}")
    if "needs_human" not in role.fields:
        out.append("output has no needs_human field, so it can never hand off")
    if len(role.evals) < 3:
        out.append(f"only {len(role.evals)} eval cases; write at least 3")
    if role.max_run_usd > role.daily_usd:
        out.append("max_run_usd is above daily_usd")
    if not 0 < role.eval_pass_rate <= 1:
        out.append("eval_pass_rate must be in (0, 1]")
    return out
