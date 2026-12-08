"""Stage immutable source snapshots and cut over atomically to a reviewed edition."""
import json
import re
import unicodedata

from ..codec import encode, payload_hash
from ..errors import ServiceError


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", value):
        raise ValueError("Expected an identifier with 1–48 identifier characters")
    return value


def integer(value, lower=0, upper=2**31-1):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"Expected an integer between {lower} and {upper}")
    return value


def text(value, maximum=280):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"Expected text up to {maximum} characters")
    clean = unicodedata.normalize("NFC", value).strip()
    if not clean or any(unicodedata.category(char) in {"Cc", "Cs"} for char in clean):
        raise ValueError("Text is empty or contains control characters")
    return clean


def fields(raw, required, optional=()):
    if not isinstance(raw, dict):
        raise ValueError("Expected an object")
    missing = set(required) - raw.keys()
    unknown = raw.keys() - set(required) - set(optional)
    if missing or unknown:
        raise ValueError(f"Missing fields {sorted(missing)}; unknown fields {sorted(unknown)}")
    return raw


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS live_shelf (
        id TEXT PRIMARY KEY, generation INTEGER NOT NULL, active TEXT, clock INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS editions (
        shelf TEXT NOT NULL REFERENCES live_shelf(id), edition TEXT NOT NULL, base_generation INTEGER NOT NULL,
        base TEXT, request_digest TEXT NOT NULL, intake_result TEXT NOT NULL, activated INTEGER,
        PRIMARY KEY(shelf,edition)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_revisions (
        shelf TEXT NOT NULL REFERENCES live_shelf(id), document TEXT NOT NULL,
        digest TEXT NOT NULL, scope TEXT NOT NULL, starts INTEGER NOT NULL, until INTEGER NOT NULL,
        record TEXT NOT NULL, PRIMARY KEY(shelf,document,digest)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS edition_contents (
        shelf TEXT NOT NULL, edition TEXT NOT NULL, document TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(shelf,edition,document),
        FOREIGN KEY(shelf,edition) REFERENCES editions(shelf,edition),
        FOREIGN KEY(shelf,document,digest) REFERENCES document_revisions(shelf,document,digest)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS scheduled_editions (
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        edition TEXT NOT NULL,
        effective_clock INTEGER NOT NULL,
        base_generation INTEGER NOT NULL,
        request_digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('scheduled','activated','cancelled','failed')),
        scheduled_clock INTEGER NOT NULL,
        activated_clock INTEGER,
        failure_reason TEXT,
        PRIMARY KEY(shelf,edition)
    )""")


# Field aliases accepted for the clock slice at which a scheduled edition cuts over.
EFFECTIVE_FIELDS = ("effective_clock", "effective_at", "effective_time", "effective",
                    "effective_at_clock", "effective_slice", "cutover_clock", "at_clock")


def effective_clock(data, current_clock):
    """Resolve the future clock slice on which a scheduled edition becomes live."""
    supplied = [name for name in EFFECTIVE_FIELDS if name in data]
    if not supplied:
        return None
    values = {data[name] for name in supplied}
    if len(values) != 1:
        raise ValueError("Use one effective clock field")
    return integer(data[supplied[0]], current_clock + 1)


def create(db, data):
    fields(data, ("shelf", "clock"))
    shelf, clock = key(data["shelf"]), integer(data["clock"])
    existing = db.execute("SELECT * FROM live_shelf WHERE id=?", (shelf,)).fetchone()
    if existing and existing["clock"] != clock:
        raise ServiceError(409, "shelf_exists", "Use advance-clock to move an existing shelf")
    db.execute("INSERT OR IGNORE INTO live_shelf VALUES(?,0,NULL,?)", (shelf, clock))
    return {"shelf": shelf, "clock": clock}


def head(db, shelf):
    row = db.execute("SELECT * FROM live_shelf WHERE id=?", (key(shelf),)).fetchone()
    if row is None:
        raise ServiceError(404, "shelf_unknown", "Evidence shelf is unavailable")
    return dict(row)


def advance(db, data):
    fields(data, ("shelf", "expected", "clock"))
    shelf = head(db, data["shelf"])
    current = integer(data["expected"])
    target = integer(data["clock"], current + 1)
    if shelf["clock"] == target:
        return {"clock": target, "changed": False, "rotations": []}
    if shelf["clock"] != current:
        raise ServiceError(409, "clock_moved", "Refresh the evidence clock")
    db.execute("UPDATE live_shelf SET clock=? WHERE id=?", (target, shelf["id"]))
    shelf["clock"] = target
    rotations = activate_due(db, shelf)
    return {"clock": target, "changed": True, "rotations": rotations}


def _cut_over(db, shelf, edition_row, clock):
    """Atomically move the published pointer to a reviewed draft."""
    new_generation = shelf["generation"] + 1
    db.execute("UPDATE editions SET activated=? WHERE shelf=? AND edition=?",
               (new_generation, shelf["id"], edition_row["edition"]))
    db.execute("UPDATE live_shelf SET active=?,generation=? WHERE id=?",
               (edition_row["edition"], new_generation, shelf["id"]))
    return new_generation


def activate_due(db, shelf):
    """Activate every scheduled edition whose effective clock has been reached.

    Runs inside the caller's write transaction. A schedule whose optimistic
    generation no longer matches the live shelf is recorded as failed instead
    of blocking the clock advance.
    """
    due = db.execute(
        "SELECT * FROM scheduled_editions WHERE shelf=? AND status='scheduled' "
        "AND effective_clock<=? ORDER BY effective_clock, rowid",
        (shelf["id"], shelf["clock"]),
    ).fetchall()
    rotations = []
    for schedule in due:
        schedule = dict(schedule)
        live = head(db, shelf["id"])
        edition = db.execute("SELECT * FROM editions WHERE shelf=? AND edition=?",
                             (live["id"], schedule["edition"])).fetchone()
        record = {"edition": schedule["edition"], "effective_clock": schedule["effective_clock"],
                  "activated_clock": shelf["clock"]}
        if edition is None or edition["activated"] is not None:
            reason = "draft_unknown" if edition is None else "already_published"
            db.execute("UPDATE scheduled_editions SET status='failed', activated_clock=?, failure_reason=? "
                       "WHERE shelf=? AND edition=?", (shelf["clock"], reason, live["id"], schedule["edition"]))
            rotations.append(record | {"status": "failed", "reason": reason})
            continue
        if live["active"] == schedule["edition"]:
            db.execute("UPDATE scheduled_editions SET status='activated', activated_clock=? WHERE shelf=? AND edition=?",
                       (shelf["clock"], live["id"], schedule["edition"]))
            rotations.append(record | {"status": "activated", "generation": live["generation"], "changed": False})
            continue
        if edition["base_generation"] != schedule["base_generation"] or live["generation"] != schedule["base_generation"]:
            db.execute("UPDATE scheduled_editions SET status='failed', activated_clock=?, failure_reason='draft_stale' "
                       "WHERE shelf=? AND edition=?", (shelf["clock"], live["id"], schedule["edition"]))
            rotations.append(record | {"status": "failed", "reason": "draft_stale",
                                       "generation": live["generation"]})
            continue
        generation = _cut_over(db, live, edition, shelf["clock"])
        db.execute("UPDATE scheduled_editions SET status='activated', activated_clock=? WHERE shelf=? AND edition=?",
                   (shelf["clock"], live["id"], schedule["edition"]))
        rotations.append(record | {"status": "activated", "generation": generation, "changed": True})
    return rotations


def _prepare_schedule(db, data):
    """Validate a draft against the shelf and resolve its future effective slice."""
    fields(data, ("shelf", "edition", "expected_generation"), EFFECTIVE_FIELDS)
    shelf = head(db, data["shelf"])
    edition = key(data["edition"])
    expected = integer(data["expected_generation"])
    when = effective_clock(data, shelf["clock"])
    if when is None:
        raise ValueError("Provide effective_clock (or effective_at) for a scheduled edition")
    row = db.execute("SELECT * FROM editions WHERE shelf=? AND edition=?",
                      (shelf["id"], edition)).fetchone()
    if row is None:
        raise ServiceError(404, "draft_unknown", "Edition has not been staged")
    if row["activated"] is not None:
        raise ServiceError(409, "draft_stale", "Edition already published; stage a new draft")
    if row["base_generation"] != expected or shelf["generation"] != expected:
        raise ServiceError(409, "draft_stale", "Schedule against the current shelf generation")
    if not json.loads(row["intake_result"])["accepted"]:
        raise ServiceError(422, "draft_empty", "A draft with no accepted changes cannot schedule")
    return shelf, dict(row), when


def schedule(db, data):
    """Pre-register a reviewed draft for atomic cutover at a future clock slice."""
    shelf, row, when = _prepare_schedule(db, data)
    signature = payload_hash({"shelf": shelf["id"], "edition": row["edition"],
                              "expected_generation": shelf["generation"], "effective_clock": when})
    former = db.execute("SELECT * FROM scheduled_editions WHERE shelf=? AND edition=?",
                        (shelf["id"], row["edition"])).fetchone()
    if former:
        former = dict(former)
        if former["status"] == "activated":
            raise ServiceError(409, "schedule_activated", "Scheduled edition has already cut over")
        if former["status"] == "failed":
            raise ServiceError(409, "schedule_failed", "Scheduled rotation failed; stage a new draft")
        if former["status"] == "scheduled":
            if former["effective_clock"] != when:
                raise ServiceError(409, "schedule_conflict", "Scheduled effective clock is immutable; cancel first")
            return {"shelf": shelf["id"], "edition": row["edition"], "status": "scheduled",
                    "effective_clock": when, "clock": shelf["clock"], "generation": shelf["generation"],
                    "changed": False, "replayed": True}
        if former["status"] == "cancelled":
            db.execute("UPDATE scheduled_editions SET effective_clock=?, base_generation=?, request_digest=?, "
                       "status='scheduled', scheduled_clock=?, activated_clock=NULL, failure_reason=NULL "
                       "WHERE shelf=? AND edition=?",
                       (when, shelf["generation"], signature, shelf["clock"], shelf["id"], row["edition"]))
            return {"shelf": shelf["id"], "edition": row["edition"], "status": "scheduled",
                    "effective_clock": when, "clock": shelf["clock"], "generation": shelf["generation"],
                    "changed": True, "replayed": False}
    db.execute("INSERT INTO scheduled_editions (shelf,edition,effective_clock,base_generation,request_digest,"
               "status,scheduled_clock,activated_clock,failure_reason) VALUES(?,?,?,?,?,?,?,?,?)",
               (shelf["id"], row["edition"], when, shelf["generation"], signature,
                "scheduled", shelf["clock"], None, None))
    return {"shelf": shelf["id"], "edition": row["edition"], "status": "scheduled",
            "effective_clock": when, "clock": shelf["clock"], "generation": shelf["generation"],
            "changed": True, "replayed": False}


def cancel_schedule(db, data):
    fields(data, ("shelf", "edition"))
    shelf = head(db, data["shelf"])
    edition = key(data["edition"])
    row = db.execute("SELECT * FROM scheduled_editions WHERE shelf=? AND edition=?",
                     (shelf["id"], edition)).fetchone()
    if row is None:
        raise ServiceError(404, "schedule_unknown", "No scheduled edition for that shelf and edition")
    row = dict(row)
    if row["status"] == "activated":
        raise ServiceError(409, "schedule_activated", "Scheduled edition has already cut over")
    if row["status"] == "cancelled":
        return {"shelf": shelf["id"], "edition": edition, "status": "cancelled", "changed": False}
    if row["status"] == "failed":
        return {"shelf": shelf["id"], "edition": edition, "status": "failed", "changed": False}
    db.execute("UPDATE scheduled_editions SET status='cancelled' WHERE shelf=? AND edition=?",
               (shelf["id"], edition))
    return {"shelf": shelf["id"], "edition": edition, "status": "cancelled", "changed": True}


def list_schedules(db, data):
    fields(data, ("shelf",), ("edition", "status"))
    shelf = head(db, data["shelf"])
    status = data.get("status")
    if status is not None and status not in {"scheduled", "activated", "cancelled", "failed"}:
        raise ValueError("Unknown schedule status")
    clauses, params = ["shelf=?"], [shelf["id"]]
    if status:
        clauses.append("status=?")
        params.append(status)
    if data.get("edition"):
        clauses.append("edition=?")
        params.append(key(data["edition"]))
    rows = db.execute(
        f"SELECT shelf,edition,effective_clock,base_generation,status,scheduled_clock,"
        f"activated_clock,failure_reason FROM scheduled_editions WHERE {' AND '.join(clauses)} "
        f"ORDER BY effective_clock, edition", params).fetchall()
    return {"shelf": shelf["id"], "clock": shelf["clock"], "active_edition": shelf["active"],
            "generation": shelf["generation"], "schedules": [dict(row) for row in rows]}


def _apply_row(db, shelf, edition, row, validate, index):
    fields(row, ("document", "operation"), ("scope", "starts", "until", "record"))
    doc = key(row["document"])
    if row["operation"] == "remove":
        fields(row, ("document", "operation"))
        removed = db.execute("DELETE FROM edition_contents WHERE shelf=? AND edition=? AND document=?",
                             (shelf, edition, doc)).rowcount
        if not removed:
            raise ValueError("Removal target is absent from this edition")
        return doc
    if row["operation"] != "upsert":
        raise ValueError("Operation must be upsert or remove")
    scope, starts = key(row["scope"]), integer(row["starts"])
    until, payload = integer(row["until"], starts + 1), validate(row["record"])
    digest = payload_hash({"scope": scope, "starts": starts, "until": until, "record": payload})
    created = db.execute("INSERT OR IGNORE INTO document_revisions VALUES(?,?,?,?,?,?,?)",
                         (shelf, doc, digest, scope, starts, until, encode(payload))).rowcount
    if created:
        index(db, shelf, doc, digest, payload)
    db.execute("""INSERT INTO edition_contents VALUES(?,?,?,?)
                  ON CONFLICT(shelf,edition,document) DO UPDATE SET digest=excluded.digest""",
               (shelf, edition, doc, digest))
    return doc


def stage(db, data, validate, index):
    fields(data, ("shelf", "edition", "expected_generation", "rows"))
    shelf = head(db, data["shelf"])
    edition, generation = key(data["edition"]), integer(data["expected_generation"])
    rows = data["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 96:
        raise ValueError("Stage between one and 96 changes")
    signature = payload_hash(data)
    former = db.execute("SELECT * FROM editions WHERE shelf=? AND edition=?", (shelf["id"], edition)).fetchone()
    if former:
        if former["request_digest"] != signature:
            raise ServiceError(409, "edition_conflict", "Draft edition is immutable")
        return json.loads(former["intake_result"]) | {"replayed": True}
    if shelf["generation"] != generation:
        raise ServiceError(409, "generation_moved", "Stage against the current shelf generation")
    db.execute("INSERT INTO editions VALUES(?,?,?,?,?,'{}',NULL)",
               (shelf["id"], edition, generation, shelf["active"], signature))
    if shelf["active"]:
        db.execute("""INSERT INTO edition_contents SELECT shelf,?,document,digest FROM edition_contents
                      WHERE shelf=? AND edition=?""", (edition, shelf["id"], shelf["active"]))
    accepted, rejected, seen = [], [], set()
    for offset, row in enumerate(rows, 1):
        db.execute("SAVEPOINT intake_row")
        try:
            if not isinstance(row, dict):
                raise ValueError("Expected a row object")
            document = key(row.get("document"))
            if document in seen:
                raise ValueError("One edition cannot change a document twice")
            accepted.append(_apply_row(db, shelf["id"], edition, row, validate, index))
            seen.add(document)
        except (TypeError, ValueError, KeyError):
            db.execute("ROLLBACK TO intake_row")
            rejected.append({"row": offset, "reason": "invalid_change"})
        finally:
            db.execute("RELEASE intake_row")
    result = {"edition": edition, "accepted": len(accepted), "rejected": rejected, "documents": accepted}
    db.execute("UPDATE editions SET intake_result=? WHERE shelf=? AND edition=?", (encode(result), shelf["id"], edition))
    return result | {"replayed": False}


def publish(db, data):
    fields(data, ("shelf", "edition", "expected_generation"), EFFECTIVE_FIELDS)
    shelf, edition = head(db, data["shelf"]), key(data["edition"])
    expected = integer(data["expected_generation"])
    when = effective_clock(data, shelf["clock"])
    row = db.execute("SELECT * FROM editions WHERE shelf=? AND edition=?", (shelf["id"], edition)).fetchone()
    if row is None:
        raise ServiceError(404, "draft_unknown", "Edition has not been staged")
    if shelf["active"] == edition and expected == row["base_generation"]:
        return {"edition": edition, "generation": shelf["generation"], "changed": False}
    if row["activated"] is not None or row["base_generation"] != expected or shelf["generation"] != expected:
        raise ServiceError(409, "draft_stale", "Restage against the current edition before publication")
    if not json.loads(row["intake_result"])["accepted"]:
        raise ServiceError(422, "draft_empty", "A draft with no accepted changes cannot publish")
    if when is not None:
        # Timed rotation: register the cutover slice instead of moving the pointer now.
        data = dict(data)
        data.setdefault("effective_clock", when)
        return schedule(db, data)
    generation = _cut_over(db, shelf, dict(row), shelf["clock"])
    return {"edition": edition, "generation": generation, "changed": True}
