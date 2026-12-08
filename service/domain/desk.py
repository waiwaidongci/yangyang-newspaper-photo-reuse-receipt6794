"""Capture follow-up questions and enforce reviewed handoff state transitions."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, index, releases


def _ensure_column(db, table, column, declaration):
    columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS question_files (
        id TEXT PRIMARY KEY, shelf TEXT NOT NULL REFERENCES live_shelf(id),
        actor TEXT NOT NULL, channel TEXT NOT NULL, last_turn INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS saved_questions (
        file TEXT NOT NULL REFERENCES question_files(id), turn INTEGER NOT NULL,
        request TEXT NOT NULL, proof TEXT NOT NULL, edition TEXT, epoch INTEGER NOT NULL,
        PRIMARY KEY(file,turn)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS evidence_copies (
        id TEXT PRIMARY KEY, file TEXT NOT NULL, turn INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','issued','withdrawn')), proof TEXT NOT NULL,
        issuance TEXT, issued_clock INTEGER,
        reconcile_state TEXT NOT NULL DEFAULT 'awaiting',
        reconcile_reason TEXT, reprepare_count INTEGER NOT NULL DEFAULT 0, reconciled_clock INTEGER,
        FOREIGN KEY(file,turn) REFERENCES saved_questions(file,turn)
    )""")
    # Databases created before timed rotation keep the original shape; add the
    # attestation and reconciliation columns in place.
    for column, declaration in (
        ("issuance", "TEXT"),
        ("issued_clock", "INTEGER"),
        ("reconcile_state", "TEXT NOT NULL DEFAULT 'awaiting'"),
        ("reconcile_reason", "TEXT"),
        ("reprepare_count", "INTEGER NOT NULL DEFAULT 0"),
        ("reconciled_clock", "INTEGER"),
    ):
        _ensure_column(db, "evidence_copies", column, declaration)
    db.execute("""CREATE TABLE IF NOT EXISTS copy_reconciliations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        copy TEXT NOT NULL REFERENCES evidence_copies(id),
        at_clock INTEGER NOT NULL,
        verdict TEXT NOT NULL CHECK(verdict IN ('reprepared','blocked','unchanged')),
        reason TEXT, old_proof TEXT, new_proof TEXT,
        detail TEXT NOT NULL DEFAULT '{}'
    )""")


def own_file(db, name, actor):
    row = db.execute("SELECT * FROM question_files WHERE id=? AND actor=?",
                     (releases.key(name), releases.key(actor))).fetchone()
    if not row:
        raise ServiceError(404, "question_file_unknown", "Question file is unavailable")
    file = dict(row)
    shelf = releases.head(db, file["shelf"])
    audiences.require(db, shelf, file["actor"], file["channel"])
    return file


def _turn(db, file, turn):
    row = db.execute("SELECT * FROM saved_questions WHERE file=? AND turn=?",
                     (file["id"], releases.integer(turn, 1))).fetchone()
    if row is None:
        raise ServiceError(404, "question_unknown", "Question number is unavailable")
    return dict(row)


def _request(file, question):
    return {"shelf": file["shelf"], "actor": file["actor"], "channel": file["channel"], "query": question}


def _save(db, file, answer, turn):
    db.execute("INSERT INTO saved_questions VALUES(?,?,?,?,?,?)", (file["id"], turn, encode(answer["query"]),
               answer["proof"], answer["edition"], answer["profile_epoch"]))
    db.execute("UPDATE question_files SET last_turn=? WHERE id=?", (turn, file["id"]))
    return {"file": file["id"], "turn": turn} | answer


def open_file(db, raw):
    releases.fields(raw, ("file", "shelf", "actor", "channel", "query"))
    name = releases.key(raw["file"])
    request = index.normalize({key: value for key, value in raw.items() if key != "file"})
    answer = index.answer(db, request)
    known = db.execute("SELECT * FROM question_files WHERE id=?", (name,)).fetchone()
    if known:
        file = own_file(db, name, request["actor"])
        first = _turn(db, file, 1)
        if (file["shelf"], file["channel"], first["request"]) != (
                request["shelf"], request["channel"], encode(answer["query"])):
            raise ServiceError(409, "file_conflict", "Question file already has another opening question")
        return {"file": name, "turn": 1} | answer
    db.execute("INSERT INTO question_files VALUES(?,?,?,?,0)", (name, request["shelf"], request["actor"], request["channel"]))
    return _save(db, own_file(db, name, request["actor"]), answer, 1)


