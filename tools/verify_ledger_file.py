#!/usr/bin/env python3
"""
Module:  verify_ledger_file.py
Purpose: Prove LB's standing rules cannot be deleted as a note, or lost to a failed read or write.
Author:  LB
Date:    2026-12-26

    python tools/verify_ledger_file.py

Works in a temporary vault. No model, no key, and LB's real files are never touched.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="oddball-ledger-"))
os.environ["ODDBALL_VAULT_DIR"] = str(TMP)             # before anything under tools/ is imported

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.harness_lib import bootstrap, check, counts, section        # noqa: E402

bootstrap()
logging.disable(logging.CRITICAL)                      # failures are caused on purpose below

RULES = "# Corrections\n\n## 2026-09-01 10:00:00\n- **Said:** Use metric.\n- **Rule:** Use metric.\n"
(TMP / "corrections.md").write_text(RULES, encoding="utf-8")       # where it used to be
(TMP / "reflections.md").write_text("# Reflections\n", encoding="utf-8")
(TMP / "notes").mkdir()
(TMP / "notes" / "op amps.md").write_text("TL072", encoding="utf-8")

from tools import knowledge_vault                                      # noqa: E402

BEFORE_ANY_LEDGER = [p.name for p in knowledge_vault.notes()]

from tools import corrections, ledger_file, reflections                # noqa: E402

try:
    section("1. the old file moves by itself, with every rule in it")
    check(BEFORE_ANY_LEDGER == ["op amps.md"],
          "the notebook moves both files itself, before it lists a single note",
          f"{BEFORE_ANY_LEDGER}")
    check(corrections.LEDGER == TMP / ".system" / "corrections.md", "corrections live in .system")
    check(reflections.LEDGER == TMP / ".system" / "reflections.md", "so do reflections")
    check(corrections.LEDGER.read_text(encoding="utf-8") == RULES, "the text is unchanged")
    check(not (TMP / "corrections.md").exists(), "and nothing is left in the old place")
    check([r.rule for r in corrections.active_rules()] == ["Use metric."], "the rule is in force")

    section("2. LB cannot delete them by talking about notes")
    reflections.note(kind="test", what="something failed", why="on purpose")
    for name in ("corrections", "my corrections", "reflections", "correction", "system"):
        check(knowledge_vault.find_notes(name) == [], f"no note is called {name!r}",
              f"{knowledge_vault.find_notes(name)}")
    check([p.name for p in knowledge_vault.notes()] == ["op amps.md"],
          "listing notes shows LB's notes and nothing else")
    refused = knowledge_vault.trash_note(corrections.LEDGER)
    check(corrections.LEDGER.exists() and not refused.startswith("Moved"),
          "and even given the exact path, the delete refuses", refused)
    check(knowledge_vault.trash_note(TMP / "notes" / "op amps.md").startswith("Moved"),
          "an ordinary note still deletes")

    section("3. a ledger that cannot be read is not an empty one")
    bad = b"\xff\xfe broken"
    corrections.LEDGER.write_bytes(bad)
    told = corrections.detect("Always use absolute paths instead.")
    check(told is not None and corrections.record(told) is None,
          "a new rule is reported as NOT saved")
    check(corrections.LEDGER.read_bytes() == bad, "and the file is not written over")
    reflections.LEDGER.write_bytes(bad)
    check(reflections.note(kind="k", what="w", why="y") is False
          and reflections.LEDGER.read_bytes() == bad, "the same for reflections")
    check(corrections.active_rules() == [] and corrections.for_prompt() == "",
          "and a turn still goes ahead without them")

    section("4. a crash while saving keeps the old file")
    corrections.LEDGER.write_text(RULES, encoding="utf-8")
    real = os.replace

    def dies(*_args):
        raise OSError("the power went out")

    os.replace = dies
    try:
        check(corrections.record(told) is None, "the save is reported as failed")
    finally:
        os.replace = real
    check(corrections.LEDGER.read_text(encoding="utf-8") == RULES, "and every old rule is intact")
    check(corrections.record(told) is not None and len(corrections.active_rules()) == 2,
          "the next save works")

    section("5. moving is careful")
    both = TMP / "both"
    (both / ".system").mkdir(parents=True)
    (both / "corrections.md").write_text("old", encoding="utf-8")
    (both / ".system" / "corrections.md").write_text("new", encoding="utf-8")
    check(ledger_file.ledger_path(both, "corrections.md").read_text(encoding="utf-8") == "new"
          and (both / "corrections.md").read_text(encoding="utf-8") == "old",
          "with a file in both places, neither is overwritten")
    stuck = TMP / "stuck"
    stuck.mkdir()
    (stuck / "corrections.md").write_text("rules", encoding="utf-8")
    os.replace = dies
    try:
        check(ledger_file.ledger_path(stuck, "corrections.md") == stuck / "corrections.md",
              "if the move fails, the rules stay in force where they are")
    finally:
        os.replace = real
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if counts.failed:
    print(f"\n  {counts.failed} RED\n")
    raise SystemExit(1)
print(f"\n  {counts.passed}/{counts.passed} checks passed — all green\n")
