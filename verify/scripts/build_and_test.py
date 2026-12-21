#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Transitive Rattle crate dependency resolver, strict `-D warnings` compiler, and test runner."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run_cmd(cmd: list[str], cwd: Path | None = None) -> None:
    res = subprocess.run(cmd, cwd=cwd)
    if res.returncode != 0:
        sys.exit(res.returncode)


RATTLE_LINUX_STD_SHIM = """
#[allow(dead_code)]
mod linux {
    #[cfg(target_os = "linux")]
    mod ffi {
        unsafe extern "C" {
            pub(super) fn __errno_location() -> *mut i32;
            pub(super) fn clock_gettime(clk_id: i32, tp: *mut u8) -> i32;
            pub(super) fn epoll_create1(flags: i32) -> i32;
            pub(super) fn epoll_ctl(epfd: i32, op: i32, fd: i32, event: *const u8) -> i32;
            pub(super) fn epoll_wait(epfd: i32, events: *mut u8, maxevents: i32, timeout: i32) -> i32;
            pub(super) fn getrandom(buf: *mut u8, buflen: usize, flags: u32) -> isize;
        }
    }

    #[cfg(target_os = "linux")]
    #[inline]
    fn neg_errno() -> isize {
        -(unsafe { *ffi::__errno_location() } as isize)
    }

    #[cfg(target_os = "linux")]
    pub fn clock_gettime(clk_id: u32, ts: &mut [u8; 16]) -> isize {
        let rc = unsafe { ffi::clock_gettime(clk_id as i32, ts.as_mut_ptr()) };
        if rc < 0 { neg_errno() } else { 0 }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn clock_gettime(_clk_id: u32, ts: &mut [u8; 16]) -> isize {
        let dur = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default();
        ts[0..8].copy_from_slice(&(dur.as_secs() as i64).to_le_bytes());
        ts[8..16].copy_from_slice(&(dur.subsec_nanos() as i64).to_le_bytes());
        0
    }

    #[cfg(target_os = "linux")]
    pub fn epoll_create1(flags: u32) -> isize {
        let rc = unsafe { ffi::epoll_create1(flags as i32) };
        if rc < 0 { neg_errno() } else { rc as isize }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn epoll_create1(_flags: u32) -> isize {
        3
    }

    #[cfg(target_os = "linux")]
    pub fn epoll_ctl_add(epfd: u32, op: u32, fd: u32, ev: Option<&[u8; 12]>) -> isize {
        let ptr = ev.map_or(std::ptr::null(), |b| b.as_ptr());
        let rc = unsafe { ffi::epoll_ctl(epfd as i32, op as i32, fd as i32, ptr) };
        if rc < 0 { neg_errno() } else { 0 }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn epoll_ctl_add(_epfd: u32, _op: u32, _fd: u32, _ev: Option<&[u8; 12]>) -> isize {
        0
    }

    #[cfg(target_os = "linux")]
    pub fn epoll_ctl_mod(epfd: u32, op: u32, fd: u32, ev: Option<&[u8; 12]>) -> isize {
        let ptr = ev.map_or(std::ptr::null(), |b| b.as_ptr());
        let rc = unsafe { ffi::epoll_ctl(epfd as i32, op as i32, fd as i32, ptr) };
        if rc < 0 { neg_errno() } else { 0 }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn epoll_ctl_mod(_epfd: u32, _op: u32, _fd: u32, _ev: Option<&[u8; 12]>) -> isize {
        0
    }

    #[cfg(target_os = "linux")]
    pub fn epoll_ctl_del(epfd: u32, op: u32, fd: u32) -> isize {
        let rc = unsafe { ffi::epoll_ctl(epfd as i32, op as i32, fd as i32, std::ptr::null()) };
        if rc < 0 { neg_errno() } else { 0 }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn epoll_ctl_del(_epfd: u32, _op: u32, _fd: u32) -> isize {
        0
    }

    #[cfg(target_os = "linux")]
    pub fn epoll_wait(epfd: u32, buf: &mut [u8], max_events: u32, timeout_ms: u32) -> isize {
        let rc = unsafe {
            ffi::epoll_wait(epfd as i32, buf.as_mut_ptr(), max_events as i32, timeout_ms as i32)
        };
        if rc < 0 { neg_errno() } else { rc as isize }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn epoll_wait(_epfd: u32, _buf: &mut [u8], _max_events: u32, timeout_ms: u32) -> isize {
        if timeout_ms > 0 && timeout_ms < 50 {
            std::thread::sleep(std::time::Duration::from_millis(timeout_ms as u64));
        }
        0
    }

    #[cfg(target_os = "linux")]
    pub fn getrandom(dst: &mut [u8], flags: u32) -> isize {
        let rc = unsafe { ffi::getrandom(dst.as_mut_ptr(), dst.len(), flags) };
        if rc < 0 { neg_errno() } else { rc }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn getrandom(dst: &mut [u8], _flags: u32) -> isize {
        use std::io::Read;
        if let Ok(mut f) = std::fs::File::open("/dev/urandom") {
            if let Ok(n) = f.read(dst) {
                return n as isize;
            }
        }
        -5
    }
}
"""


