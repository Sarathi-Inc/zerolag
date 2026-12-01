"""Render the world and write the answer key."""

from __future__ import annotations

import shutil
from pathlib import Path

from .questions import build_questions, write_answers
from .render import render_all
from .world import CORPUS_DIR, DOCS_SUBDIR, TRUTH_SUBDIR, load_world


def generate(out_dir: Path = CORPUS_DIR) -> list[dict]:
    w = load_world()
    for sub in (DOCS_SUBDIR, TRUTH_SUBDIR):
        shutil.rmtree(out_dir / sub, ignore_errors=True)
    render_all(w, out_dir)
    rows = build_questions(w, out_dir / DOCS_SUBDIR)
    write_answers(rows, out_dir / "answers.jsonl")
    return rows
