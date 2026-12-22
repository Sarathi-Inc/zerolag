"""Agents never leave Zerolag: there is no package download and no `.standalone/` variant
stored with a build."""

from test_runtime_deploy import login, ready_project

from zerolag.generate import build, templates
from zerolag.runtime import images


async def test_package_zip_is_gone(app):
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r = await c.get(f"/api/projects/{pid}/package.zip")
    assert r.status_code == 404
    await c.aclose()


def test_no_standalone_files_stored():
    assert not hasattr(build, "STANDALONE_PREFIX")
    assert not hasattr(images, "STANDALONE_PREFIX")
    assert not hasattr(images, "standalone_variants")
    assert not hasattr(templates, "standalone_files")
    assert not hasattr(templates, "STANDALONE_PATHS")