def strip_rattle_to_rust(src_text: str) -> str:
    # 1. Remove Rattle-only crate/item attributes (#![targets(...)], #![dialect(...)], #![total], #[total])
    #    and lower Rattle's `std::os::linux` syscall module to libc FFI when compiling via `rustc`.
    lines = []
    for line in src_text.splitlines():
        s = line.strip()
        if (
            s.startswith("#![targets(")
            or s.startswith("#![dialect(")
            or s == "#![total]"
            or s == "#[total]"
        ):
            lines.append("")
        elif s == "use std::os::linux;":
            lines.append(RATTLE_LINUX_STD_SHIM)
        else:
            lines.append(line)
    text = "\n".join(lines) + "\n"

    # 2. Strip Plain-Rattle `requires { ... }` / `ensures { ... }` contract blocks if `#![total]` was used
    out = []
    i = 0
    n = len(text)
    kw_rx = re.compile(r"\b(requires|ensures)\s*\{")
    while i < n:
        m = kw_rx.search(text, i)
        if not m:
            out.append(text[i:])
            break
        # Verify keyword is not inside a string or comment line
        line_start = text.rfind("\n", 0, m.start()) + 1
        prefix = text[line_start:m.start()].lstrip()
        if prefix.startswith("//"):
            out.append(text[i:m.end()])
            i = m.end()
            continue
        out.append(text[i:m.start()])
        brace_idx = text.find("{", m.start())
        depth = 0
        j = brace_idx
        while j < n:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        i = j
    return "".join(out)


