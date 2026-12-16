import os
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_REPO = ROOT / "sample_repo"

# Failing tests that define the seeded fixture, relative to sample_repo/.
EXPECTED_SEEDED_FAILURES = {
    "tests/test_discounts.py::test_discountable_subtotal_excludes_digital_items",
    "tests/test_discounts.py::test_vip_discount_excludes_digital_items",
    "tests/test_discounts.py::test_welcome10_discount_excludes_digital_items",
    "tests/test_pricing.py::test_total_taxes_discounted_merchandise",
    "tests/test_pricing.py::test_express_order_above_threshold_pays_express_fee",
    "tests/test_shipping.py::test_express_above_threshold_still_pays_express_surcharge",
    "tests/test_service.py::test_cannot_cancel_shipped_order",
    "tests/test_service.py::test_cannot_cancel_twice",
    "tests/test_repository.py::test_list_by_customer_matches_id_not_name",
}


def _project_config() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _junit_failure_ids(report_path: Path) -> set[str]:
    root = ET.parse(report_path).getroot()
    failures: set[str] = set()
    for case in root.iter("testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        module = case.attrib["classname"].replace(".", "/") + ".py"
        failures.add(f"{module}::{case.attrib['name']}")
    return failures


def test_root_pytest_only_collects_project_tests() -> None:
    config = _project_config()
    assert config["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_ruff_excludes_intentionally_messy_fixture() -> None:
    config = _project_config()
    assert "sample_repo" in config["tool"]["ruff"]["extend-exclude"]


def test_ground_truth_catalog_is_outside_the_sandbox_root() -> None:
    catalog = (ROOT / "docs" / "bug_catalog.md").resolve()
    assert catalog.is_file()
    assert not catalog.is_relative_to(SAMPLE_REPO.resolve())

    text = catalog.read_text(encoding="utf-8")
    for bug_id in ("BUG-01", "BUG-02", "BUG-03", "BUG-04", "BUG-05"):
        assert bug_id in text
    assert "INJECTED" in text


def test_sample_repo_has_exactly_the_cataloged_seeded_failures(tmp_path: Path) -> None:
    report = tmp_path / "sample_repo_junit.xml"
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTEST_ADDOPTS", None)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(SAMPLE_REPO / "pytest.ini"),
            str(SAMPLE_REPO / "tests"),
            "-p",
            "no:cacheprovider",
            "--tb=no",
            "-q",
            f"--junitxml={report}",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert _junit_failure_ids(report) == EXPECTED_SEEDED_FAILURES
