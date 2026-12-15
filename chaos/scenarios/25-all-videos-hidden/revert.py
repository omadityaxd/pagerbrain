from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.sql("update reelplane.videos set hidden_at = null")
