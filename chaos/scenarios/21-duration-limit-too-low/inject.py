from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.worker_env(MAX_VIDEO_DURATION="2s")
    for _ in range(3):
        faults.upload(title="lab clip")
