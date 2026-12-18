import io
import zipfile

import pytest

from zerolag.skills.format import SkillError, parse_folder, parse_skill_md, parse_zip

MD = "---\nname: lead-follow-up\ndescription: Follow up with leads.\nlicense: MIT\n---\n\n# Steps\n1. Do it.\n"


def test_parses_frontmatter_and_body() -> None:
    p = parse_skill_md(MD)
    assert (p.name, p.description, p.license) == ("lead-follow-up", "Follow up with leads.", "MIT")
    assert p.body == "# Steps\n1. Do it."
    assert p.files == {}


def test_crlf_and_bom_parse() -> None:
    p = parse_skill_md("﻿" + MD.replace("\n", "\r\n"))
    assert p.name == "lead-follow-up" and "\r" not in p.body


def test_missing_frontmatter_says_so() -> None:
    with pytest.raises(SkillError, match="SKILL.md needs a name and a description"):
        parse_skill_md("# Just text")


def test_description_over_300_refused() -> None:
    with pytest.raises(SkillError, match="300"):
        parse_skill_md("---\nname: a\ndescription: " + "x" * 301 + "\n---\nbody")


def test_code_file_refused() -> None:
    with pytest.raises(SkillError) as e:
        parse_folder({"SKILL.md": MD.encode(), "run.py": b"print(1)"})
    assert str(e.value) == (
        "Skills can hold only instructions and text files for now; this one includes run.py."
    )


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in entries.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_zip_one_folder_down_and_junk_ignored() -> None:
    p = parse_zip(
        _zip(
            {
                "my-skill/SKILL.md": MD.encode(),
                "my-skill/notes.md": b"hi",
                "my-skill/LICENSE.txt": b"Apache",
                "__MACOSX/my-skill/._SKILL.md": b"junk",
                "my-skill/.DS_Store": b"junk",
            }
        )
    )
    assert p.name == "lead-follow-up" and p.files == {"notes.md": "hi"}


def test_limits() -> None:
    base = {"SKILL.md": MD.encode()}
    with pytest.raises(SkillError, match="20 reference files"):
        parse_folder({**base, **{f"f{i}.md": b"x" for i in range(21)}})
    with pytest.raises(SkillError, match="1 MB"):
        parse_folder({**base, **{f"f{i}.txt": b"x" * 99_000 for i in range(11)}})
    with pytest.raises(SkillError, match="20,000"):
        parse_skill_md("---\nname: a\ndescription: d\n---\n" + "x" * 20_001)
