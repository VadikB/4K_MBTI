"""Run from the root of af267cd7, using only the controlled Provider fixture."""

import argparse
import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--fixture", type=Path, required=True)
    args.add_argument("--output", type=Path, required=True)
    options = args.parse_args()
    sys.path.insert(0, str(Path.cwd()))
    spec = spec_from_file_location("p4k06_fixture_local", options.fixture)
    fixtures = module_from_spec(spec)
    spec.loader.exec_module(fixtures)

    rows = []
    for (number, name), reply in fixtures.RECONSTRUCTIONS.items():
        gateway = fixtures.MatrixGateway(number, reply)
        frozen = fixtures.snapshot(number, gateway, version="1.2")
        try:
            fixtures.generation.prepare(frozen, gateway)
        except ValueError as error:
            assert str(error) == "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID", (number, name, str(error))
        else:
            raise RuntimeError(f"Expected a pre-review failure in {number=} {name=}")
        (_, _, payload), = gateway.generation_calls
        assert not gateway.calls
        rows.append({"case_id": frozen["case"]["CaseID"], "version": frozen["case"]["Version"], "defect": name,
                     "finish_reason": "stop", "stage": "functional_materials", "generator_calls": 1,
                     "review_calls": 0, "error": "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID",
                     "declared_root": payload["requirements"]["required_top_level_fields_exact"],
                     "supplement_contract_requires_envelope": "candidate_as" in payload["situation_supplement_contract"]["instruction"]})
    gateway = fixtures.MatrixGateway(2, fixtures.correct_reply(2), fixtures.correct_reply(2))
    frozen = fixtures.snapshot(2, gateway, version="1.2")
    generated = fixtures.generation.generate(frozen, gateway)
    reviewed = fixtures.generation.test_candidate(frozen, generated, gateway)
    fixtures.generation.repair_candidate(frozen, generated, reviewed, gateway)
    formats = []
    for routing, _, payload in gateway.generation_calls:
        root = payload["requirements"]["required_top_level_fields_exact"]
        assert "Материалы" in root and "candidate_as" not in root
        assert "candidate_as" in payload["situation_supplement_contract"]["instruction"]
        formats.append({"stage": "repair" if ":repair:" in routing else "generation", "declared_root": root,
                        "supplement_contract_requires_envelope": True})
    options.output.write_text(json.dumps({"scope": "LOCAL_CONTROLLED_RECONSTRUCTIONS", "preparation_policy": "1.2",
                                         "checks": rows, "conflicting_requests_spec02": formats},
                                         ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
