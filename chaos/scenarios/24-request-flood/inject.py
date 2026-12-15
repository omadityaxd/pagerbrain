from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.flood_feed(per_second=5)
