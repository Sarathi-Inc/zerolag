"""The two skeletons are separate, self-contained packages, but these files are meant to be
the same in both. Keep them in step."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parent
SHARED = [
    "app/__init__.py",
    "app/a2a.py",
    "app/main.py",
    "app/store.py",
    "app/settings.py",
    "app/model.py",
    "app/tools.py",
    "app/auth.py",
    "Dockerfile",
    ".dockerignore",
    ".env.example.j2",
    "docker-compose.yml.j2",
]


@pytest.mark.parametrize("path", SHARED)
def test_shared_file_is_the_same_in_both_templates(path):
    assert (ROOT / "chat/skeleton" / path).read_text() == (ROOT / "io/skeleton" / path).read_text()


SHARED_TESTS = ["tests/test_tools_loop.py", "tests/test_standalone_tools.py"]


@pytest.mark.parametrize("path", SHARED_TESTS)
def test_shared_test_is_the_same_in_both_templates(path):
    assert (ROOT / "chat" / path).read_text() == (ROOT / "io" / path).read_text()
