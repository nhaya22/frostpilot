"""CLI entry point: robust argv handling and a clear message when no API key is configured."""
import sys

from frostpilot.main import cli


def test_scenarios_command(capsys):
    assert cli(["scenarios"]) == 0
    assert "freezing_normal" in capsys.readouterr().out


def test_launcher_path_is_ignored(monkeypatch, capsys):
    # Windows console-script launchers can repeat their own path when the install path contains spaces
    exe = r"C:\Some Folder\.venv\Scripts\frostpilot.exe"
    monkeypatch.setattr(sys, "argv", [exe, exe, "scenarios"])
    assert cli() == 0


def test_llm_run_without_key_fails_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("ADAPTION_API_KEY", raising=False)
    assert cli(["run", "--policy", "llm", "--quiet"]) == 2
    assert "--policy deterministic" in capsys.readouterr().err


def test_history_commands(tmp_path, monkeypatch, capsys):
    import dataclasses
    import frostpilot.main as main
    from frostpilot.config import get_settings
    cfg = dataclasses.replace(get_settings(), db_path=tmp_path / "c.db", trace_dir=tmp_path / "tr",
                              sim_time_scale=400.0, weather_source="scenario")
    monkeypatch.setattr(main, "get_settings", lambda: cfg)
    assert cli(["missions"]) == 0 and "no missions" in capsys.readouterr().out
    assert cli(["run", "--scenario", "freezing_normal", "--policy", "deterministic", "--quiet"]) == 0
    capsys.readouterr()
    assert cli(["missions"]) == 0 and "freezing_normal" in capsys.readouterr().out
    assert cli(["show"]) == 0 and "rover" in capsys.readouterr().out
    out = tmp_path / "r.md"
    assert cli(["report", "--out", str(out)]) == 0 and "## Roads inspected" in out.read_text(encoding="utf-8")
    assert cli(["work-orders", "--csv"]) == 0 and "friction_band" in capsys.readouterr().out
    assert cli(["kpis"]) == 0 and '"verified_hazard"' in capsys.readouterr().out
