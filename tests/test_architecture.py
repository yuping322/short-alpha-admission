from __future__ import annotations

import ast
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

from short_alpha_admission.plugins.registry import build_registry


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_ROOTS = ("src", "extensions/src", "ops", "tools", "scripts")
RESOURCE_ROOT = (
    PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources"
)


def _python_files(root: str) -> list[Path]:
    return sorted((PROJECT_ROOT / root).rglob("*.py"))


def test_core_never_imports_concrete_extensions() -> None:
    violations: list[str] = []
    for path in _python_files("src/short_alpha_admission"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(name == "short_alpha_admission_extensions" or name.startswith("short_alpha_admission_extensions.") for name in names):
                violations.append(str(path.relative_to(PROJECT_ROOT)))
    assert violations == []


def test_production_code_never_mutates_import_paths() -> None:
    violations = []
    for root in PRODUCTION_ROOTS:
        for path in _python_files(root):
            text = path.read_text(encoding="utf-8")
            if "sys.path" in text or "runpy." in text:
                violations.append(str(path.relative_to(PROJECT_ROOT)))
    assert violations == []


def test_ops_modules_do_not_keep_direct_script_import_fallbacks() -> None:
    violations = []
    for path in _python_files("ops"):
        text = path.read_text(encoding="utf-8")
        if "from run_with_timeout import" in text or "from forward_paper_check import" in text:
            violations.append(str(path.relative_to(PROJECT_ROOT)))
    assert violations == []


def test_cli_dispatches_only_modules_and_installed_entry_points() -> None:
    cli = (PROJECT_ROOT / "src/short_alpha_admission/cli.py").read_text(encoding="utf-8")
    commands = (PROJECT_ROOT / "src/short_alpha_admission/plugins/commands.py").read_text(encoding="utf-8")
    assert "runpy" not in cli
    assert not any(name in cli for name in ("run_admission.py", "run_paper.py", "run_review.py"))
    assert "short_alpha_admission_extensions" not in cli + commands


def test_gdhs_business_module_has_no_standalone_cli_parser() -> None:
    module = (
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/data_sources/gdhs_refresh.py"
    ).read_text(encoding="utf-8")
    assert "argparse" not in module
    assert "if __name__" not in module


def test_every_strategy_card_is_registered_and_evidence_packages_are_owned() -> None:
    card_root = RESOURCE_ROOT / "strategy_cards"
    registered = {
        Path(spec.card_path).resolve()
        for spec in build_registry(PROJECT_ROOT).values()
    }
    cards = {path.resolve() for path in card_root.glob("*.yaml")}
    assert cards == registered

    referenced_evidence: set[Path] = set()
    for card in cards:
        raw = yaml.safe_load(card.read_text(encoding="utf-8")) or {}
        reference = (raw.get("evidence") or {}).get("import_package")
        if reference:
            relative = Path(str(reference))
            assert not relative.is_absolute() and ".." not in relative.parts
            evidence_path = (RESOURCE_ROOT / relative).resolve()
            assert evidence_path.is_dir(), f"missing import package for {card.name}"
            referenced_evidence.add(evidence_path)
    evidence_dirs = {path.resolve() for path in card_root.glob("*_import_package")}
    orphaned = {
        path for path in evidence_dirs
        if path not in referenced_evidence
        and not (card_root / f"{path.name.removesuffix('_import_package')}.yaml").is_file()
    }
    assert orphaned == set()


def test_wheels_contain_commands_resources_and_run_without_repository_pythonpath(tmp_path: Path) -> None:
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    build_python = sys.executable
    build_env = os.environ.copy()
    has_build = subprocess.run([build_python, "-c", "import build"], check=False, capture_output=True).returncode == 0
    if has_build:
        build_command = [build_python, "-m", "build", "--no-isolation", "--wheel", "--outdir", str(wheel_dir)]
    else:
        build_command = [build_python, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "--wheel-dir", str(wheel_dir), "."]
    try:
        import setuptools  # noqa: F401
    except ModuleNotFoundError:
        # Some lightweight development venvs carry ``build`` but omit the
        # backend. Reuse a locally installed, compatible setuptools tree for
        # this build-only subprocess; the wheel is still installed and
        # exercised in a separate environment below.
        candidates = sorted(
            Path.home().glob(".local/share/uv/python/*/lib/python*/site-packages"),
            reverse=True,
        )
        for candidate in candidates:
            probe_env = dict(build_env, PYTHONPATH=str(candidate))
            probe = subprocess.run(
                [build_python, "-c", "import setuptools.build_meta"],
                env=probe_env, check=False, capture_output=True,
            )
            if probe.returncode == 0:
                build_env = probe_env
                break
        else:
            raise RuntimeError("wheel test requires an importable setuptools.build_meta backend")
    subprocess.run(
        build_command, cwd=PROJECT_ROOT, env=build_env, check=True, capture_output=True, text=True,
    )
    build_command = [
        build_python, "-m", "build", "--no-isolation", "--wheel", "--outdir", str(wheel_dir), "extensions",
    ]
    subprocess.run(
        build_command, cwd=PROJECT_ROOT, env=build_env, check=True, capture_output=True, text=True,
    )
    core_wheel = next(
        path for path in wheel_dir.glob("short_alpha_admission-*.whl")
        if "_extensions-" not in path.name
    )
    extension_wheel = next(wheel_dir.glob("short_alpha_admission_extensions-*.whl"))
    with zipfile.ZipFile(core_wheel) as archive:
        names = set(archive.namelist())
        assert {
            "short_alpha_admission/commands/daily.py",
            "short_alpha_admission/commands/admission.py",
            "short_alpha_admission/commands/data_refresh.py",
            "short_alpha_admission/commands/paper.py",
            "short_alpha_admission/commands/review.py",
            "short_alpha_admission/config/app.py",
            "short_alpha_admission/plugins/commands.py",
            "short_alpha_admission/plugins/configs.py",
            "short_alpha_admission/plugins/resources.py",
        } <= names
    with zipfile.ZipFile(extension_wheel) as archive:
        names = set(archive.namelist())
        assert "short_alpha_admission_extensions/commands/data_refresh.py" in names
        assert "short_alpha_admission_extensions/config.py" in names
        assert not any(
            name.startswith("short_alpha_admission_extensions/resources/profiles/")
            and name.endswith(".yaml")
            for name in names
        )
        assert "short_alpha_admission_extensions/resources/config/paper_roster_v1.yaml" not in names
        metadata = archive.read(next(
            name for name in names if name.endswith(".dist-info/entry_points.txt")
        )).decode("utf-8")
        assert "short_alpha_admission.configs" in metadata
        assert "short_alpha_admission.commands" not in metadata

    venv = tmp_path / "venv"
    # The wheel test must be runnable in an offline checkout. Reuse only the
    # numerical dependencies from the invoking development environment through
    # a site-packages .pth; package imports still come exclusively from the two
    # wheels installed below, and PYTHONPATH remains unset.
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    python = venv / "bin" / "python"
    parent_sites = sorted({
        Path(item)
        for item in sys.path
        if item.endswith(("site-packages", "dist-packages")) and Path(item).is_dir()
    })
    assert parent_sites, "wheel test requires host site-packages or dist-packages on sys.path"
    child_site = Path(subprocess.check_output(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        text=True,
    ).strip())
    (child_site / "saa-host-dependencies.pth").write_text(
        "\n".join(str(p) for p in parent_sites) + "\n",
        encoding="utf-8",
    )
    for wheel in (core_wheel, extension_wheel):
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(child_site)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["SAA_PROJECT_ROOT"] = str(tmp_path)
    executable = venv / "bin" / "short-alpha-admission"
    executable.write_text(
        f"#!{python}\nfrom short_alpha_admission.cli import main\nraise SystemExit(main())\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    for command in ("daily", "admission", "data-refresh", "paper", "review"):
        result = subprocess.run(
            [str(executable), command, "--help"],
            cwd=tmp_path, env=env, check=False, capture_output=True, text=True,
        )
        assert result.returncode == 0, f"{command}:\nstdout={result.stdout}\nstderr={result.stderr}"

    for unsupported in ("run", "ops", "tools"):
        result = subprocess.run(
            [str(executable), unsupported], cwd=tmp_path, env=env,
            check=False, capture_output=True, text=True,
        )
        assert result.returncode == 2
        assert "unsupported command" in result.stderr
