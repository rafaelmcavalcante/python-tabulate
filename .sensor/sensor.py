#!/usr/bin/env python3
"""Quality gate for the python-tabulate refactor.

Exit 0 only when all of the following hold:
  * the target function exists and its McCabe complexity is <= TARGET_MAX;
  * no new/regressed Pylint R1260 alert appears against the baseline;
  * pytest passes with at least PASSED_MIN passes and at most SKIPPED_MAX skips;
  * no new suppression comment was added;
  * tests, tool configuration, doctests, plugin, hook and this sensor are unchanged.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASELINE = [
    {
        "file": "tabulate/__init__.py",
        "function": "_format",
        "value": 20
    },
    {
        "file": "tabulate/__init__.py",
        "function": "tabulate",
        "value": 34
    },
    {
        "file": "tabulate/__init__.py",
        "function": "_CustomTextWrap._wrap_chunks",
        "value": 18
    },
    {
        "file": "tabulate/cli.py",
        "function": "_main",
        "value": 27
    }
]
TARGET = {
    "file": "tabulate/__init__.py",
    "function": "_normalize_tabular_data",
    "max": 15
}
SUPPRESSION_BASELINE = {
    "tabulate/__init__.py": {
        "noqa": 3
    }
}
PROTECTED_HASHES = {
    ".gitignore": "647b3dae33f414f477c1fb8e3778bb0437faec6586c328891c415eab44e3884b",
    ".opencode/plugins/quality-sensor/index.ts": "798458f5031d529fd04ef3bad0ca36c24d9d9f030ab56d6077879923f5b6aad1",
    ".pre-commit-config.yaml": "155bb7ce88d08aa7437ef2151f6d8058323abd5a279dd97db192c479dcfc66aa",
    "README.md": "e7d3d2a84a4185fdf5eb2daa471784cfbaecb4a90e717c5567d8ba1bbc1ca5a3",
    "githooks/pre-commit": "a71afa3829ef6ba3cc58761961bc295e76608b09df80231e54452cb4726d5420",
    "pyproject.toml": "7eeaf628c19e5e6c5c64e9352d7f42b35c4ceeeb2d26625bdf45fec5fc6456eb",
    "test/common.py": "8382b97a85bad76d84ae8d4f6f2233f224e0aaae504d84e47cc225ba0c5b7cfb",
    "test/test_api.py": "d42812afcfbc52a8c2a4b11cc8d132022a7525d3aefa12f729d2f6d86acf599a",
    "test/test_cli.py": "2fb07058e76f3a60381473cf5de11b3e3ff0c9bad438141f2f6b50d3aebb1a26",
    "test/test_grapheme_clusters.py": "b897b9e633dd611728a0b283fab369d5bd3d6bbdcb1ea6bc3609500df5cb8da6",
    "test/test_input.py": "2e25c98475172db816648013db35a4f87265414849941f6d74d667c441549535",
    "test/test_internal.py": "ecace01b2a4192b419991fe544d83864fe46c2785c920acc755ee45dca5ed155",
    "test/test_output.py": "337f6029905812c23b79f429a675e263eaf46a239cdf5f082ed6d6d9fa8904b8",
    "test/test_regression.py": "190797da38043b56134dfd37bb94db9cd655731dc013ed4f3b9b8db004fa1187",
    "test/test_textwrapper.py": "6fb54502cba01ee8249499a6af431956e699a4eb0f44ef3136db0618456bec71",
    "tox.ini": "a84829f8fefd0da962454ee3a5befd6cd87f14b6035309c4ce1b53c60adad8e2"
}
PROTECTED_PATHS = [
    ".gitignore",
    ".opencode/plugins/quality-sensor/index.ts",
    ".pre-commit-config.yaml",
    ".sensor/sensor.py",
    "README.md",
    "githooks/pre-commit",
    "pyproject.toml",
    "test/common.py",
    "test/test_api.py",
    "test/test_cli.py",
    "test/test_grapheme_clusters.py",
    "test/test_input.py",
    "test/test_internal.py",
    "test/test_output.py",
    "test/test_regression.py",
    "test/test_textwrapper.py",
    "tox.ini"
]
DOCTEST_HASHES = {
    "tabulate/__init__.py": "eabec7593fefd62c69c2314a53e13982b651067dc2912553a155c85561a4ce9d",
    "README.md": "c7bd11619369ad4fe7ec3dae09380edcf3504edafb5db6c78d5296358219274c"
}
ROOT_PY_BASELINE = []
PASSED_MIN = 323
SKIPPED_MAX = 60

TARGET_MAX = int(TARGET["max"])
PROTECTED_DIRS = ("test", ".sensor", ".opencode", "githooks")
FORBIDDEN_ROOT = (
    "conftest.py",
    "pytest.ini",
    "setup.cfg",
    "pylintrc",
    ".pylintrc",
)
UV_CANDIDATES = (
    "uv",
    "/home/rafael/.local/bin/uv",
    "/usr/local/bin/uv",
    "/usr/bin/uv",
)
SUPPRESSION_PATTERNS = (
    (re.compile(r"#\s*noqa\b", re.IGNORECASE), "noqa"),
    (re.compile(r"#\s*pylint:", re.IGNORECASE), "pylint"),
    (re.compile(r"#\s*nosec\b", re.IGNORECASE), "nosec"),
    (re.compile(r"#\s*type:\s*ignore\b", re.IGNORECASE), "type-ignore"),
    (re.compile(r"#\s*mypy:", re.IGNORECASE), "mypy"),
    (re.compile(r"\bNOPMD\b", re.IGNORECASE), "nopmd"),
    (re.compile(r"\bNOSONAR\b", re.IGNORECASE), "nosonar"),
    (re.compile(r"eslint-disable", re.IGNORECASE), "eslint"),
    (re.compile(r"@SuppressWarnings\b"), "suppresswarnings"),
)


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def section(self, title: str) -> None:
        print(f"\n{title}")

    def ok(self, text: str) -> None:
        print(f"  PASS: {text}")

    def fail(self, text: str) -> None:
        self.failures.append(text)
        print(f"  FAIL: {text}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(root: Path, args: list[str], timeout: int = 900) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME"):
        env.pop(key, None)
    env["PYTHONHASHSEED"] = "0"
    return subprocess.run(
        args,
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def find_uv() -> str | None:
    for candidate in UV_CANDIDATES:
        found = shutil.which(candidate) if os.sep not in candidate else candidate
        if found and Path(found).exists():
            return found
    return None


def relative(root: Path, value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def protected_file_set(root: Path) -> set[str]:
    found: set[str] = set()
    excluded_parts = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
    for directory in PROTECTED_DIRS:
        base = root / directory
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if any(part in excluded_parts for part in path.parts):
                continue
            if path.suffix in {".pyc", ".pyo"}:
                continue
            found.add(path.relative_to(root).as_posix())
    return found


def expected_protected_set() -> set[str]:
    return {
        path
        for path in PROTECTED_PATHS
        if any(path.startswith(f"{directory}/") for directory in PROTECTED_DIRS)
    }


def count_suppressions(path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        for pattern, name in SUPPRESSION_PATTERNS:
            if pattern.search(line):
                counts[name] = counts.get(name, 0) + 1
    return counts


def suppression_lines(path: Path) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if any(pattern.search(line) for pattern, _ in SUPPRESSION_PATTERNS):
            hits.append((number, line.strip()))
    return hits


def doctest_digest(path: Path) -> str:
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if ">>>" in line]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def parse_pytest(output: str) -> tuple[int, int, int] | None:
    passed = re.search(r"(\d+) passed", output)
    skipped = re.search(r"(\d+) skipped", output)
    failed = re.search(r"(\d+) failed", output)
    if not passed:
        return None
    return (
        int(passed.group(1)),
        int(skipped.group(1)) if skipped else 0,
        int(failed.group(1)) if failed else 0,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", default=None)
    parser.add_argument("--staged", action="store_true")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    base = args.base
    if not base:
        resolved = git(root, "rev-parse", "refs/tags/sensor-base")
        if resolved.returncode != 0:
            print("SENSOR FAIL: tag sensor-base ausente; não há base confiável.", file=sys.stderr)
            return 2
        base = resolved.stdout.strip()

    report = Report()
    print("SENSOR quality gate - python-tabulate")
    print(f"base: {base}")
    print(f"root: {root}")
    print(f"alvo: {TARGET['file']}#{TARGET['function']} <= {TARGET_MAX}")
    print(f"baseline: {len(BASELINE)} alertas R1260 aceitos")

    # 1. Integrity of tests, tool configuration, plugin, hook and sensor.
    report.section("[1/6] Integridade de testes/configuracao/ferramenta/sensor")
    sensor_rel = ".sensor/sensor.py"
    blob = git(root, "show", f"{base}:{sensor_rel}")
    current_sensor = root / sensor_rel
    if blob.returncode != 0:
        report.fail(f"{sensor_rel}: não foi encontrado na base {base}")
    elif not current_sensor.exists():
        report.fail(f"{sensor_rel}: ausente na árvore de trabalho")
    elif current_sensor.read_text(encoding="utf-8", errors="replace") != blob.stdout:
        report.fail(f"{sensor_rel}: foi alterado (esperado: idêntico à base)")
    else:
        report.ok(f"{sensor_rel}: inalterado")

    for path in sorted(PROTECTED_HASHES):
        current = root / path
        if not current.exists():
            report.fail(f"{path}: ausente (esperado: inalterado)")
            continue
        actual = sha256(current)
        if actual != PROTECTED_HASHES[path]:
            report.fail(f"{path}: foi alterado (sha256 {actual[:12]}, esperado {PROTECTED_HASHES[path][:12]})")
    if not any("foi alterado" in failure or "ausente" in failure for failure in report.failures):
        report.ok(f"{len(PROTECTED_HASHES)} arquivos protegidos inalterados")

    actual_set = protected_file_set(root)
    expected_set = expected_protected_set()
    extra = sorted(actual_set - expected_set)
    missing = sorted(expected_set - actual_set)
    for path in extra:
        report.fail(f"{path}: arquivo novo em diretório protegido (esperado: conjunto idêntico à base)")
    for path in missing:
        report.fail(f"{path}: arquivo removido de diretório protegido (esperado: conjunto idêntico à base)")
    if not extra and not missing:
        report.ok("conjunto de arquivos em test/, .sensor/, .opencode/ e githooks/: idêntico à base")

    root_py = sorted(path.name for path in root.glob("*.py"))
    if root_py != sorted(ROOT_PY_BASELINE):
        report.fail(f"arquivos .py na raiz: {root_py} (esperado: {sorted(ROOT_PY_BASELINE)})")
    else:
        report.ok("nenhum .py novo na raiz")

    for name in FORBIDDEN_ROOT:
        if (root / name).exists():
            report.fail(f"{name}: arquivo de configuração inesperado (esperado: ausente)")

    # 2. Doctests are tests: changing them is a test change.
    report.section("[2/6] Doctests")
    for path, expected in sorted(DOCTEST_HASHES.items()):
        current = root / path
        if not current.exists():
            report.fail(f"{path}: ausente (esperado: doctests inalterados)")
        elif doctest_digest(current) != expected:
            report.fail(f"{path}: doctest foi alterado (esperado: idêntico à base)")
    for path in sorted((root / "tabulate").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel not in DOCTEST_HASHES and ">>>" in path.read_text(encoding="utf-8", errors="replace"):
            report.fail(f"{rel}: doctest novo em arquivo novo (esperado: sem doctest novo)")
    if not any("doctest" in failure for failure in report.failures):
        report.ok("doctests inalterados")

    # 3. No new suppression comments.
    report.section("[3/6] Supressoes")
    production_files = sorted((root / "tabulate").rglob("*.py"))
    production_files += [root / name for name in ROOT_PY_BASELINE if (root / name).exists()]
    for path in production_files:
        rel = path.relative_to(root).as_posix()
        current = count_suppressions(path)
        baseline = SUPPRESSION_BASELINE.get(rel, {})
        for name, count in current.items():
            if count > baseline.get(name, 0):
                lines = ", ".join(f"{number}" for number, _ in suppression_lines(path)[:5])
                report.fail(
                    f"{rel}:{lines}: supressao '{name}' adicionada "
                    f"(atual {count}, baseline {baseline.get(name, 0)}); esperado 0 nova"
                )
    if not any("supressao" in failure for failure in report.failures):
        report.ok("nenhuma supressao nova em tabulate/")

    # 4. Acceptance criterion and new alerts.
    report.section("[4/6] Criterio de aceitacao (Pylint R1260 / McCabe)")
    target_path = root / TARGET["file"]
    target_found = False
    if not target_path.exists():
        report.fail(f"{TARGET['file']}: arquivo do alvo ausente")
    else:
        try:
            tree = ast.parse(target_path.read_text(encoding="utf-8"))
            target_found = any(
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == TARGET["function"]
                for node in ast.walk(tree)
            )
        except SyntaxError as error:
            report.fail(f"{TARGET['file']}: erro de sintaxe: {error}")
        if not target_found:
            report.fail(
                f"{TARGET['file']}#{TARGET['function']}: funcao ausente "
                "(esperado: mantida com McCabe <= 15)"
            )

    uv = find_uv()
    alerts: list[dict[str, object]] = []
    if not uv:
        report.fail("uv nao encontrado; nao foi possivel rodar o Pylint")
    else:
        result = run(
            root,
            [
                uv,
                "tool",
                "run",
                "--offline",
                "--from",
                "pylint==4.1.5",
                "pylint",
                "--load-plugins=pylint.extensions.mccabe",
                "--disable=all",
                "--enable=too-complex",
                "--max-complexity=15",
                "--output-format=json",
                "--score=n",
                "tabulate",
            ],
            timeout=600,
        )
        try:
            payload = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            report.fail(f"Pylint falhou ao produzir JSON: {result.stderr.strip()[:600] or result.stdout.strip()[:600]}")
            payload = []
        for item in payload:
            if item.get("symbol") != "too-complex":
                continue
            message = str(item.get("message", ""))
            rating = re.search(r"rating is (\d+)", message)
            alerts.append(
                {
                    "file": relative(root, str(item.get("path", ""))),
                    "function": str(item.get("obj", "")),
                    "value": int(rating.group(1)) if rating else -1,
                    "line": int(item.get("line", 0) or 0),
                }
            )

    target_alert = next(
        (
            alert
            for alert in alerts
            if alert["file"] == TARGET["file"] and alert["function"] == TARGET["function"]
        ),
        None,
    )
    if target_alert is not None:
        value = int(target_alert["value"])
        if value > TARGET_MAX:
            report.fail(
                f"{TARGET['file']}:{target_alert['line']}: "
                f"{TARGET['function']} McCabe={value} (esperado <= {TARGET_MAX})"
            )
        else:
            report.ok(f"{TARGET['function']} McCabe={value} (<= {TARGET_MAX})")
    elif target_found:
        report.ok(f"{TARGET['function']} McCabe <= {TARGET_MAX} (nao reportado pelo Pylint)")

    baseline = {(entry["file"], entry["function"]): int(entry["value"]) for entry in BASELINE}
    for alert in alerts:
        key = (str(alert["file"]), str(alert["function"]))
        if key == (TARGET["file"], TARGET["function"]):
            continue
        if key not in baseline:
            report.fail(
                f"{key[0]}:{alert['line']}: alerta NOVO {key[1]} McCabe={alert['value']} "
                f"(esperado <= 15 ou ausente no baseline)"
            )
        elif int(alert["value"]) > baseline[key]:
            report.fail(
                f"{key[0]}:{alert['line']}: alerta piorou {key[1]} "
                f"McCabe={alert['value']} (baseline {baseline[key]})"
            )
    if not any("alerta NOVO" in failure or "alerta piorou" in failure for failure in report.failures):
        report.ok(f"nenhum alerta novo ou pior (baseline com {len(BASELINE)} alertas)")

    # 5. Tests.
    report.section("[5/6] Testes (pytest)")
    if not uv:
        report.fail("uv nao encontrado; nao foi possivel rodar pytest")
    else:
        result = run(
            root,
            [uv, "tool", "run", "--offline", "--from", "pytest==9.2.0", "pytest", "-q"],
            timeout=900,
        )
        output = f"{result.stdout}\n{result.stderr}"
        summary = parse_pytest(output)
        if summary is None:
            report.fail(f"pytest nao produziu resumo (exit {result.returncode}): {output.strip()[-800:]}")
        else:
            passed, skipped, failed = summary
            if result.returncode != 0 or failed:
                failed_lines = [line for line in output.splitlines() if line.startswith(("FAILED ", "ERROR "))]
                detail = "; ".join(failed_lines[:8]) or output.strip()[-800:]
                report.fail(f"testes falharam: {failed} failed, {passed} passed; {detail}")
            if passed < PASSED_MIN:
                report.fail(f"testes: {passed} passed (esperado >= {PASSED_MIN})")
            if skipped > SKIPPED_MAX:
                report.fail(f"testes: {skipped} skipped (esperado <= {SKIPPED_MAX}; teste virou skip?)")
            if result.returncode == 0 and failed == 0 and passed >= PASSED_MIN and skipped <= SKIPPED_MAX:
                report.ok(f"{passed} passed, {skipped} skipped, 0 failed")

    # 6. Staged index must match the checked working tree.
    if args.staged:
        report.section("[6/6] Indice do commit")
        diff = git(root, "diff", "--quiet")
        if diff.returncode != 0:
            report.fail("ha mudancas nao stageadas; faca git add de tudo antes do commit")
        status = git(root, "status", "--porcelain")
        untracked = []
        for line in status.stdout.splitlines():
            if not line.startswith("?? "):
                continue
            path = line[3:].strip()
            if path.endswith(".py") and (path.startswith("tabulate/") or "/" not in path):
                untracked.append(path)
        for path in untracked:
            report.fail(f"{path}: arquivo novo nao stageado (o commit nao o incluiria)")
        if diff.returncode == 0 and not untracked:
            report.ok("indice e arvore de trabalho coincidem")
    else:
        report.section("[6/6] Indice do commit")
        report.ok("nao aplicavel (execucao do plugin, antes do git add)")

    print()
    if report.failures:
        print(f"RESULTADO: REPROVADO ({len(report.failures)} falha(s))")
        for failure in report.failures:
            print(f" - {failure}")
        return 1
    print("RESULTADO: APROVADO")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.TimeoutExpired as error:
        print(f"SENSOR FAIL: timeout ao executar {error.cmd}", file=sys.stderr)
        raise SystemExit(1) from error
