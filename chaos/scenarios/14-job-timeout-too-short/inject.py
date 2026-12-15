from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.worker_env(WORKER_JOB_TIMEOUT="500ms")
