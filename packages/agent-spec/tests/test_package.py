import agent_spec


def test_exposes_versions() -> None:
    assert agent_spec.__version__
    assert agent_spec.SCHEMA_VERSION
