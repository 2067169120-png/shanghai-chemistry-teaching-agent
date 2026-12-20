from __future__ import annotations
import importlib.util
import hashlib
import json
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location("package_resources_under_test", ROOT / "runtime/deeptutor_shchem/package_resources.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _trial():
    target = ROOT / "runtime/deeptutor_shchem/verify_packaged_trial.py"
    trial_spec = importlib.util.spec_from_file_location("trial_verifier", target)
    trial = importlib.util.module_from_spec(trial_spec)
    trial_spec.loader.exec_module(trial)
    return trial


def test_local_trial_identifies_source_without_a_fake_ci_run(tmp_path):
    from integrations.deeptutor_shchem_v1.desktop_version import DESKTOP_VERSION

    trial = _trial()
    destination, sha, run = trial.verification_context(tmp_path, {"SHCHEM_SOURCE_SHA": "f" * 40})
    assert destination == tmp_path.resolve() and sha == "f" * 40 and run is None
    name, meta = trial.build_metadata(DESKTOP_VERSION, sha, run)
    assert name == f"ShanghaiChem-{DESKTOP_VERSION}-local-{sha[:12]}-Windows-x64"
    assert meta == {"version": DESKTOP_VERSION, "source_commit": sha, "workflow_run": None, "trial": True}
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match="output-root"):
        trial.verification_context(None, {"SHCHEM_SOURCE_SHA": sha})


def test_ci_trial_uses_application_version_and_explicit_source_revision():
    from integrations.deeptutor_shchem_v1.desktop_version import DESKTOP_VERSION

    trial = _trial()
    source = "b" * 40
    env = {"GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "100", "SHCHEM_SOURCE_SHA": source}
    root, sha, run = trial.verification_context(None, env)
    assert root == ROOT and sha == source and run == "100"
    name, meta = trial.build_metadata(DESKTOP_VERSION, sha, run)
    assert name == f"ShanghaiChem-{DESKTOP_VERSION}-Windows-x64"
    assert meta["source_commit"] == source and meta["workflow_run"] == run
    with pytest.raises(ValueError, match="commit"):
        trial.verification_context(ROOT, {"GITHUB_SHA": "not-a-commit"})


def test_source_stamp_prevents_relabelling_a_stale_or_changed_executable(tmp_path):
    trial = _trial()
    executable = tmp_path / (trial.APP + ".exe")
    executable.write_bytes(b"synthetic Windows bundle")
    receipt = tmp_path / "_internal/workbench-source.json"
    receipt.parent.mkdir()
    commit = "1" * 40
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="provenance"):
        trial._verify_build(tmp_path, commit)
    receipt.write_text(json.dumps({"source_commit": commit, "executable_sha256": digest}), encoding="ascii")
    assert trial._verify_build(tmp_path, commit) == digest
    with pytest.raises(ValueError, match="revision"):
        trial._verify_build(tmp_path, "2" * 40)
    executable.write_bytes(b"different bundle")
    with pytest.raises(ValueError, match="SHA-256"):
        trial._verify_build(tmp_path, commit)


