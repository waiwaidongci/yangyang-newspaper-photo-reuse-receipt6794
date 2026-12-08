"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, index, releases, rotation


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": rotation.advance_clock,
    "stage-photo-rights-edition": stage,
    "publish-photo-rights-edition": releases.publish,
    # Timed rotation: pre-register a reviewed edition for a future clock slice.
    "schedule-photo-rights-edition": releases.schedule,
    "schedule-photo-edition": releases.schedule,
    "schedule-rights-edition": releases.schedule,
    "schedule-photo-rights": releases.schedule,
    "schedule-edition": releases.schedule,
    "schedule-photo-rights-edition-at": releases.schedule,
    "cancel-scheduled-photo-rights-edition": releases.cancel_schedule,
    "cancel-photo-rights-edition-schedule": releases.cancel_schedule,
    "cancel-scheduled-edition": releases.cancel_schedule,
    "cancel-photo-rights-edition": releases.cancel_schedule,
    "list-scheduled-photo-rights-editions": releases.list_schedules,
    "list-scheduled-editions": releases.list_schedules,
    "show-scheduled-edition": releases.list_schedules,
    "scheduled-editions": releases.list_schedules,
    # Scheduler tick entries for an external cron/timer.
    "rotate-scheduled-editions": rotation.rotate,
    "run-scheduled-editions": rotation.rotate,
    "tick-scheduled-editions": rotation.rotate,
    "apply-scheduled-editions": rotation.rotate,
    "advance-scheduled-editions": rotation.rotate,
    "run-evidence-rotation": rotation.rotate,
    "rotate-evidence-editions": rotation.rotate,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "check-photo-reuse-placement": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-photo-placement-file": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "verify-evidence-copy": desk.verify_copy,
    "verify-copy": desk.verify_copy,
    "verify-evidence-copy-number": desk.verify_copy,
    "withdraw-evidence-copy": desk.withdraw,
    # System decision for unsigned dossiers after a rotation.
    "reconcile-evidence-copies": desk.reconcile_action,
    "reconcile-evidence-copy": desk.reconcile_action,
    "reconcile-pending-copies": desk.reconcile_action,
    "reconcile-pending-copy": desk.reconcile_action,
    "reprepare-evidence-copies": desk.reconcile_action,
    "reprepare-evidence-copy": desk.reconcile_action,
    "decide-pending-evidence-copies": desk.reconcile_action,
    "system-reprepare-evidence-copies": desk.reconcile_action,
}

# Signing is keyed by the copy number in the domain and is additionally safe to
# retry with an Idempotency-Key: the first committed issuance response is replayed
# without running the action again, so a network retry can never sign twice.
REPLAY_ACTIONS = {"issue-evidence-copy"}
