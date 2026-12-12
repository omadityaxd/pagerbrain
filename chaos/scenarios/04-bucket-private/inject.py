"""The bucket loses its public-read policy: every playlist answers 403."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.delete_bucket_policy()
