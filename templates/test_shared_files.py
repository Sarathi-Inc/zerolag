"""The skeletons are separate, self-contained packages, but these files are meant to be
the same across them. Keep them in step."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parent
# The same in chat, io and task.
SHARED_ALL = [
    "app/__init__.py",
    "app/model.py",
    "app/tools.py",
    "app/auth.py",
    "app/caller.py",
    "Dockerfile.j2",
    ".dockerignore",
]
# The same in chat and io only (task has its own).
SHARED_CHAT_IO = [
    "app/a2a.py",
    "app/feedback.py",
    "app/main.py",
    "app/store.py",
    "app/settings.py",
    ".env.example.j2",
    "docker-compose.yml.j2",
]


@pytest.mark.parametrize("other", ["io", "task"])
@pytest.mark.parametrize("path", SHARED_ALL)
def test_shared_file_is_the_same_in_all_templates(path, other):
    assert (ROOT / "chat/skeleton" / path).read_text() == (
        ROOT / other / "skeleton" / path
    ).read_text()


@pytest.mark.parametrize("path", SHARED_CHAT_IO)
def test_shared_file_is_the_same_in_chat_and_io(path):
    assert (ROOT / "chat/skeleton" / path).read_text() == (ROOT / "io/skeleton" / path).read_text()


SHARED_TESTS = ["tests/test_tools_loop.py", "tests/test_standalone_tools.py"]


@pytest.mark.parametrize("path", SHARED_TESTS)
def test_shared_test_is_the_same_in_both_templates(path):
    assert (ROOT / "chat" / path).read_text() == (ROOT / "io" / path).read_text()