def follow(db, data):
    releases.fields(data, ("file", "actor", "expected_turn", "change"))
    file = own_file(db, data["file"], data["actor"])
    expected = releases.integer(data["expected_turn"], 1)
    if expected != file["last_turn"]:
        raise ServiceError(409, "question_moved", "Refresh the latest question")
    base = json.loads(_turn(db, file, expected)["request"])
    patch = data["change"]
    if not isinstance(patch, dict) or not patch or patch.keys() - base.keys():
        raise ValueError("Refine one or more question fields")
    return _save(db, file, index.answer(db, _request(file, base | patch)), expected + 1)


def _refresh(db, file, turn):
    saved = _turn(db, file, turn)
    current = index.answer(db, _request(file, json.loads(saved["request"])))
    return saved, current


def reread(db, data):
    releases.fields(data, ("file", "actor", "turn"))
    file = own_file(db, data["file"], data["actor"])
    saved, current = _refresh(db, file, data["turn"])
    return {"file": file["id"], "turn": saved["turn"], "changed": saved["proof"] != current["proof"],
            "original_edition": saved["edition"], "original_epoch": saved["epoch"]} | current


def prepare(db, data):
    releases.fields(data, ("file", "actor", "turn", "copy"))
    file = own_file(db, data["file"], data["actor"])
    copy = releases.key(data["copy"])
    saved, current = _refresh(db, file, data["turn"])
    if not current["decision"]["issuable"] or current["proof"] != saved["proof"]:
        raise ServiceError(409, "review_required", "Current evidence needs a fresh verified turn")
    previous = db.execute("SELECT * FROM evidence_copies WHERE id=?", (copy,)).fetchone()
    if previous:
        if (previous["file"], previous["turn"], previous["proof"]) != (file["id"], saved["turn"], saved["proof"]):
            raise ServiceError(409, "copy_conflict", "Copy identifier already reserved")
        return {"copy": copy, "status": previous["status"]}
    db.execute("""INSERT INTO evidence_copies (id,file,turn,status,proof,reconcile_state)
                  VALUES(?,?,?,'pending',?,'awaiting')""",
               (copy, file["id"], saved["turn"], saved["proof"]))
    return {"copy": copy, "status": "pending"}


def _copy(db, data):
    releases.fields(data, ("file", "actor", "copy"))
    file = own_file(db, data["file"], data["actor"])
    row = db.execute("SELECT * FROM evidence_copies WHERE file=? AND id=?",
                     (file["id"], releases.key(data["copy"]))).fetchone()
    if row is None:
        raise ServiceError(404, "copy_unknown", "Evidence copy is unavailable")
    return file, row


def issue(db, data):
    file, row = _copy(db, data)
    if row["status"] == "withdrawn":
        raise ServiceError(410, "copy_withdrawn", "This evidence copy has been withdrawn")
    shelf = releases.head(db, file["shelf"])
    _, current = _refresh(db, file, row["turn"])
    fresh = current["proof"] == row["proof"] and current["decision"]["issuable"]
    if not fresh and row["status"] == "pending":
        # A scheduled rotation (or any live edition change) landed before the
        # handoff: the system decides per unsigned dossier whether the current
        # evidence still supports re-preparation.
        outcome = reconcile_copy(db, file, row, current)
        if outcome["verdict"] != "reprepared":
            raise ServiceError(
                410, "copy_stale",
                "The evidence proof no longer matches the live edition; re-prepare a verified turn",
                details={"copy": row["id"], "file": file["id"], "turn": row["turn"],
                         "reprepare": False, "verdict": outcome["verdict"],
                         "reason": outcome.get("reason"), "edition": current["edition"],
                         "generation": current["generation"]})
        row = db.execute("SELECT * FROM evidence_copies WHERE id=?", (row["id"],)).fetchone()
        fresh = current["proof"] == row["proof"] and current["decision"]["issuable"]
    if not fresh:
        # An already issued dossier is archived and stays verifiable by number,
        # but a fresh signing against a rotated edition is refused; retries of
        # the original signing are deduplicated at the request/copy boundary.
        raise ServiceError(410, "copy_stale", "The evidence proof no longer matches the live edition")
    receipt = payload_hash({"copy": row["id"], "proof": current["proof"]})
    snapshot = {"copy": row["id"], "status": "issued", "edition": current["edition"],
                "generation": current["generation"], "profile_epoch": current["profile_epoch"],
                "decision": current["decision"], "citations": current["citations"],
                "receipt": receipt, "proof": current["proof"], "issued_clock": shelf["clock"]}
    db.execute("""UPDATE evidence_copies SET status='issued', proof=?, issuance=?, issued_clock=?,
                  reconcile_state='issued', reconcile_reason=? WHERE id=?""",
               (current["proof"], encode(snapshot), shelf["clock"], current["decision"]["state"], row["id"]))
    return {"copy": row["id"], "status": "issued", "edition": current["edition"], "decision": current["decision"],
            "citations": current["citations"], "receipt": receipt}


