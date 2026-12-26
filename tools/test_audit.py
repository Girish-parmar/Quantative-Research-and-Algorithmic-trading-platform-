"""Each test plants one problem and checks that the audit finds it."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit as tool

SOURCE = Path(__file__).resolve().parent.parent
CORE = "backend/src/quantdesk/"


@pytest.fixture
def project(tmp_path):
    for name in [*tool.LOCKED, "README.md"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SOURCE / name, tmp_path / name)
    tasks = json.loads((SOURCE / "governance/tasks.json").read_text(encoding="utf-8"))["tasks"]
    write(tmp_path, "progress/status.json", json.dumps({t["id"]: {"status": "todo", "evidence": []} for t in tasks}))
    write(tmp_path, tool.LOCK_FILE, json.dumps(tool.Audit(tmp_path).fingerprints()))
    return tmp_path


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def set_status(root, **states):
    path = root / "progress/status.json"
    status = json.loads(path.read_text())
    for task, value in states.items():
        status[task] = value
    path.write_text(json.dumps(status))


def codes(root, seal=None):
    return {line.split(":")[0] for line in tool.Audit(root).run(seal)}


def test_clean_project_passes(project):
    assert codes(project, tool.Audit.seal(tool.Audit(project).fingerprints())) == set()


@pytest.mark.parametrize("name", tool.LOCKED)
def test_any_change_to_a_locked_file_is_found(project, name):
    path = project / name
    path.write_bytes(path.read_bytes() + b"\n ")
    assert "LOCK" in codes(project)


def test_missing_approval_and_wrong_seal(project):
    assert codes(project, "0" * 16) == {"SEAL"}
    (project / tool.LOCK_FILE).unlink()
    assert codes(project) == {"LOCK"}


def test_relocking_by_the_builder_is_caught_by_the_seal(project):
    seal = tool.Audit.seal(tool.Audit(project).fingerprints())
    write(project, "governance/RULES.md", "no rules")
    write(project, tool.LOCK_FILE, json.dumps(tool.Audit(project).fingerprints()))
    assert codes(project) == set()
    assert codes(project, seal) == {"SEAL"}


def test_lock_refuses_without_a_terminal(project, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert tool.main(["lock"], project) == 1


def test_unknown_file_is_found(project):
    write(project, CORE + "core/helpers2.py", "x = 1\n")
    assert codes(project) == {"STRUCTURE"}


@pytest.mark.parametrize("name,code,expected", [
    ("core/money.py", "import json\n", None),
    ("risk/service.py", "from quantdesk.core import money\n", None),
    ("risk/service.py", "from ..core.money import Money\n", None),
    ("risk/service.py", "from quantdesk.strategies import service\n", "BOUNDARY"),
    ("risk/rules/loss_rules.py", "from ...strategies import service\n", "BOUNDARY"),
    ("risk/service.py", "from quantdesk import strategies\n", "BOUNDARY"),
    ("core/bus.py", "from quantdesk.apps import wiring\n", "BOUNDARY"),
    ("strategies/service.py", "import alpaca.trading\n", "BOUNDARY"),
    ("brokers/adapters/alpaca.py", "import alpaca.trading\n", None),
    ("core/bus.py", "try:\n    x = 1\nexcept ValueError:\n    pass\n", "ERRORS"),
    ("core/bus.py", "try:\n    x = 1\nexcept:\n    raise\n", "ERRORS"),
    ("parameters/expressions.py", "eval('1')\n", "SECURITY"),
    ("risk/service.py", "import datetime\ndatetime.datetime.now()\n", "CLOCK"),
    ("core/clock.py", "import datetime\ndatetime.datetime.now()\n", None),
    ("core/bus.py", "def broken(:\n", "SYNTAX"),
])
def test_code_rules(project, name, code, expected):
    write(project, CORE + name, code)
    assert codes(project) == ({expected} if expected else set())


def test_skipped_unit_test_is_found(project):
    write(project, "backend/tests/unit/core/test_a.py", "import pytest\n@pytest.mark.skip\ndef test_a(): ...\n")
    assert codes(project) == {"TESTS"}


def test_done_needs_evidence_dependencies_and_files(project):
    set_status(project, T001={"status": "done", "evidence": []})
    assert codes(project) == {"TASK", "EVIDENCE", "MISSING"}


def test_task_commands(project):
    assert tool.main(["start", "T001"], project) == 1
    assert tool.main(["start", "T000"], project) == 0
    assert tool.main(["finish", "T000", "progress/evidence/T000.txt"], project) == 1
    write(project, "progress/evidence/T000.txt", "passed")
    assert tool.main(["finish", "T000", "progress/evidence/T000.txt"], project) == 0
    assert tool.main(["start", "T001"], project) == 0


def test_task_definitions_are_complete(project):
    audit = tool.Audit(project)
    assert {e["task"] for e in audit.structure["files"]} <= set(audit.tasks)
    assert all(t["done_when"] for t in audit.tasks.values())


def test_a_folder_named_data_is_still_checked(project):
    write(project, "backend/src/quantdesk/data/extra.py", "x = 1\n")
    assert codes(project) == {"STRUCTURE"}
    (project / "backend/src/quantdesk/data/extra.py").unlink()
    write(project, "data/bars.parquet", "x")
    write(project, "frontend/src/features/data/Page.tsx", "export {}")
    assert codes(project) == set()
