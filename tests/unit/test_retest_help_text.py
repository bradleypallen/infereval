"""The ``infereval retest --help`` text, and the fact one option states.

Two option descriptions were wrong or missing. ``--append-to`` said the
baseline can be given with ``--baseline-from``; the command rejects the
two together, so the baseline is always the ``eta-0.json`` beside the
artifact. ``--strip-tex/--no-strip-tex`` had no description at all.
"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from infereval.cli.main import cli


def _help() -> str:
    result = CliRunner().invoke(cli, ["retest", "--help"])
    assert result.exit_code == 0
    return " ".join(result.output.split())


def test_strip_tex_option_has_a_description() -> None:
    flat = _help()
    assert (
        "--strip-tex / --no-strip-tex Strip $...$ TeX-math delimiters from "
        "bearer expressions at prompt time (auto mode only)."
    ) in flat


def test_append_to_help_promises_no_baseline_override() -> None:
    flat = _help()
    assert "override via `--baseline-from`" not in flat
    assert "the file of that name in the artifact's directory" in flat
    assert (
        "Mutually exclusive with `--baseline-from`, so the baseline location "
        "cannot be overridden"
    ) in flat


def test_append_to_and_baseline_from_are_rejected_together(tmp_path: Path) -> None:
    """What the ``--append-to`` description says: the pair is a usage
    error, raised before any file is read."""
    for name in ("bench.json", "eta-0.json", "multi.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    result = CliRunner().invoke(
        cli,
        [
            "retest", "--auto",
            "--benchmark", str(tmp_path / "bench.json"),
            "--provider", "openai", "--model", "m",
            "--baseline-from", str(tmp_path / "eta-0.json"),
            "--append-to", str(tmp_path / "multi.json"),
        ],
    )
    assert result.exit_code == 2
    assert "--baseline-from and --append-to are mutually exclusive" in result.output
