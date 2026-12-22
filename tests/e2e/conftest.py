from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.harness import E2EHarness, generate_tls_cert


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    e2e_dir = Path(__file__).resolve().parent
    for item in items:
        if e2e_dir in Path(str(item.path)).resolve().parents:
            item.add_marker(pytest.mark.e2e)


@pytest.fixture(scope="session")
def tls_cert(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    directory = tmp_path_factory.mktemp("tls")
    return generate_tls_cert(directory)


@pytest.fixture
def e2e(tmp_path: Path, tls_cert: tuple[Path, Path]) -> Iterator[E2EHarness]:
    harness = E2EHarness(tmp_path, tls_cert[0], tls_cert[1])
    try:
        yield harness
    finally:
        harness.close()
