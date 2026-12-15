from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.worker_env(STORAGE_BUCKET="reelplane-media")
