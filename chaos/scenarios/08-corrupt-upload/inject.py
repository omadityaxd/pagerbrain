"""A user uploads files that are not videos (labelled video/mp4)."""

from pagerbrain.lab.faults import Faults


def run(faults: Faults) -> None:
    for i in range(3):
        faults.upload(title=f"holiday clip {i + 1}", file=faults.corrupt_file(f"broken-{i}.mp4"))
