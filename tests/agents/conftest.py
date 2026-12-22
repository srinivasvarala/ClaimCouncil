import pytest

from evals.harness import seed
from tests.mcp.conftest import db  # noqa: F401  (moto-backed DynamoDB fixture)


@pytest.fixture
def seeded(db):  # noqa: F811
    seed(db)
    return db
