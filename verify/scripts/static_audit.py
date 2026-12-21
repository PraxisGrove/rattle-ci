#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Static structure, Rattle target attribute, SPDX, and naming hygiene audit."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def fail(msg: str) -> None:
    print(f"::error::{msg}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    root = Path(os.environ.get("GITHUB_WORKSPACE", ".")).resolve()
    mode = os.environ.get("INPUT_MODE", "crate").strip()
    forbid_pat = os.environ.get("INPUT_FORBID_PATTERN", "").strip()
    formal_dir = root / os.environ.get("INPUT_FORMAL_DIR", "formal").strip()

    print(f"[static-audit] workspace={root} mode={mode}")

    for req in ("MODULE.bazel", "BUILD.bazel", "README.md"):
        if not (root / req).is_file():
            fail(f"Missing required file: {req}")

    build_txt = (root / "BUILD.bazel").read_text(encoding="utf-8")
    if "rules_rattle" in build_txt:
        fail("BUILD.bazel uses deprecated placeholder @rules_rattle instead of @rattle//bazel:rules.bzl")

    if not (formal_dir / "antt-project.json").is_file():
        fail(f"Missing AnTT formal verification manifest: {formal_dir}/antt-project.json")
    if not (formal_dir / "src" / "Lib.antt").is_file():
        fail(f"Missing root AnTT formal proof module: {formal_dir}/src/Lib.antt")

    if mode in ("crate", "workspace"):
        rt_files = sorted(
            p for p in root.rglob("*.rt")
            if ".git" not in p.parts and "crates" not in p.parts
        )
        if not rt_files:
            fail("No Rattle (.rt) source files found in repository")
        root_entries = [p for p in rt_files if p.name in ("lib.rt", "main.rt")]
        for entry in root_entries:
            txt = entry.read_text(encoding="utf-8")
            if '#![targets("x86_64-linux")]' not in txt:
                fail(f"{entry.relative_to(root)} is missing #![targets(\"x86_64-linux\")]")

    if forbid_pat:
        rx = re.compile(forbid_pat, re.IGNORECASE)
        for p in root.rglob("*"):
            if not p.is_file() or ".git" in p.parts:
                continue
            try:
                content = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if rx.search(content):
                fail(f"Forbidden coupling pattern '{forbid_pat}' found in {p.relative_to(root)}")

    print("[static-audit] PASSED")


if __name__ == "__main__":
    main()