def stage_rt_tree(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for p in src_dir.rglob("*.rt"):
        rel = p.relative_to(src_dir).with_suffix(".rs")
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(strip_rattle_to_rust(p.read_text(encoding="utf-8")), encoding="utf-8")


def parse_module_deps(module_bazel: Path) -> tuple[str, list[str], dict[str, tuple[str, str]], dict[str, str]]:
    txt = module_bazel.read_text(encoding="utf-8")
    mod_m = re.search(r'module\s*\(\s*name\s*=\s*"([^"]+)"', txt)
    mod_name = mod_m.group(1) if mod_m else module_bazel.parent.name.replace("-", "_")

    deps = []
    for m in re.finditer(r'bazel_dep\s*\(\s*name\s*=\s*"([^"]+)"', txt):
        d = m.group(1)
        if d not in ("rattle", "rules_rattle"):
            deps.append(d)

    git_overrides: dict[str, tuple[str, str]] = {}
    for m in re.finditer(
        r'git_override\s*\(\s*module_name\s*=\s*"([^"]+)"\s*,\s*commit\s*=\s*"([^"]+)"\s*,\s*remote\s*=\s*"([^"]+)"',
        txt,
        re.DOTALL,
    ):
        git_overrides[m.group(1)] = (m.group(3), m.group(2))

    local_overrides: dict[str, str] = {}
    for m in re.finditer(
        r'local_path_override\s*\(\s*module_name\s*=\s*"([^"]+)"\s*,\s*path\s*=\s*"([^"]+)"',
        txt,
        re.DOTALL,
    ):
        if m.group(1) != "rattle":
            local_overrides[m.group(1)] = m.group(2)

    return mod_name, deps, git_overrides, local_overrides


class CrateResolver:
    def __init__(self, work_dir: Path, root_dir: Path) -> None:
        self.work_dir = work_dir
        self.src_cache = work_dir / "repos"
        self.rlib_dir = work_dir / "rlibs"
        self.stage_dir = work_dir / "staged"
        self.src_cache.mkdir(parents=True, exist_ok=True)
        self.rlib_dir.mkdir(parents=True, exist_ok=True)
        self.stage_dir.mkdir(parents=True, exist_ok=True)

        self.root_dir = root_dir
        _, _, self.root_git, self.root_local = parse_module_deps(root_dir / "MODULE.bazel")
        self.built_rlibs: dict[str, Path] = {}
        self.visiting: set[str] = set()

    def fetch_repo(self, mod_name: str, git_hint: tuple[str, str] | None) -> Path:
        if mod_name in self.root_local:
            local_p = (self.root_dir / self.root_local[mod_name]).resolve()
            if local_p.is_dir():
                return local_p
        dest = self.src_cache / mod_name
        if dest.is_dir():
            return dest
        if git_hint is not None:
            remote, commit = git_hint
        elif mod_name in self.root_git:
            remote, commit = self.root_git[mod_name]
        else:
            pkg_dash = mod_name.replace("_", "-")
            remote = f"https://github.com/PraxisGrove/{pkg_dash}.git"
            commit = ""

        if not commit:
            run_cmd(["git", "clone", "--depth", "1", remote, str(dest)])
        else:
            dest.mkdir(parents=True, exist_ok=True)
            run_cmd(["git", "init", "-q"], cwd=dest)
            run_cmd(["git", "remote", "add", "origin", remote], cwd=dest)
            run_cmd(["git", "fetch", "--depth", "1", "origin", commit], cwd=dest)
            run_cmd(["git", "checkout", "-q", "FETCH_HEAD"], cwd=dest)
        return dest

    def ensure_rlib(self, mod_name: str, repo_dir: Path | None = None, git_hint: tuple[str, str] | None = None) -> Path:
        if mod_name in self.built_rlibs:
            return self.built_rlibs[mod_name]
        if mod_name in self.visiting:
            raise RuntimeError(f"Dependency cycle detected at {mod_name}")
        self.visiting.add(mod_name)

        cdir = repo_dir if repo_dir is not None else self.fetch_repo(mod_name, git_hint)
        _, deps, git_ov, _ = parse_module_deps(cdir / "MODULE.bazel")
        extern_args: list[str] = []
        for dep in deps:
            dep_rlib = self.ensure_rlib(dep, None, git_ov.get(dep))
            extern_args.extend(["--extern", f"{dep}={dep_rlib}"])

        staged = self.stage_dir / mod_name
        stage_rt_tree(cdir / "src", staged)
        out_rlib = self.rlib_dir / f"lib{mod_name}.rlib"
        run_cmd(
            [
                "rustc",
                "--edition",
                "2024",
                "-D",
                "warnings",
                "-L",
                str(self.rlib_dir),
                *extern_args,
                "--crate-type",
                "rlib",
                "--crate-name",
                mod_name,
                str(staged / "lib.rs"),
                "-o",
                str(out_rlib),
            ]
        )
        self.visiting.remove(mod_name)
        self.built_rlibs[mod_name] = out_rlib
        return out_rlib


def main() -> None:
    root = Path(os.environ.get("GITHUB_WORKSPACE", ".")).resolve()
    mode = os.environ.get("INPUT_MODE", "crate").strip()
    work = Path(tempfile.mkdtemp(prefix="rattle-ci-build-"))
    try:
        resolver = CrateResolver(work, root)
        mod_name, deps, git_ov, local_ov = parse_module_deps(root / "MODULE.bazel")

        if mode == "stdx":
            print(f"[build-and-test] Verifying all {len(deps)} submodules in rattle-stdx...")
            for idx, dep in enumerate(deps, 1):
                sub_dir = (root / local_ov[dep]).resolve()
                resolver.ensure_rlib(dep, sub_dir)
                # Also compile & run each submodule's unit tests!
                _, sub_deps, _, _ = parse_module_deps(sub_dir / "MODULE.bazel")
                ext = []
                for sd in sub_deps:
                    ext.extend(["--extern", f"{sd}={resolver.built_rlibs[sd]}"])
                test_bin = work / f"test_{dep}"
                run_cmd(
                    [
                        "rustc",
                        "--edition",
                        "2024",
                        "-D",
                        "warnings",
                        "-L",
                        str(resolver.rlib_dir),
                        *ext,
                        "--test",
                        str(resolver.stage_dir / dep / "lib.rs"),
                        "-o",
                        str(test_bin),
                    ]
                )
                print(f"[{idx}/{len(deps)}] Running tests for {dep}...")
                run_cmd([str(test_bin)])
            print(f"[build-and-test] All {len(deps)} rattle-stdx crates built and passed tests!")
            return

        extern_args: list[str] = []
        for dep in deps:
            rlib = resolver.ensure_rlib(dep, None, git_ov.get(dep))
            extern_args.extend(["--extern", f"{dep}={rlib}"])

        # Optional local verified_kernel subpackage (for multi-target workspaces)
        if (root / "verified_kernel" / "src" / "lib.rt").is_file():
            vk_staged = resolver.stage_dir / "verified_kernel"
            stage_rt_tree(root / "verified_kernel" / "src", vk_staged)
            vk_rlib = resolver.rlib_dir / "libverified_kernel.rlib"
            run_cmd(
                [
                    "rustc",
                    "--edition",
                    "2024",
                    "-D",
                    "warnings",
                    "--crate-type",
                    "rlib",
                    "--crate-name",
                    "verified_kernel",
                    str(vk_staged / "lib.rs"),
                    "-o",
                    str(vk_rlib),
                ]
            )
            extern_args.extend(["--extern", f"verified_kernel={vk_rlib}"])

        crate_name = "exchange_core" if mode == "workspace" else mod_name
        staged_root = resolver.stage_dir / crate_name
        stage_rt_tree(root / "src", staged_root)

        test_bin = work / f"{crate_name}_test"
        run_cmd(
            [
                "rustc",
                "--edition",
                "2024",
                "-D",
                "warnings",
                "-L",
                str(resolver.rlib_dir),
                *extern_args,
                "--test",
                str(staged_root / "lib.rs"),
                "-o",
                str(test_bin),
            ]
        )
        run_cmd([str(test_bin)])

        lib_rlib = resolver.rlib_dir / f"lib{crate_name}.rlib"
        run_cmd(
            [
                "rustc",
                "--edition",
                "2024",
                "-D",
                "warnings",
                "-L",
                str(resolver.rlib_dir),
                *extern_args,
                "--crate-type",
                "rlib",
                "--crate-name",
                crate_name,
                str(staged_root / "lib.rs"),
                "-o",
                str(lib_rlib),
            ]
        )

        if (staged_root / "main.rs").is_file():
            bin_out = work / "app_binary"
            run_cmd(
                [
                    "rustc",
                    "--edition",
                    "2024",
                    "-D",
                    "warnings",
                    "-L",
                    str(resolver.rlib_dir),
                    *extern_args,
                    "--extern",
                    f"{crate_name}={lib_rlib}",
                    str(staged_root / "main.rs"),
                    "-o",
                    str(bin_out),
                ]
            )
            run_cmd([str(bin_out), "--help"])

        print(f"[build-and-test] PASSED ({crate_name})")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
