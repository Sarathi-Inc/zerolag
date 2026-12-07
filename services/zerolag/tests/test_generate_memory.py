import json

from tests.test_generate_static import package, prd


def test_chat_package_memory_json_matches_plan():
    m = {"remember": ["Preferred name"], "retentionDays": 30}
    files = package(prd(memory=m))
    assert json.loads(files["memory.json"]) == m


def test_chat_package_without_memory_is_null():
    assert json.loads(package(prd())["memory.json"]) is None
