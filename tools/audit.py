#!/usr/bin/env python3
"""Checks that the project still matches its approved structure, tasks and rules.

Uses only the Python standard library (3.11 or newer). Commands:

  check [--seal SEAL]   run every check; exit code 1 if anything fails
  next                  show tasks that can start now
  start TASK            mark a task as in progress
  finish TASK FILE...   mark a task done, with evidence files
  lock                  OWNER ONLY: approve the locked files as they are now
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import subprocess
import sys
from pathlib import Path

LOCKED = [
    "governance/structure.json", "governance/tasks.json", "governance/RULES.md", "governance/AUDIT.md",
    "tools/audit.py", "tools/test_audit.py", "docs/BUILD_PROMPT.md", "docs/STRUCTURE.md", "docs/TASKS.md",
    "docs/LOW_LEVEL_DESIGN.md", "docs/ANALYTICS_SPEC.md", "docs/ERRORS_AND_IMPROVEMENT.md", "docs/TEST_PLAN.md",
    "config/risk_limits.toml", "config/gates.toml", "CLAUDE.md", ".claude/settings.json", ".github/workflows/ci.yml",
]
LOCK_FILE = "governance/lock.json"
STATUSES = {"todo", "doing", "done", "blocked"}
PHRASE = "I APPROVE THIS STRUCTURE"
BROKER_SDKS = {"alpaca", "ib_async", "ibapi", "ib_insync"}
IGNORED_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
                "dist", ".hypothesis", "test-results", "playwright-report"}


class Audit:
    def __init__(self, root: Path):
        self.root = root
        self.failures: list[str] = []
        self.structure = self._json("governance/structure.json")
        self.tasks = {t["id"]: t for t in self._json("governance/tasks.json")["tasks"]}
        self.status = self._json("progress/status.json")

    def _json(self, name: str):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def fail(self, code: str, message: str) -> None:
        self.failures.append(f"{code}: {message}")

    # ---- lock ----------------------------------------------------------
    def fingerprints(self) -> dict[str, str]:
        out = {}
        for name in LOCKED:
            path = self.root / name
            data = path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else b"<missing>"
            out[name] = hashlib.sha256(data).hexdigest()
        return out

    @staticmethod
    def seal(prints: dict[str, str]) -> str:
        return hashlib.sha256(json.dumps(prints, sort_keys=True).encode()).hexdigest()[:16]

    def check_lock(self, expected_seal: str | None) -> None:
        path = self.root / LOCK_FILE
        if not path.is_file():
            self.fail("LOCK", "no approval yet; the owner must run: python tools/audit.py lock")
            return
        approved = json.loads(path.read_text(encoding="utf-8"))
        now = self.fingerprints()
        for name in LOCKED:
            if approved.get(name) != now[name]:
                self.fail("LOCK", f"{name} changed after approval; use a change request")
        if expected_seal and self.seal(now) != expected_seal:
            self.fail("SEAL", "the locked files do not match the seal kept by the owner")

    # ---- structure -----------------------------------------------------
    def files(self) -> list[str]:
        git = subprocess.run(["git", "-C", str(self.root), "ls-files", "-co", "--exclude-standard", "-z"],
                             capture_output=True, text=True)
        if git.returncode == 0:
            names = [n for n in git.stdout.split("\0") if n]
        else:
            names = [str(p.relative_to(self.root).as_posix()) for p in self.root.rglob("*") if p.is_file()]
        return sorted(n for n in names if not IGNORED_DIRS & set(Path(n).parts) and (self.root / n).is_file())

    def check_structure(self) -> None:
        entries = self.structure["files"]
        exact = {e["path"] for e in entries if "*" not in e["path"]}
        patterns = [e["path"] for e in entries if "*" in e["path"]]
        package_root = self.structure["package_root"]
        folders = {str(Path(p).parent.as_posix()) for p in exact if p.startswith(package_root)}
        for name in self.files():
            if name == ".env" or name.startswith("data/") or name in exact or any(fnmatch.fnmatchcase(name, p) for p in patterns):
                continue
            if Path(name).name == "__init__.py" and str(Path(name).parent.as_posix()) in folders:
                continue
            self.fail("STRUCTURE", f"{name} is not in the approved structure")
        for e in entries:
            if e["kind"] == "later" or self.status.get(e["task"], {}).get("status") != "done":
                continue
            if e["kind"] == "required" and not (self.root / e["path"]).is_file():
                self.fail("MISSING", f"{e['path']} should exist because {e['task']} is done")
            if e["kind"] == "pattern" and e["path"].startswith("backend/tests/unit/"):
                folder = self.root / e["path"].removesuffix("/**")
                if not list(folder.glob("**/test_*.py")):
                    self.fail("MISSING", f"{e['path']} has no tests although {e['task']} is done")

    # ---- tasks ---------------------------------------------------------
    def check_tasks(self) -> None:
        for task_id in sorted(set(self.tasks) ^ set(self.status)):
            self.fail("TASK", f"{task_id} is not in both tasks.json and status.json")
        for task_id, entry in self.status.items():
            if task_id not in self.tasks:
                continue
            state = entry.get("status")
            if state not in STATUSES:
                self.fail("TASK", f"{task_id} has unknown status {state!r}")
            if state in {"doing", "done"}:
                for dep in self.tasks[task_id]["depends_on"]:
                    if self.status.get(dep, {}).get("status") != "done":
                        self.fail("TASK", f"{task_id} is {state} but {dep} is not done")
            if state == "done":
                evidence = entry.get("evidence") or []
                if not evidence:
                    self.fail("EVIDENCE", f"{task_id} is done without evidence")
                for item in evidence:
                    path = self.root / item
                    if not item.startswith("progress/evidence/") or not path.is_file() or path.stat().st_size == 0:
                        self.fail("EVIDENCE", f"{task_id}: {item} is missing, empty or in the wrong folder")

    # ---- code rules ----------------------------------------------------
    def check_code(self) -> None:
        package_root = self.structure["package_root"]
        package = Path(package_root).name
        modules = self.structure["modules"]
        for name in self.files():
            if not name.endswith(".py") or not name.startswith("backend/"):
                continue
            try:
                tree = ast.parse((self.root / name).read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError) as exc:
                self.fail("SYNTAX", f"{name}: {exc}")
                continue
            inside = name.startswith(package_root)
            owner = name.removeprefix(package_root).split("/")[0] if inside else None
            for node in ast.walk(tree):
                where = f"{name}:{getattr(node, 'lineno', 0)}"
                if inside:
                    for target in self._imports(node, name, package_root, package):
                        self._check_import(where, name, owner, target, package, modules)
                    self._check_node(where, name, node)
                elif isinstance(node, ast.Attribute) and node.attr in {"skip", "skipif", "xfail"}:
                    if "tests/integration/" not in name and "tests/contract/" not in name:
                        self.fail("TESTS", f"{where} skips a test")

    @staticmethod
    def _imports(node, name, package_root, package):
        if isinstance(node, ast.Import):
            return [a.name for a in node.names]
        if isinstance(node, ast.ImportFrom):
            if node.level:
                here = [package, *Path(name.removeprefix(package_root)).parent.parts]
                base = here[: len(here) - (node.level - 1)] + ([node.module] if node.module else [])
            else:
                base = [node.module or ""]
            stem = ".".join(base)
            return [stem if stem != package else f"{package}.{a.name}" for a in node.names]
        return []

    def _check_import(self, where, name, owner, target, package, modules) -> None:
        parts = target.split(".")
        if parts[0] in BROKER_SDKS and "/adapters/" not in name and "/providers/" not in name:
            self.fail("BOUNDARY", f"{where} uses broker library {parts[0]} outside an adapter")
        if parts[0] != package or len(parts) < 2 or parts[1] == owner or owner == "apps":
            return
        if parts[1] == "apps":
            self.fail("BOUNDARY", f"{where}: modules may not import apps")
        elif owner in modules and parts[1] not in modules[owner]["may_import"]:
            self.fail("BOUNDARY", f"{where}: {owner} may not import {parts[1]}")

    def _check_node(self, where, name, node) -> None:
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                self.fail("ERRORS", f"{where} has a bare except")
            if all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
                   for s in node.body):
                self.fail("ERRORS", f"{where} hides an error")
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"eval", "exec"}:
                self.fail("SECURITY", f"{where} uses {func.id}")
            if isinstance(func, ast.Attribute) and not name.endswith("/core/clock.py"):
                base = func.value
                root = base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""
                if (root in {"datetime", "date"} and func.attr in {"now", "utcnow", "today"}) or (
                        root == "time" and func.attr == "time"):
                    self.fail("CLOCK", f"{where} reads the time directly; use core/clock.py")

    def run(self, seal: str | None) -> list[str]:
        self.check_lock(seal)
        self.check_structure()
        self.check_tasks()
        self.check_code()
        return self.failures


def save_status(audit: Audit) -> None:
    (audit.root / "progress/status.json").write_text(json.dumps(audit.status, indent=1) + "\n", encoding="utf-8")


def ready(audit: Audit) -> list[str]:
    done = {t for t, e in audit.status.items() if e["status"] == "done"}
    return [t for t, d in audit.tasks.items() if audit.status[t]["status"] == "todo" and set(d["depends_on"]) <= done]


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check").add_argument("--seal")
    sub.add_parser("next")
    sub.add_parser("start").add_argument("task")
    finish = sub.add_parser("finish")
    finish.add_argument("task")
    finish.add_argument("evidence", nargs="+")
    sub.add_parser("lock")
    args = parser.parse_args(argv)
    audit = Audit(root or Path(__file__).resolve().parent.parent)

    if args.command == "check":
        failures = audit.run(args.seal)
        for line in failures:
            print("FAIL", line)
        print(f"AUDIT {'FAILED: ' + str(len(failures)) + ' problem(s)' if failures else 'PASSED'}")
        return 1 if failures else 0

    if args.command == "next":
        for task_id in ready(audit):
            print(task_id, audit.tasks[task_id]["title"])
        return 0

    if args.command == "lock":
        if not sys.stdin.isatty():
            print("Refused: the owner must run this in a terminal.")
            return 1
        print("This approves the current structure, tasks, rules, limits and audit tool.")
        if input(f"Type {PHRASE}: ").strip() != PHRASE:
            print("Not locked.")
            return 1
        prints = audit.fingerprints()
        missing = [n for n in LOCKED if not (audit.root / n).is_file()]
        if missing:
            print("Not locked. Missing:", ", ".join(missing))
            return 1
        (audit.root / LOCK_FILE).write_text(json.dumps(prints, indent=1) + "\n", encoding="utf-8")
        print("Locked. Keep this seal somewhere the builder cannot change:", audit.seal(prints))
        return 0

    if args.task not in audit.tasks:
        print("Unknown task", args.task)
        return 1
    before = json.dumps(audit.status[args.task])
    if args.command == "start":
        if args.task not in ready(audit):
            print(f"{args.task} cannot start: it is not 'todo', or a task it needs is not done.")
            return 1
        audit.status[args.task]["status"] = "doing"
    else:
        if audit.status[args.task]["status"] != "doing":
            print(f"{args.task} must be started first.")
            return 1
        audit.status[args.task].update(status="done", evidence=args.evidence)
    failures = audit.run(None)
    if failures:
        audit.status[args.task] = json.loads(before)
        for line in failures:
            print("FAIL", line)
        print("Status not changed.")
        return 1
    save_status(audit)
    print(args.task, audit.status[args.task]["status"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
