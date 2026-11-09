#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""An ending thread leaves the in-process server's thread table on every
build that has the server.

server.c defines unregister_inprocess_thread when it runs the server
in-process (WINE_INPROCESS_SERVER, which it defines itself on PS5), and
pthread_exit_wrapper in thread.c calls it (patch 0882). The two files are
preprocessed apart, so the call must be compiled exactly when the definition
is: with __PROSPERO__ and without it. Before patch 1008 thread.c tested only
WINE_INPROCESS_SERVER, which it never sees on PS5: the call was compiled
out, and the 1024-entry table filled with threads that had ended.

Both files are whole only after the series, so this runs when the pinned
Wine checkout is present (PROSPERO_WINE_SOURCE or .deps/wine/source, as for
test_wine_root_directory.py) and is skipped otherwise."""
from pathlib import Path
import os
import re
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "wine/patches"
WINE_COMMIT = "490f6d5dcbb2a5047345b8af88d114bbcaad69a8"
THREAD_C = "dlls/ntdll/unix/thread.c"
SERVER_C = "dlls/ntdll/unix/server.c"
CALL = "unregister_inprocess_thread();"
DEFINITION = "void unregister_inprocess_thread(void)"


def wine_source():
    candidates = [Path(os.environ["PROSPERO_WINE_SOURCE"])] if os.environ.get("PROSPERO_WINE_SOURCE") else []
    candidates.append(ROOT / ".deps/wine/source")
    for candidate in candidates:
        if (candidate / THREAD_C).is_file():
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


def preprocess(text, defines):
    """Only the conditionals: includes are dropped, so nothing else is defined."""
    text = "\n".join(line for line in text.splitlines() if not re.match(r"\s*#\s*(include|pragma)\b", line))
    command = shlex.split(os.environ.get("CC", "cc")) + ["-E", "-P", "-x", "c", "-"] + [f"-D{d}" for d in defines]
    return subprocess.run(command, input=text, capture_output=True, text=True, check=True).stdout


def main():
    source = wine_source()
    if source is None:
        print("wine thread exit skipped: needs the pinned Wine source")
        return 0
    thread_c = patched(source, THREAD_C)
    server_c = patched(source, SERVER_C)
    assert not re.search(r"^\s*#\s*define\s+WINE_INPROCESS_SERVER\b", thread_c, re.M), \
        "thread.c defines WINE_INPROCESS_SERVER itself; the model below no longer holds"
    exit_wrapper = function(thread_c, "static DECLSPEC_NORETURN void pthread_exit_wrapper( int status )")
    assert CALL in exit_wrapper
    # server.c up to the end of the function, as server.c sees it.
    end = server_c.index(DEFINITION)
    end = server_c.index("#endif", end) + len("#endif")
    for defines in (["__PROSPERO__"], []):
        called = CALL in preprocess(exit_wrapper, defines)
        defined = DEFINITION in preprocess(server_c[:end], defines)
        assert called == defined, (defines, called, defined)
    assert CALL in preprocess(exit_wrapper, ["__PROSPERO__"])
    print("wine thread exit passed: pthread_exit_wrapper leaves the in-process server's table on PS5, "
          "and the call is compiled exactly when server.c defines it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
