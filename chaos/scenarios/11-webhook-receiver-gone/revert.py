from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.sql("delete from reelplane.webhook_endpoints where url like '%acme-video.invalid%'")
