from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    faults.sql(
        "insert into reelplane.webhook_endpoints (project_id, url, secret)"
        " select id, 'https://hooks.acme-video.invalid/reelplane', 'lab-only'"
        " from reelplane.projects"
    )
