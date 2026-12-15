from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.hold_transaction(
        "schema-migration", "lock table reelplane.videos in access exclusive mode;"
    )
