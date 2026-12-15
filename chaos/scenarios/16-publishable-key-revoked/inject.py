from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.sql("update reelplane.api_keys set revoked_at = now() where kind = 'publishable'")
