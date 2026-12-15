from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    # A deliberately wrong value for the lab's throwaway storage, not a real secret.
    faults.api_env(STORAGE_SECRET_ACCESS_KEY="rotated-4e2a6f80")  # noqa: S106
