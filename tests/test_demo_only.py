"""Hosting the demo for other people: demo-only mode and the files a host needs.

A hosted copy has no API key, and must never be able to spend one. These tests prove the
real model is only offered when a key is configured, never when a copy is marked demo-only,
and that a whole run (including compiling rules) works without ever creating a model client."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "app.py")
DEMO = "Demo (canned response)"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")
    monkeypatch.setenv("PLANNER_ENV_FILE", "/nonexistent")  # never pick up a real .env
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("PLANNER_DEMO_ONLY", raising=False)


def start() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def captions(at: AppTest) -> str:
    return "\n".join(c.value for c in at.caption)


# ---- when the real model is offered ----------------------------------------------


def test_without_a_key_only_the_demo_is_offered_and_it_says_how_to_turn_real_on():
    at = start()
    assert list(at.radio(key="mode").options) == [DEMO]
    assert "Real model is off" in captions(at) and "ANTHROPIC_API_KEY" in captions(at)


def test_with_a_key_both_are_offered(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    assert list(start().radio(key="mode").options) == [DEMO, "Real model"]


def test_demo_only_wins_even_when_a_key_is_present(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("PLANNER_DEMO_ONLY", "1")
    at = start()
    assert list(at.radio(key="mode").options) == [DEMO]
    assert "Demo only" in captions(at)


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes"])
def test_the_demo_only_switch_accepts_the_usual_spellings(monkeypatch, value):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("PLANNER_DEMO_ONLY", value)
    assert list(start().radio(key="mode").options) == [DEMO]


# ---- a hosted copy can never reach a model ---------------------------------------


def test_a_full_demo_run_never_creates_a_model_client(monkeypatch):
    import planner.model

    def forbidden(*args, **kwargs):
        raise AssertionError("a demo-only copy tried to create a real model client")

    monkeypatch.setenv("PLANNER_DEMO_ONLY", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setattr(planner.model, "AnthropicClient", forbidden)
    at = start()
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    goal = at.radio(key="choice_goal_metric")
    goal.set_value(goal.options[0]).run()
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    assert any("| Publisher |" in m.value for m in at.markdown)


def test_the_rules_screen_works_in_demo_only_without_a_client_and_offers_no_upload(monkeypatch):
    import planner.model

    monkeypatch.setenv("PLANNER_DEMO_ONLY", "1")
    monkeypatch.setattr(planner.model, "AnthropicClient",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model in demo-only")))
    at = start()
    at.button(key="open_rules").click().run()
    at.button(key="compile_rules").click().run()
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    assert len(at.checkbox) > 0 and not at.get("file_uploader")  # rules to review; nothing to upload


# ---- the env file override ---------------------------------------------------------


def test_the_env_file_override_loads_from_the_named_file_or_nothing(tmp_path, monkeypatch):
    from planner.config import load_env

    monkeypatch.delenv("SOME_TEST_KEY", raising=False)
    env = tmp_path / "custom.env"
    env.write_text("SOME_TEST_KEY=value\n")
    monkeypatch.setenv("PLANNER_ENV_FILE", str(env))
    assert load_env() == ["SOME_TEST_KEY"]
    monkeypatch.delenv("SOME_TEST_KEY", raising=False)
    monkeypatch.setenv("PLANNER_ENV_FILE", str(tmp_path / "missing.env"))
    assert load_env() == []


# ---- the files a host needs ------------------------------------------------------------


def names(lines) -> set[str]:
    return {re.split(r"[<>=!~\[ ]", l.strip(), maxsplit=1)[0].lower() for l in lines if l.strip() and not l.startswith("#")}


def test_requirements_cover_the_projects_dependencies():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    needed = names(project["dependencies"]) | names(
        d for d in project["optional-dependencies"]["ui"] if not d.startswith("watchdog"))
    listed = names((ROOT / "requirements.txt").read_text().splitlines())
    assert needed <= listed, needed - listed


def test_the_launcher_makes_src_importable_for_hosts_that_do_not_pip_install_the_package():
    source = (ROOT / "app.py").read_text()
    assert "sys.path" in source and '"src"' in source


def test_the_devcontainer_runs_demo_only_and_forwards_the_port():
    config = json.loads((ROOT / ".devcontainer" / "devcontainer.json").read_text())
    assert config["containerEnv"]["PLANNER_DEMO_ONLY"] == "1"
    assert 8501 in config["forwardPorts"]
    assert "requirements.txt" in config["postCreateCommand"]
    # a command-line address overrides the localhost-only config file, so the forwarded port works
    assert "--server.address 0.0.0.0" in config["postAttachCommand"]


def test_the_local_config_still_binds_to_localhost():
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())
    assert config["server"]["address"] in ("localhost", "127.0.0.1")


def test_no_secret_or_env_file_is_part_of_the_hosting_files():
    for path in (ROOT / "requirements.txt", ROOT / ".devcontainer" / "devcontainer.json"):
        text = path.read_text()
        assert "sk-ant" not in text and "API_KEY=" not in text
