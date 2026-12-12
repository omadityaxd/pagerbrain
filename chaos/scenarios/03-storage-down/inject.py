"""Storage goes down: the object store's container is stopped."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.stop("storage")
