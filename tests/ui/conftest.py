import pytest

from evals.harness import seed
from tests.mcp.conftest import db  # noqa: F401  (moto-backed DynamoDB tables)


@pytest.fixture
def world(db):  # noqa: F811
    seed(db)
    return db
