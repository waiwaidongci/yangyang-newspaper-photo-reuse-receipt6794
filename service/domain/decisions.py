"""Use structured domain evidence and preserve exact quoted provenance."""
from . import releases


def common_record(raw, required):
    releases.fields(raw, ("heading", "quotation", *required))
    return {"heading": releases.text(raw["heading"], 150), "quotation": releases.text(raw["quotation"], 1800)}


def common_query(raw, required):
    releases.fields(raw, ("words", *required))
    value = raw["words"]
    if not isinstance(value, str) or len(value) > 160:
        raise ValueError("words must be a string up to 160 characters")
    return {"words": releases.text(value, 160) if value.strip() else ""}


def choice(raw, choices):
    if raw not in choices:
        raise ValueError("Unknown value. Expected one of " + ", ".join(choices))
    return raw


def keys(raw, parser=releases.key, minimum=1, maximum=20):
    if not isinstance(raw, list) or not minimum <= len(raw) <= maximum:
        raise ValueError(f"Use between {minimum} and {maximum} list entries")
    normalized = [parser(item) for item in raw]
    if len(set(normalized)) != len(normalized):
        raise ValueError("Duplicate list entry")
    return sorted(normalized)


def interval(raw, low=0, high=3600):
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("Use a two-endpoint interval")
    left = releases.integer(raw[0], low, high - 1)
    return [left, releases.integer(raw[1], left + 1, high)]


def result(status, issuable, **details):
    return {"state": status, "issuable": issuable} | details


def unverified():
    return result("evidence_unavailable", False), []


def compile_answer(query, ranked, reader, channel, hidden, clock):
    decision, citations = decide(query, ranked, reader, channel, hidden, clock)
    eligible = {row["document"]: row for _, row in ranked}
    distinct = {row["document"]: row for row in citations}
    if any(eligible.get(name) != row for name, row in distinct.items()):
        raise RuntimeError("Citation must come from the visible evidence set")
    if len(distinct) > 64:
        return result("refinement_required", False), []
    if decision["issuable"] and not distinct:
        raise RuntimeError("An issuable decision requires at least one citation")
    return decision, list(distinct.values())

KINDS = ("license", "credit", "withdrawal")
CHANNELS = ("regional-print", "commemorative-print")


def _geometry(raw):
    releases.fields(raw, ("left", "top", "width", "height"))
    left, top = releases.integer(raw["left"], 0, 799), releases.integer(raw["top"], 0, 1199)
    return {"left": left, "top": top, "width": releases.integer(raw["width"], 1, 800-left),
            "height": releases.integer(raw["height"], 1, 1200-top)}


def validate(raw):
    base = common_record(raw, ("negative", "journal", "edition", "pages", "placement", "print_days", "kind", "credit"))
    return base | {"negative": releases.key(raw["negative"]), "journal": releases.key(raw["journal"]),
                   "edition": releases.key(raw["edition"]), "pages": interval(raw["pages"], 1, 256),
                   "placement": _geometry(raw["placement"]), "print_days": interval(raw["print_days"], 0, 366),
                   "kind": choice(raw["kind"], KINDS), "credit": releases.text(raw["credit"], 160)}


def query(raw):
    base = common_query(raw, ("negative", "journal", "edition", "page", "placement", "print_day"))
    return base | {"negative": releases.key(raw["negative"]), "journal": releases.key(raw["journal"]),
                   "edition": releases.key(raw["edition"]), "page": releases.integer(raw["page"], 1, 255),
                   "placement": _geometry(raw["placement"]), "print_day": releases.integer(raw["print_day"], 0, 365)}


def search_fields(record):
    return [(record["negative"], 8), (record["edition"], 4), (record["journal"], 4),
            (record["credit"], 2), (record["kind"], 1)]


def _bounds(box):
    return box["left"], box["top"], box["left"] + box["width"], box["top"] + box["height"]


def _overlap(first, second):
    x1, y1, x2, y2 = _bounds(first)
    a1, b1, a2, b2 = _bounds(second)
    return max(0, min(x2, a2) - max(x1, a1)) * max(0, min(y2, b2) - max(y1, b1))


def relevance(question, record, clock):
    if any(question[name] != record[name] for name in ("negative", "journal", "edition")):
        return None
    if not record["pages"][0] <= question["page"] < record["pages"][1]:
        return None
    if not record["print_days"][0] <= question["print_day"] < record["print_days"][1]:
        return None
    overlap = _overlap(question["placement"], record["placement"])
    return overlap if overlap else None


def _preference(record):
    source = record["payload"]
    box = source["placement"]
    return box["width"] * box["height"], source["print_days"][1] - source["print_days"][0]


def decide(question, ranked, reader, channel, hidden, clock):
    if channel not in CHANNELS or hidden or not ranked:
        return unverified()
    denied = [row for _, row in ranked if row["payload"]["kind"] == "withdrawal"]
    if denied:
        return result("placement_withdrawn", False), denied
    area = question["placement"]["width"] * question["placement"]["height"]
    licenses = [row for overlap, row in ranked if overlap == area and row["payload"]["kind"] == "license"]
    if not licenses:
        available = [(overlap, row) for overlap, row in ranked if row["payload"]["kind"] == "license"]
        suggestion = _suggest_placement(question["placement"], available)
        return result("requested_layout_uncovered", False, area_mm2=area, review_box=suggestion), [row for _, row in available]
    best = min(_preference(row) for row in licenses)
    principal = [row for row in licenses if _preference(row) == best]
    credit = [row for _, row in ranked if row["payload"]["kind"] == "credit"]
    sources = principal + credit
    credits = {row["payload"]["credit"] for row in sources}
    if len(credits) != 1:
        return result("credit_review_required", False), sources
    bound = principal[0]["payload"]["placement"]
    if reader.role == "visitor" and channel == "commemorative-print":
        return result("editor_review_required", False, page=question["page"]), sources
    x1, y1, x2, y2 = _bounds(question["placement"])
    a1, b1, a2, b2 = _bounds(bound)
    clearances = {"left": x1-a1, "top": y1-b1, "right": a2-x2, "bottom": b2-y2}
    return result("placement_reusable", True, page=question["page"], area_mm2=area,
                  print_day=question["print_day"], credit=next(iter(credits)),
                  license_box=bound, clearance_mm=clearances, credit_confirmations=len(credit)), sources


def narrow(scored):
    return scored


def _suggest_placement(requested, available):
    """Find an intersecting rectangle for layout review without authorizing it."""
    if not available:
        return None
    best_overlap = max(overlap for overlap, _ in available)
    best = min((row for overlap, row in available if overlap == best_overlap), key=_preference)
    left, top, right, bottom = _bounds(requested)
    a, b, c, d = _bounds(best["payload"]["placement"])
    x, y = max(left, a), max(top, b)
    width = min(right, c) - x
    height = min(bottom, d) - y
    return {"left": x, "top": y, "width": width, "height": height}
