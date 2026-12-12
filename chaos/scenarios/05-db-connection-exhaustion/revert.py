from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.end_sessions("analytics-export")
