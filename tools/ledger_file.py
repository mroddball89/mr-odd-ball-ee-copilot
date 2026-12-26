#!/usr/bin/env python3
"""
Module:  ledger_file.py
Purpose: Where the two ledgers live, and how to read and write them without losing one.
Author:  LB
Date:    2026-12-26

`corrections.md` holds LB's standing rules and `reflections.md` holds his own mistakes. They
used to sit in the vault beside LB's notes, so "delete my corrections" found one, as a note.
They now live in `vault/.system/`, which `knowledge_vault.notes()` skips like every dot-folder.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

LOG = logging.getLogger("oddball.ledger")

SYSTEM_DIR = ".system"
LEDGERS = ("corrections.md", "reflections.md")


def ledger_path(vault: Path, name: str) -> Path:
    """The ledger's path, moving it out of the vault's top level the first time.

    Args:
        vault: the vault directory.
        name:  the file, e.g. "corrections.md".

    Returns:
        `vault/.system/<name>`. If an old file could not be moved, the old path: rules that
        are still in force in the wrong folder beat rules nobody reads. Never raises.
    """
    old, new = vault / name, vault / SYSTEM_DIR / name
    try:
        if not old.exists():
            return new
        if new.exists():
            LOG.warning("%s exists beside %s — using the second, leaving the first alone",
                        old, new)
            return new
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)
        LOG.info("moved %s to %s", old, new)
        return new
    except OSError:
        LOG.exception("could not move %s; still using it where it is", old)
        return old if old.exists() else new


def read(path: Path) -> str | None:
    """The ledger's text. "" when there is no file yet, **None when it could not be read.**

    The two must not look alike: a writer that takes "could not read" for "empty" writes a
    fresh banner over every rule LB has given.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        LOG.exception("could not read %s", path)
        return None


def write(path: Path, text: str) -> None:
    """Replace the ledger in one step, so a crash half-way leaves the old file whole.

    Raises:
        OSError: if it could not be written. The old file is then untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(text, encoding="utf-8")
    os.replace(scratch, path)
