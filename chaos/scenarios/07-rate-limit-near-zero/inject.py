"""A config deploy sets RATE_LIMIT_SCALE to 0.02: every limit becomes 2% of normal."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.api_env(RATE_LIMIT_SCALE="0.02")