def reconcile_copy(db, file, row, current):
    """Decide the re-preparation fate of one unsigned copy against live evidence.

    ``reprepared`` rebinds the copy to the fresh proof so the counter can sign
    it without a new question turn; ``blocked`` leaves the dossier unsigned and
    records why (for example a withdrawal covering the requested photo).
    """
    clock = releases.head(db, file["shelf"])["clock"]
    copy_id = row["id"]
    old_proof = row["proof"]
    decision = current["decision"]
    if row["status"] != "pending":
        return {"copy": copy_id, "file": file["id"], "turn": row["turn"],
                "verdict": "skipped", "status": row["status"], "reprepare": False}
    if decision["issuable"] and current["proof"] == old_proof:
        verdict, reason, new_proof = "unchanged", decision["state"], old_proof
        db.execute("""UPDATE evidence_copies SET reconcile_state='ready', reconcile_reason=?,
                      reconciled_clock=? WHERE id=?""", (reason, clock, copy_id))
    elif decision["issuable"]:
        verdict, reason, new_proof = "reprepared", decision["state"], current["proof"]
        db.execute("""UPDATE evidence_copies SET proof=?, reconcile_state='reprepared', reconcile_reason=?,
                      reprepare_count=reprepare_count+1, reconciled_clock=? WHERE id=?""",
                   (new_proof, reason, clock, copy_id))
    else:
        verdict, reason, new_proof = "blocked", decision["state"], old_proof
        db.execute("""UPDATE evidence_copies SET reconcile_state='blocked', reconcile_reason=?,
                      reconciled_clock=? WHERE id=?""", (reason, clock, copy_id))
    detail = encode({"edition": current["edition"], "generation": current["generation"],
                    "state": decision["state"], "issuable": decision["issuable"]})
    db.execute("""INSERT INTO copy_reconciliations(copy,at_clock,verdict,reason,old_proof,new_proof,detail)
                 VALUES(?,?,?,?,?,?,?)""",
               (copy_id, clock, verdict, reason, old_proof,
                new_proof if verdict == "reprepared" else None, detail))
    return {"copy": copy_id, "file": file["id"], "turn": row["turn"], "verdict": verdict,
            "reason": reason, "reprepare": verdict == "reprepared",
            "edition": current["edition"], "generation": current["generation"], "proof": new_proof}


def _bucket(outcome):
    return outcome["verdict"] if outcome["verdict"] in ("reprepared", "blocked", "unchanged") else "unchanged"


def reconcile_pending(db, shelf_id):
    """System-wide decision for every unsigned dossier on a shelf."""
    shelf = releases.head(db, shelf_id)
    rows = db.execute("""SELECT c.* FROM evidence_copies c JOIN question_files f ON f.id=c.file
                         WHERE f.shelf=? AND c.status='pending' ORDER BY c.id""", (shelf_id,)).fetchall()
    report = {"shelf": shelf_id, "clock": shelf["clock"],
              "reprepared": [], "blocked": [], "unchanged": []}
    for row in rows:
        file = dict(db.execute("SELECT * FROM question_files WHERE id=?", (row["file"],)).fetchone())
        try:
            _, current = _refresh(db, file, row["turn"])
            outcome = reconcile_copy(db, file, row, current)
        except ServiceError as exc:
            db.execute("""UPDATE evidence_copies SET reconcile_state='blocked', reconcile_reason=?,
                          reconciled_clock=? WHERE id=?""", (exc.code, shelf["clock"], row["id"]))
            db.execute("""INSERT INTO copy_reconciliations(copy,at_clock,verdict,reason,old_proof,new_proof,detail)
                          VALUES(?,?, 'blocked', ?, ?, NULL, ?)""",
                       (row["id"], shelf["clock"], exc.code, row["proof"],
                        encode({"error": exc.code, "message": str(exc)})))
            outcome = {"copy": row["id"], "file": file["id"], "turn": row["turn"],
                       "verdict": "blocked", "reason": exc.code, "reprepare": False}
        report[_bucket(outcome)].append(outcome)
    return report


