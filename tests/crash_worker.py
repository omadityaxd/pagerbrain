"""Run as a separate process: starts an investigation on the Postgres checkpointer and dies
hard (os._exit, no cleanup, like a kill -9) during the first tool call of the evidence loop."""

from __future__ import annotations

import os
import sys
from typing import ClassVar

from pagerbrain.agent.graph import Deps
from pagerbrain.agent.run import Investigator
from pagerbrain.agent.schemas import Alert
from pagerbrain.agent.store import open_agent_database
from pagerbrain.tools.base import Tool
from tests.agent_fakes import FakeDocs, FakeHealth, QueryArgs, ScriptedModel, happy_script


class DyingLogs(Tool[QueryArgs]):
    name: ClassVar[str] = "logs"
    description: ClassVar[str] = "Dies."
    args_model = QueryArgs

    def run(self, args: QueryArgs) -> str:
        os._exit(17)


def main(url: str, thread_id: str) -> None:
    with open_agent_database(url) as db:
        deps = Deps(
            model=ScriptedModel(happy_script()),
            tools=[FakeHealth(), FakeDocs(), DyingLogs()],
            daily=db.daily,
        )
        Investigator(deps, db.checkpointer).start(Alert(title="Videos stuck"), thread_id)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
