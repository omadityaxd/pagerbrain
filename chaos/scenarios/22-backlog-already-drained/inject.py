from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    for _ in range(5):
        faults.upload(title="lab clip")
