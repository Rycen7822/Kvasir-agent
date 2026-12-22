from __future__ import annotations

import importlib
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_runtime_state_dirs_are_not_repository_source_or_hidden():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "/Kvasir-agent/" not in gitignore
    assert "/DeepScientist/" not in gitignore

    tracked = subprocess.check_output(
        ["git", "ls-files", "Kvasir-agent", "DeepScientist"],
        cwd=ROOT,
        text=True,
    ).splitlines()
    assert tracked == []
    assert not (ROOT / "Kvasir-agent").exists()
    assert not (ROOT / "DeepScientist").exists()


def test_production_package_has_no_retired_harness():
    assert not (ROOT / "kvasiragent_native").exists()
    assert not (ROOT / "kvasir_agent" / "runtime").exists()
    evidence = importlib.import_module("kvasir_agent.services.evidence")
    assert evidence.EvidenceService
    assert not any(name.startswith("kvasir_agent.runtime") for name in sys.modules)


def test_root_pyproject_declares_minimal_project_metadata():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert data["build-system"]["build-backend"] == "hatchling.build"
    project = data["project"]
    assert project["name"] == "kvasir-agent"
    assert project["version"]
    assert project["requires-python"].startswith(">=3.")

    deps = data["project"].get("dependencies", [])
    assert any(dep.lower().startswith("pyyaml") for dep in deps)

    dev_deps = data["project"]["optional-dependencies"]["dev"]
    assert any(dep.startswith("pytest") for dep in dev_deps)
    assert any(dep.startswith("vulture") for dep in dev_deps)
    assert data["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_ci_workflow_installs_project_with_dev_dependencies():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'python -m pip install -e ".[dev]"' in workflow
    assert "python -m pip install pytest vulture" not in workflow


def test_first_party_code_comment_ratchet():
    """Ban forbidden suppressions/review-ID narration and ratchet first-party comment count."""
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    py_roots = (
        "kvasir_agent/",
        "antigravity/",
        "scripts/",
        "delphi/api.py",
        "delphi/cli.py",
        "delphi/coordination.py",
        "delphi/gestalt-work/",
    )
    forbidden_re = re.compile(
        r"@ts-ignore|@ts-expect-error|eslint-disable|type:\s*ignore|\b(?:TODO|FIXME|HACK|XXX)\b|\((?:R3|FC)-\d+\)",
        re.IGNORECASE,
    )
    non_noqa_comments = 0
    violations: list[str] = []

    for rel in sorted(tracked):
        path = ROOT / rel
        if rel.endswith(".py") and rel.startswith(py_roots):
            src = path.read_text(encoding="utf-8")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type != tokenize.COMMENT:
                    continue
                ln, txt = tok.start[0], tok.string.strip()
                if ln == 1 and txt.startswith("#!"):
                    continue
                if forbidden_re.search(txt):
                    violations.append(f"{rel}:{ln}: forbidden comment/suppression: {txt}")
                if re.search(r"#\s*noqa", txt, re.IGNORECASE):
                    if not re.fullmatch(r"#\s*noqa:\s*E402", txt):
                        violations.append(f"{rel}:{ln}: only E402 noqa allowed: {txt}")
                    continue
                non_noqa_comments += 1
        elif (
            rel.endswith((".ts", ".sh"))
            and not rel.startswith(("references/", "skills/paper-draw/", "skills/docling/", "test/"))
        ):
            for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                s = line.strip()
                is_comment = (s.startswith("#") and not (ln == 1 and s.startswith("#!"))) if rel.endswith(".sh") else s.startswith(("//", "/*", "*"))
                if not is_comment:
                    continue
                if forbidden_re.search(s):
                    violations.append(f"{rel}:{ln}: forbidden comment/suppression: {s}")
                non_noqa_comments += 1

    assert not violations, "Comment hygiene violations:\n" + "\n".join(violations)
    # Ratchet ceiling: tighten downward as comments are removed; never allow unreviewed comment bloat.
    assert non_noqa_comments <= 46, (
        f"First-party comment count rose to {non_noqa_comments} (ratchet <= 46); "
        "remove tautological comments or prefer self-explanatory code/tests."
    )
