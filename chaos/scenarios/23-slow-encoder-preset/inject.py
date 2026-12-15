from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.worker_env(FFMPEG_PRESET="veryslow")
