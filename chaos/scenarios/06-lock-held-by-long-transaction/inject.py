"""A backfill script opens a transaction, touches the heartbeat row, and never commits."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.hold_transaction(
        "backfill-script",
        "update reelplane.maintenance set last_run_at = last_run_at where task = 'worker:seen';",
    )