def reconcile_action(db, data):
    """Run the system's unsigned-copy decision, shelf-wide or for one numbered copy."""
    releases.fields(data, ("shelf",), ("file", "actor", "copy"))
    if not data.get("file"):
        return reconcile_pending(db, data["shelf"])
    if not data.get("actor") or not data.get("copy"):
        raise ValueError("Scoped reconciliation needs file, actor and copy")
    file = own_file(db, data["file"], data["actor"])
    copy_id = releases.key(data["copy"])
    row = db.execute("SELECT * FROM evidence_copies WHERE file=? AND id=?", (file["id"], copy_id)).fetchone()
    if row is None:
        raise ServiceError(404, "copy_unknown", "Evidence copy is unavailable")
    shelf = releases.head(db, file["shelf"])
    report = {"shelf": file["shelf"], "clock": shelf["clock"],
              "reprepared": [], "blocked": [], "unchanged": []}
    if row["status"] == "pending":
        try:
            _, current = _refresh(db, file, row["turn"])
            outcome = reconcile_copy(db, file, row, current)
        except ServiceError as exc:
            db.execute("""UPDATE evidence_copies SET reconcile_state='blocked', reconcile_reason=?,
                          reconciled_clock=? WHERE id=?""", (exc.code, shelf["clock"], row["id"]))
            outcome = {"copy": copy_id, "file": file["id"], "turn": row["turn"],
                       "verdict": "blocked", "reason": exc.code, "reprepare": False}
        report[_bucket(outcome)].append(outcome)
    else:
        report["unchanged"].append({"copy": copy_id, "file": file["id"], "turn": row["turn"],
                                    "verdict": "skipped", "status": row["status"], "reprepare": False})
    return report


def verify_copy(db, data):
    """Verify an issued dossier by its copy number against the persisted attestation.

    The historical issuance stays verifiable after an edition rotation; the
    response also reports how the live edition now reads for the same question.
    """
    releases.fields(data, ("file", "actor", "copy"))
    file, row = _copy(db, data)
    shelf = releases.head(db, file["shelf"])
    snapshot = json.loads(row["issuance"]) if row["issuance"] else None
    receipt = payload_hash({"copy": row["id"], "proof": row["proof"]})
    attestation = None
    if snapshot is not None:
        attestation = {name: snapshot.get(name) for name in (
            "copy", "status", "edition", "generation", "profile_epoch", "decision",
            "citations", "receipt", "proof", "issued_clock")}
    verified = (row["status"] == "issued" and snapshot is not None
                and snapshot.get("receipt") == receipt and snapshot.get("proof") == row["proof"])
    live = {"available": False}
    try:
        _, current = _refresh(db, file, row["turn"])
        live = {"available": True, "edition": current["edition"], "generation": current["generation"],
                "proof": current["proof"], "proof_matches": current["proof"] == row["proof"],
                "issuable": current["decision"]["issuable"], "state": current["decision"]["state"]}
    except ServiceError as exc:
        live = {"available": False, "code": exc.code, "message": str(exc)}
    issued_edition = (snapshot or {}).get("edition")
    return {"copy": row["id"], "file": file["id"], "turn": row["turn"], "status": row["status"],
            "verified": verified, "valid": verified,
            "receipt": (snapshot or {}).get("receipt", receipt),
            "issued_edition": issued_edition, "issued_generation": (snapshot or {}).get("generation"),
            "issued_clock": (snapshot or {}).get("issued_clock"),
            "current_edition": shelf["active"], "current_generation": shelf["generation"],
            "rotated": bool(issued_edition and issued_edition != shelf["active"]),
            "reconcile_state": row["reconcile_state"], "reconcile_reason": row["reconcile_reason"],
            "attestation": attestation, "current": live}


def withdraw(db, data):
    _, row = _copy(db, data)
    db.execute("UPDATE evidence_copies SET status='withdrawn' WHERE id=?", (row["id"],))
    return {"copy": row["id"], "status": "withdrawn", "changed": row["status"] != "withdrawn"}


def recent_turns(db, data):
    releases.fields(data, ("file", "actor"), ("limit",))
    file = own_file(db, data["file"], data["actor"])
    limit = releases.integer(data.get("limit", 12), 1, 20)
    rows = db.execute("SELECT turn,edition,epoch FROM saved_questions WHERE file=? ORDER BY turn DESC LIMIT ?",
                      (file["id"], limit)).fetchall()
    shelf = releases.head(db, file["shelf"])
    return {"file": file["id"], "current_edition": shelf["active"], "turns": [dict(row) for row in rows]}
