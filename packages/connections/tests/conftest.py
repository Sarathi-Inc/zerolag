import pytest
from oauth_provider import Provider


@pytest.fixture
def provider():
    p = Provider()
    yield p
    p.close()
