#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Patch 1009's IsBadReadPtr and IsBadWritePtr in a PS5 title: the range is
checked with VirtualQuery and never read.

bad_by_query and its access masks are taken from the patched
dlls/kernel32/virtual.c and built on the host against a model of
VirtualQuery over a table of regions. Every address in the model is one
the host has not mapped, so reading any of them would crash the test, as
reading execute-only memory ends a PS5 title. The answers: committed and
readable (or writable) in every region a range spans is FALSE; execute-only,
reserved, PAGE_NOACCESS, a guard page, an address VirtualQuery does not know
and a range that wraps are TRUE. Each region is queried once. The two
exports keep their zero-size and NULL answers and take this path only in a
title.

virtual.c is whole only after the series, so this runs when the pinned Wine
checkout is present (PROSPERO_WINE_SOURCE or .deps/wine/source, as for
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
VIRTUAL_C = "dlls/kernel32/virtual.c"

HARNESS = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
typedef int BOOL;
typedef long LONG;
typedef uint32_t DWORD;
typedef uintptr_t UINT_PTR;
typedef size_t SIZE_T;
#define TRUE 1
#define FALSE 0
#define PAGE_NOACCESS 0x01
#define PAGE_READONLY 0x02
#define PAGE_READWRITE 0x04
#define PAGE_WRITECOPY 0x08
#define PAGE_EXECUTE 0x10
#define PAGE_EXECUTE_READ 0x20
#define PAGE_EXECUTE_READWRITE 0x40
#define PAGE_EXECUTE_WRITECOPY 0x80
#define PAGE_GUARD 0x100
#define MEM_COMMIT 0x1000
#define MEM_RESERVE 0x2000
typedef struct {
    void *BaseAddress, *AllocationBase;
    DWORD AllocationProtect;
    SIZE_T RegionSize;
    DWORD State, Protect, Type;
} MEMORY_BASIC_INFORMATION;

/* Low addresses the host never maps: a read of any of them faults. */
static const struct { UINT_PTR base; DWORD state, protect; } regions[] = {
    { 0x1000, MEM_COMMIT, PAGE_READWRITE },
    { 0x2000, MEM_COMMIT, PAGE_EXECUTE_READ },
    { 0x3000, MEM_COMMIT, PAGE_EXECUTE },        /* execute-only */
    { 0x4000, MEM_RESERVE, PAGE_NOACCESS },
    { 0x5000, MEM_COMMIT, PAGE_READWRITE | PAGE_GUARD },
    { 0x6000, MEM_COMMIT, PAGE_READONLY },
    { 0x7000, MEM_COMMIT, PAGE_NOACCESS },
    { 0x8000, MEM_COMMIT, PAGE_EXECUTE_WRITECOPY },
};
enum { REGION = 0x1000, REGIONS = sizeof(regions) / sizeof(regions[0]) };
static unsigned queries[REGIONS];

static SIZE_T VirtualQuery(const void *address, MEMORY_BASIC_INFORMATION *info, SIZE_T size)
{
    UINT_PTR at = (UINT_PTR)address;
    assert(size == sizeof(*info));
    for (unsigned i = 0; i < REGIONS; i++)
        if (at >= regions[i].base && at < regions[i].base + REGION) {
            queries[i]++;
            info->BaseAddress = info->AllocationBase = (void *)regions[i].base;
            info->RegionSize = REGION;
            info->State = regions[i].state;
            info->Protect = regions[i].protect;
            return sizeof(*info);
        }
    return 0;
}

#define CODE
CODE

static BOOL check(UINT_PTR at, UINT_PTR size, DWORD access)
{
    BOOL bad;
    for (unsigned i = 0; i < REGIONS; i++) queries[i] = 0;
    bad = bad_by_query((const void *)at, size, access);
    for (unsigned i = 0; i < REGIONS; i++) assert(queries[i] <= 1);
    return bad;
}

int main(void)
{
    assert(!check(0x1000, 0x100, READ_ACCESS) && !check(0x1000, REGION, READ_ACCESS));
    assert(!check(0x1f00, 0x200, READ_ACCESS));                 /* read-write, then read-execute */
    assert(check(0x2f00, 0x200, READ_ACCESS));                  /* runs into execute-only */
    assert(check(0x3000, 1, READ_ACCESS) && check(0x3800, 0x10, WRITE_ACCESS));
    assert(check(0x4000, 1, READ_ACCESS));                      /* reserved */
    assert(check(0x5000, 1, READ_ACCESS) && check(0x5000, 1, WRITE_ACCESS));   /* guard page */
    assert(!check(0x6000, REGION, READ_ACCESS) && check(0x6000, 1, WRITE_ACCESS));
    assert(check(0x7000, 1, READ_ACCESS));                      /* PAGE_NOACCESS */
    assert(!check(0x8000, 0x10, WRITE_ACCESS) && !check(0x8000, 0x10, READ_ACCESS));
    assert(check(0x8f00, 0x200, READ_ACCESS));                  /* runs past what VirtualQuery knows */
    assert(check(0x9000, 1, READ_ACCESS));
    assert(check(UINTPTR_MAX - 0xf, 0x100, READ_ACCESS));       /* wraps */
    assert(!check(0x1000, 0x1000, WRITE_ACCESS) && check(0x2000, 1, WRITE_ACCESS));
    puts("ok");
    return 0;
}
"""


def wine_source():
    candidates = [Path(os.environ["PROSPERO_WINE_SOURCE"])] if os.environ.get("PROSPERO_WINE_SOURCE") else []
    candidates.append(ROOT / ".deps/wine/source")
    for candidate in candidates:
        if (candidate / VIRTUAL_C).is_file():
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


def macro(source, name):
    """A #define, with its continuation lines."""
    match = re.search(r"^#define " + name + r"\b.*?(?<!\\)\n", source, re.M | re.S)
    assert match, name
    return match.group(0)


def main():
    source = wine_source()
    if source is None:
        print("wine bad pointer checks skipped: needs the pinned Wine source")
        return 0
    virtual_c = patched(source, VIRTUAL_C)
    for export, mask in (("BOOL WINAPI IsBadReadPtr( LPCVOID ptr, UINT_PTR size )", "READ_ACCESS"),
                         ("BOOL WINAPI IsBadWritePtr( LPVOID ptr, UINT_PTR size )", "WRITE_ACCESS")):
        body = function(virtual_c, export)
        order = ["if (!size) return FALSE;", "if (!ptr) return TRUE;",
                 f"if (query_only()) return bad_by_query( ptr, size, {mask} );", "__TRY"]
        positions = [body.find(line) for line in order]
        assert -1 not in positions and positions == sorted(positions), export
    query_only = function(virtual_c, "static BOOL query_only(void)")
    assert 'L"WINE_PS5_NTDLL_DIR"' in query_only
    code = macro(virtual_c, "READ_ACCESS") + macro(virtual_c, "WRITE_ACCESS") + \
        function(virtual_c, "static BOOL bad_by_query( const void *ptr, UINT_PTR size, DWORD access )")
    with tempfile.TemporaryDirectory() as directory:
        program = Path(directory) / "bad_ptr.c"
        binary = Path(directory) / "bad_ptr"
        program.write_text(HARNESS.replace("#define CODE\nCODE\n", code + "\n"))
        cc = shlex.split(os.environ.get("CC", "cc"))
        cflags = shlex.split(os.environ.get("CFLAGS", "-O2 -Wall -Wextra -Werror"))
        subprocess.run(cc + cflags + ["-std=c11", str(program), "-o", str(binary)], check=True)
        assert subprocess.run([str(binary)], capture_output=True, text=True, check=True).stdout == "ok\n"
    print("wine bad pointer checks passed: in a PS5 title IsBadReadPtr and IsBadWritePtr ask VirtualQuery "
          "and never read the range; execute-only, reserved, guard, unknown and wrapping ranges are bad")
    return 0


if __name__ == "__main__":
    sys.exit(main())
