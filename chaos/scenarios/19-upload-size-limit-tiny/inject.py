from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.api_env(UPLOAD_MAX_BYTES="20000")
