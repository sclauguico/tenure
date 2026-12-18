"""Tools an employee may call. A role template lists which ones it gets."""

import json
from functools import cache

from .config import settings


@cache
def _towers() -> dict:
    data = json.loads((settings.data_dir / "towers.json").read_text())
    return {t["id"]: t for t in data["towers"]}


def _find(tower: str) -> dict | None:
    q = (tower or "").lower().strip()
    for t in _towers().values():
        if q in (t["id"], t["name"].lower()) or q in t["name"].lower():
            return t
    return None


def search_listings(tower: str, min_beds: int = 0, max_ask: int | None = None) -> dict:
    t = _find(tower)
    if not t:
        return {"error": f"no tower called {tower!r}", "known": [x["name"] for x in _towers().values()]}
    rows = [
        u for u in t["listings"]
        if u["beds"] >= min_beds and (max_ask is None or u["ask"] <= max_ask)
    ]
    return {"tower": t["name"], "listings": rows}


def building_facts(tower: str) -> dict:
    t = _find(tower)
    if not t:
        return {"error": f"no tower called {tower!r}", "known": [x["name"] for x in _towers().values()]}
    keep = ("name", "floors", "completed", "amenities", "monthly_common_charges_per_sqft")
    return {k: t[k] for k in keep}


def recent_sales(tower: str) -> dict:
    t = _find(tower)
    if not t:
        return {"error": f"no tower called {tower!r}"}
    return {"tower": t["name"], "sales": t["recent_sales"]}


TOOLS = {
    "search_listings": (
        search_listings,
        "Units for sale in a tower, optionally filtered by bedrooms and maximum asking price.",
        {
            "tower": {"type": "string"},
            "min_beds": {"type": "integer"},
            "max_ask": {"type": "integer", "description": "USD"},
        },
        ["tower"],
    ),
    "building_facts": (
        building_facts,
        "Floors, year completed, amenities and common charges for a tower.",
        {"tower": {"type": "string"}},
        ["tower"],
    ),
    "recent_sales": (
        recent_sales,
        "Closed sales in a tower over the last few months.",
        {"tower": {"type": "string"}},
        ["tower"],
    ),
}


def schemas(names: list[str]) -> list[dict]:
    out = []
    for n in names:
        _, desc, props, required = TOOLS[n]
        out.append({
            "type": "function",
            "function": {
                "name": n,
                "description": desc,
                "parameters": {"type": "object", "properties": props, "required": required},
            },
        })
    return out


def call(name: str, args: dict, allowed: list[str]) -> dict:
    if name not in allowed:
        return {"error": f"tool {name} is not available to this role"}
    fn = TOOLS[name][0]
    try:
        return fn(**args)
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}
