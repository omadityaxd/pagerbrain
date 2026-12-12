"""A deliberate stop: `docker stop` (SIGTERM) while the worker is busy, as an operator would."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.upload(title="evening upload")  # so the worker has a job to finish or release
    faults.stop("worker")
