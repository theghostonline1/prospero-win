#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Patch 1010: every change and walk of a wininet handle's list of children
holds children_cs.

Threads add children to one parent (InternetConnect, HttpOpenRequest) while
others close them, and invalidate_handle walks the list. Upstream Wine adds
with list_add_head and walks with nothing held; a program making many
requests at once crashed walking a list another thread was changing. This
checks the patched sources: the only list_add_head on a children list is
add_child_object's, under the lock; invalidate_handle walks under the lock;
WININET_Release takes an object off its parent's list under the lock before
it invalidates it; and every object's entry starts as an empty list, so
taking it off twice is harmless. A race cannot be shown on demand on the
host, so this is a contract on the source, as the other Wine contract suites
are.

The files are whole only after the series, so this runs when the pinned
Wine checkout is present (PROSPERO_WINE_SOURCE or .deps/wine/source, as for
test_wine_root_directory.py) and is skipped otherwise."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "wine/patches"
WINE_COMMIT = "490f6d5dcbb2a5047345b8af88d114bbcaad69a8"
FILES = ["dlls/wininet/ftp.c", "dlls/wininet/http.c", "dlls/wininet/internet.c"]
ENTER, LEAVE = "EnterCriticalSection( &children_cs );", "LeaveCriticalSection( &children_cs );"


def wine_source():
    candidates = [Path(os.environ["PROSPERO_WINE_SOURCE"])] if os.environ.get("PROSPERO_WINE_SOURCE") else []
    candidates.append(ROOT / ".deps/wine/source")
    for candidate in candidates:
        if (candidate / FILES[0]).is_file():
            return candidate
    return None


def patched(source, path):
    """The pinned file with every patch of the series that changes it."""
    pristine = subprocess.run(["git", "-C", str(source), "show", f"{WINE_COMMIT}:{path}"],
                              capture_output=True, text=True)
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / path
        target.parent.mkdir(parents=True)
        target.write_text(pristine.stdout if pristine.returncode == 0 else (source / path).read_text())
        touches = re.compile(r"^(diff --git a/|--- a/)" + re.escape(path) + r"\b", re.M)
        for patch in sorted(PATCHES.glob("[0-9][0-9][0-9][0-9]-*.patch")):
            if touches.search(patch.read_text()):
                subprocess.run(["git", "apply", f"--include={path}", str(patch)], cwd=directory, check=True)
        return target.read_text()


def function(source, signature):
    """The definition that starts with signature, through its closing brace."""
    match = re.search(r"^" + re.escape(signature), source, re.M)
    assert match, signature
    end = source.index("\n{", match.start()) + 2
    depth = 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[match.start():end]


def held(body, start, end):
    """[start, end) of body lies between an Enter and the next Leave of children_cs."""
    enter = body.rfind(ENTER, 0, start)
    return enter >= 0 and body.find(LEAVE, enter) >= end


def main():
    source = wine_source()
    if source is None:
        print("wine wininet children skipped: needs the pinned Wine source")
        return 0
    files = {path: patched(source, path) for path in FILES}
    internet = files["dlls/wininet/internet.c"]
    add = function(internet, "void add_child_object( object_header_t *parent, object_header_t *child )")
    adds = [(path, m.start()) for path, text in files.items()
            for m in re.finditer(r"list_add_(head|tail)\(\s*&[^;]*children", text)]
    assert len(adds) == 1 and adds[0][0] == "dlls/wininet/internet.c" and add in internet, adds
    at = add.index("list_add_head")
    assert held(add, at, at + 1)
    invalidate = function(internet, "static void invalidate_handle(object_header_t *info)")
    walks = [m.start() for m in re.finditer(r"LIST_FOR_EACH_ENTRY\w*\(", invalidate)]
    assert walks and all(held(invalidate, w, invalidate.index("}", w)) for w in walks)
    assert "grab_live_object( child )" in invalidate and "WININET_Release( found );" in invalidate
    release = function(internet, "BOOL WININET_Release( object_header_t *info )")
    removed = release.find("list_remove( &info->entry );")
    assert removed >= 0 and held(release, removed, removed + 1)
    assert removed < release.index("invalidate_handle(info);")
    allocate = function(internet, "void *alloc_object(object_header_t *parent, const object_vtbl_t *vtbl, size_t size)")
    assert "list_init(&ret->entry);" in allocate
    print("wine wininet children passed: children lists are changed and walked only under children_cs, "
          "and an object leaves its parent's list before it is invalidated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
