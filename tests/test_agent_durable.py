"""Durability on Postgres: a killed process's investigation resumes in a new process."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from pagerbrain.agent.graph import Deps
from pagerbrain.agent.run import Investigator
from pagerbrain.agent.schemas import Alert
from pagerbrain.agent.store import checkpoint_tables, open_agent_database
from tests.agent_fakes import ScriptedModel, decide_conclude, happy_script, tools

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent


def test_a_killed_investigation_resumes_in_a_new_process(agent_db_url: str) -> None:
    died = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "tests.crash_worker", agent_db_url, "inv-1"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert died.returncode == 17, died.stderr[-2000:]

    script = happy_script()
    script["decide"] = [decide_conclude()]
    model = ScriptedModel(script)
    with open_agent_database(agent_db_url) as db:
        investigator = Investigator(
            Deps(model=model, tools=tools(), daily=db.daily), db.checkpointer
        )
        before = investigator.state("inv-1")
        outcome = investigator.resume("inv-1")

    # Checkpointed before the kill: triage, hypotheses, the first decision and its evidence.
    assert [e["id"] for e in before["evidence"]] == ["E1", "E2"]
    assert before["pending"] is not None and before["pending"]["tool"] == "logs"
    # The new process only does what was left.
    assert model.purposes() == ["decide", "verify", "verify_judge", "report"]
    assert [e["id"] for e in outcome.evidence] == ["E1", "E2", "E3", "E4"]
    assert outcome.report.verdict == "root_cause"


def test_tables_live_in_the_pagerbrain_schema(agent_db_url: str) -> None:
    with open_agent_database(agent_db_url):
        pass

    tables = checkpoint_tables(agent_db_url)

    assert {"checkpoints", "checkpoint_writes", "llm_usage"} <= set(tables)
    with psycopg.connect(agent_db_url) as conn:
        public = conn.execute(
            "select count(*) from pg_tables where schemaname = 'public'"
        ).fetchone()
    assert public == (0,)


def test_the_daily_token_count_is_shared_and_persistent(agent_db_url: str) -> None:
    with open_agent_database(agent_db_url) as db:
        assert db.daily.used_today() == 0
        db.daily.add(1200)
        db.daily.add(300)
    with open_agent_database(agent_db_url) as db:
        assert db.daily.used_today() == 1500


def test_an_investigation_on_postgres_records_its_tokens(agent_db_url: str) -> None:
    with open_agent_database(agent_db_url) as db:
        deps = Deps(model=ScriptedModel(happy_script()), tools=tools(), daily=db.daily)
        Investigator(deps, db.checkpointer).start(Alert(title="Videos stuck"), "inv-2")
        assert db.daily.used_today() == 7 * 1100
