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
