"""A crash: the worker dies mid-job with SIGKILL (what an OOM kill or a host loss looks like)."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.upload(title="evening upload")  # so the worker is busy when it dies
    faults.kill("worker")
