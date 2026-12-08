"""Wire clock advances and scheduler ticks to timed edition cutovers.

The logical evidence clock is the only time scale used by scheduled rotations.
Advancing the clock (or invoking the tick action) atomically activates every
due edition and then asks the desk to decide the fate of unsigned dossiers.
"""
from . import desk, releases


def advance_clock(db, data):
    result = releases.advance(db, data)
    if result.get("rotations"):
        result["copy_reconciliation"] = desk.reconcile_pending(db, data["shelf"])
    else:
        result["copy_reconciliation"] = {"shelf": releases.key(data["shelf"]),
                                          "clock": result["clock"],
                                          "reprepared": [], "blocked": [], "unchanged": []}
    return result


def rotate(db, data):
    """Scheduler tick: activate due editions at the current clock and reconcile copies."""
    releases.fields(data, ("shelf",))
    shelf = releases.head(db, data["shelf"])
    rotations = releases.activate_due(db, shelf)
    reconciliation = desk.reconcile_pending(db, shelf["id"])
    return {"shelf": shelf["id"], "clock": shelf["clock"], "rotations": rotations,
            "activated": [item["edition"] for item in rotations if item.get("status") == "activated"],
            "failed": [item for item in rotations if item.get("status") == "failed"],
            "copy_reconciliation": reconciliation}