@pytest.mark.parametrize("invalid", [
    {"source_commit": "2" * 40}, {"frozen": False}, {"version": "9.9.9"},
    {"checks": {"gate": False}}, {"uncaught_errors": ["exception"]}, {"network_requests": 1},
    {"screenshots": []}, {"screenshots": [{"file": "../outside.png", "sha256": "f" * 64}]},
])
def test_child_report_must_match_the_exercised_bundle_and_files(tmp_path, invalid):
    trial = _trial()
    image = tmp_path / "screen.png"
    image.write_bytes(b"synthetic screenshot bytes")
    _, build = trial.build_metadata("1.2.3", "1" * 40, None)
    report = dict(build, frozen=True, checks={"gate": True}, network_requests=0, uncaught_errors=[],
                  screenshots=[{"file": image.name, "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}])
    trial._verify_report(tmp_path, report, build)
    with pytest.raises(ValueError):
        trial._verify_report(tmp_path, {**report, **invalid}, build)
    image.write_bytes(b"stale evidence")
    with pytest.raises(ValueError, match="screenshot"):
        trial._verify_report(tmp_path, report, build)


def test_paper_report_rejects_clipped_repeated_and_missing_pages(tmp_path):
    from PIL import Image
    from copy import deepcopy

    trial = _trial()
    report = {
        "paper_numbering": {"actual_pdf_pages": {"student": 2, "teacher": 1},
                            "full_pdf_pages": {"student": [], "teacher": []}},
        "screenshots": [],
    }
    pages = report["paper_numbering"]["full_pdf_pages"]
    for role, count in report["paper_numbering"]["actual_pdf_pages"].items():
        for i in range(count):
            name = f"paper-renumbered-{role}" + (f"-{i+1}" if i else "") + ".png"
            file = tmp_path / name
            Image.new("L", (1489, 2105), 255 - i).save(file)
            record = {"file": name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
            pages[role].append(record)
            report["screenshots"].append(record)
    trial._verify_paper_pages(tmp_path, report)
    duplicate = deepcopy(report)
    duplicate["paper_numbering"]["full_pdf_pages"]["student"][1] = pages["student"][0]
    with pytest.raises(ValueError, match="Unbound"):
        trial._verify_paper_pages(tmp_path, duplicate)
    omitted = deepcopy(report)
    omitted["paper_numbering"]["full_pdf_pages"]["teacher"].clear()
    with pytest.raises(ValueError, match="Missing"):
        trial._verify_paper_pages(tmp_path, omitted)
    record = pages["teacher"][0]
    file = tmp_path / record["file"]
    Image.new("L", (533, 533), 255).save(file)
    record["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="Incomplete A4"):
        trial._verify_paper_pages(tmp_path, report)


def test_declared_resources_exist_and_include_icons_schemas_and_runtime_hash_source():
    result = module.inventory()
    names = [row["path"] for row in result["files"]]
    assert len(names) == len(set(names))
    assert any(name.endswith("paper_format_contract_v1.schema.json") for name in names)
    assert any(name.endswith("down.svg") for name in names)
    assert "integrations/deeptutor_shchem_v1/desktop_local_pagination.py" in names
    assert all(len(row["sha256"]) == 64 and row["size"] > 0 for row in result["files"])
    assert all(not name.startswith(("sh-chem-db/", "runtime/private", "C:/")) for name in names)
    assert not any(name.endswith((".ttf", ".ttc", ".otf", ".docx", ".pdf")) for name in names)


def test_arguments_are_structured_not_a_shell_command():
    args = module.pyinstaller_arguments()
    assert len(args) % 2 == 0
    assert set(args[::2]) == {"--add-data"}
    assert all(":" in value for value in args[1::2])


@pytest.mark.parametrize("entry", ["../private.txt", "C:/private.txt", "/private.txt", "integrations/../private.txt", "integrations\\private.txt", "private/key.json"])
def test_manifest_rejects_non_resource_paths(tmp_path, entry):
    manifest = tmp_path / "list.json"
    manifest.write_text(json.dumps({"schema_version": "shchem.desktop-resources.v1", "files": [entry]}))
    with pytest.raises(ValueError):
        module.resource_files(tmp_path, manifest)


def test_missing_resource_fails_before_packaging(tmp_path):
    manifest = tmp_path / "list.json"
    manifest.write_text(json.dumps({"schema_version": "shchem.desktop-resources.v1", "files": ["integrations/missing.svg"]}))
    with pytest.raises(ValueError, match="missing"):
        module.resource_files(tmp_path, manifest)


def test_unlisted_teacher_file_is_not_collected(tmp_path):
    target = tmp_path / "integrations/icon.svg"
    target.parent.mkdir()
    target.write_text("<svg/>")
    (target.parent / "teacher-original.pdf").write_bytes(b"not-a-shipping-resource")
    manifest = tmp_path / "list.json"
    manifest.write_text(json.dumps({"schema_version": "shchem.desktop-resources.v1", "files": ["integrations/icon.svg"]}))
    assert len(module.resource_files(tmp_path, manifest)) == 1


def test_symlink_cannot_import_outside_file(tmp_path):
    outside = tmp_path / "outside.svg"
    outside.write_text("not-a-shipping-resource")
    root = tmp_path / "root"
    target = root / "integrations/icon.svg"
    target.parent.mkdir(parents=True)
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks unavailable in this environment")
    manifest = root / "list.json"
    manifest.write_text(json.dumps({"schema_version": "shchem.desktop-resources.v1", "files": ["integrations/icon.svg"]}))
    with pytest.raises(ValueError, match="outside"):
        module.resource_files(root, manifest)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_junction_cannot_redirect_a_declared_resource(tmp_path):
    import _winapi

    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    source = outside / "icon.svg"
    source.write_text("<svg/>", encoding="utf-8")
    link = root / "integrations/icons"
    link.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(outside), str(link))
    manifest = root / "list.json"
    manifest.write_text(json.dumps({
        "schema_version": "shchem.desktop-resources.v1", "files": ["integrations/icons/icon.svg"],
    }), encoding="utf-8")
    try:
        assert link.is_junction() and (link / "icon.svg").samefile(source)
        with pytest.raises(ValueError, match="outside"):
            module.resource_files(root, manifest)
    finally:
        link.rmdir()
    assert source.read_text(encoding="utf-8") == "<svg/>"
