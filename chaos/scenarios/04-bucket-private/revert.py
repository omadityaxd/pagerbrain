from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.restore_storage()
