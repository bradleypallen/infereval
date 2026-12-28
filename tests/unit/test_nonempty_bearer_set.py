"""The bearer set ``B`` is non-empty.

The formal specification (§1) takes ``B`` to be a non-empty set of
bearers. Nothing enforced that: ``DerivedFrame.from_endorsements({},
{})`` succeeded, and the benchmark model and its JSON schema accepted
``bearers: {}``. These tests pin the enforcement in all three places,
and the property non-emptiness buys — ``⟨B, B⟩ ∈ I_M`` by clause (i).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import MappingProxyType

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from infereval.benchmark import Benchmark
from infereval.frame import DerivedFrame
from infereval.schemas import benchmark_schema
from infereval.types import Bearer, Implication, Verdict

REPO_ROOT = Path(__file__).resolve().parents[2]
STOP_SIGN_PATH = REPO_ROOT / "examples" / "stop_sign" / "benchmark.json"


def _bearer(bid: str) -> Bearer:
    return Bearer(id=bid, expression=bid)


def _minimal_benchmark() -> dict:
    return {
        "schema_version": "1.0",
        "id": "nonempty-test",
        "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
        "analysts": [{"id": "a"}],
        "items": [
            {
                "id": "i1",
                "premises": ["p"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good"],
            },
        ],
    }


# ---- DerivedFrame ---------------------------------------------------------


class TestDerivedFrameRequiresABearer:
    def test_from_endorsements_rejects_empty(self) -> None:
        with pytest.raises(ValueError, match="must be non-empty"):
            DerivedFrame.from_endorsements({}, {})

    def test_direct_construction_rejects_empty(self) -> None:
        """``from_endorsements`` is the documented constructor, but the
        dataclass can be built directly; that path is closed too."""
        with pytest.raises(ValueError, match="must be non-empty"):
            DerivedFrame(
                bearers=MappingProxyType({}), endorsements=MappingProxyType({})
            )

    def test_empty_check_comes_before_the_unknown_bearer_check(self) -> None:
        """With no bearers, every referenced id is 'unknown'. The error
        should name the real problem — the empty set."""
        imp = Implication.of(["p"], ["q"])
        with pytest.raises(ValueError, match="must be non-empty"):
            DerivedFrame.from_endorsements({}, {imp: Verdict.GOOD})

    def test_one_bearer_is_enough(self) -> None:
        frame = DerivedFrame.from_endorsements({"a": _bearer("a")}, {})
        assert set(frame.bearers) == {"a"}
        assert frame.queried_implications() == frozenset()

    @pytest.mark.parametrize("ids", ["a", "ab", "abcde"])
    def test_b_b_is_in_the_frame(self, ids: str) -> None:
        """``⟨B, B⟩ ∈ I``, the second condition the formal specification
        (§1) places on a frame: met by clause (i) exactly because ``B``
        has at least one bearer, with no endorsement recorded at all."""
        frame = DerivedFrame.from_endorsements({b: _bearer(b) for b in ids}, {})
        assert frame.contains(Implication.of(list(ids), list(ids)))

    def test_empty_empty_still_excluded(self) -> None:
        """The first condition, ``⟨∅, ∅⟩ ∉ I``, holds by stipulation."""
        frame = DerivedFrame.from_endorsements({"a": _bearer("a")}, {})
        assert not frame.contains(Implication.of([], []))


# ---- Benchmark model ------------------------------------------------------


class TestBenchmarkRequiresABearer:
    def test_empty_bearers_rejected(self) -> None:
        data = _minimal_benchmark()
        data["bearers"] = {}
        data["items"] = []
        with pytest.raises(ValidationError) as excinfo:
            Benchmark.model_validate(data)
        errors = excinfo.value.errors()
        assert any(e["loc"] == ("bearers",) and e["type"] == "too_short" for e in errors)

    def test_missing_bearers_still_rejected(self) -> None:
        data = _minimal_benchmark()
        del data["bearers"]
        with pytest.raises(ValidationError):
            Benchmark.model_validate(data)

    def test_nonempty_bearers_accepted(self) -> None:
        bench = Benchmark.model_validate(_minimal_benchmark())
        assert set(bench.bearers) == {"p", "q"}

    def test_loads_rejects_empty_bearers(self) -> None:
        data = _minimal_benchmark()
        data["bearers"] = {}
        data["items"] = []
        with pytest.raises(ValidationError):
            Benchmark.loads(json.dumps(data))

    def test_runtime_bearers_build_a_frame(self) -> None:
        """A benchmark that validates always yields a bearer set a
        ``DerivedFrame`` accepts."""
        bench = Benchmark.model_validate(_minimal_benchmark())
        frame = DerivedFrame.from_endorsements(bench.runtime_bearers(), {})
        assert set(frame.bearers) == set(bench.bearers)


# ---- JSON schema ----------------------------------------------------------


class TestSchemaRequiresABearer:
    def test_schema_declares_min_properties(self) -> None:
        assert benchmark_schema()["properties"]["bearers"]["minProperties"] == 1

    def test_committed_schema_declares_min_properties(self) -> None:
        committed = json.loads(
            (
                REPO_ROOT / "src" / "infereval" / "schemas" / "benchmark.schema.json"
            ).read_text(encoding="utf-8")
        )
        assert committed["properties"]["bearers"]["minProperties"] == 1

    def test_jsonschema_rejects_empty_bearers(self) -> None:
        validator = Draft202012Validator(benchmark_schema())
        data = _minimal_benchmark()
        assert not list(validator.iter_errors(data))

        data = copy.deepcopy(data)
        data["bearers"] = {}
        data["items"] = []
        errors = list(validator.iter_errors(data))
        assert any(
            list(e.absolute_path) == ["bearers"] and e.validator == "minProperties"
            for e in errors
        )


# ---- Nothing bundled is affected ------------------------------------------


def _bundled_benchmark_paths() -> list[Path]:
    paths = []
    for root in ("examples", "experiments", "tests/fixtures", "docs"):
        for path in sorted((REPO_ROOT / root).rglob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(data, dict) and "bearers" in data and "items" in data:
                paths.append(path)
    return paths


def test_stop_sign_example_is_found() -> None:
    """Guards the scan below against silently matching nothing."""
    assert STOP_SIGN_PATH in _bundled_benchmark_paths()


@pytest.mark.parametrize(
    "path", _bundled_benchmark_paths(), ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_bundled_benchmarks_still_load(path: Path) -> None:
    """Every benchmark-shaped JSON file shipped in the repo already has
    a non-empty bearer set: it validates against the tightened schema,
    loads, and gives a bearer set a ``DerivedFrame`` accepts."""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["bearers"], f"{path} has an empty bearer set"
    assert not list(Draft202012Validator(benchmark_schema()).iter_errors(data))
    bench = Benchmark.load(path)
    frame = DerivedFrame.from_endorsements(bench.runtime_bearers(), {})
    assert set(frame.bearers) == set(data["bearers"])
