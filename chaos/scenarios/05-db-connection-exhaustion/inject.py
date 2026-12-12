"""Another client (an analytics export) opens sessions until no connection slot is left."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.hold_sessions("analytics-export", 46, "select pg_sleep(86400)")
