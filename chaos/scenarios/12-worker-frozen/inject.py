from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.upload(title="evening upload")
    faults.pause("worker")
