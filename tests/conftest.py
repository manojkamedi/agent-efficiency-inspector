from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "src", ROOT):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from manoj_agent_efficiency_inspector.accounting import PricingCatalog  # noqa: E402
from manoj_agent_efficiency_inspector.config import Settings  # noqa: E402


def pytest_configure(config: pytest.Config) -> None:
    """pyproject sets --basetemp=_temp/pytest so test scratch stays inside the project. The folder is
    git-ignored, so a fresh clone does not have it, and pytest will not create the parent itself."""
    (Path(config.rootpath) / "_temp").mkdir(exist_ok=True)


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def pricing_path() -> Path:
    return ROOT / "benchmarks" / "pricing.yaml"


@pytest.fixture()
def settings(pricing_path: Path) -> Settings:
    s = Settings()
    s.pricing = PricingCatalog.from_file(pricing_path)
    return s
