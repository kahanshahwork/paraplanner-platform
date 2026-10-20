#!/usr/bin/env python3
"""A backup file inside the app folders must not ship, and must stop the build.

    python build_guard_test.py

WHAT WENT WRONG. build.py copies whole directories (backend\\app), and .bak was
on no list. Three model_router.py backups therefore sat inside the 0.7.5 bundle
and went out to firms inside ParaIQSetup. Nothing complained: the build was
green.

TWO LAYERS ARE CHECKED, because they fail differently:
  1. the copy guard never carries a backup into the bundle;
  2. the build refuses to start while one sits in a folder that ships, so the
     person moves it out instead of it being skipped quietly.

TO PROVE IT CATCHES THE BUG, run it against the old build.py: the suffix and
guard checks fail, and the build-stops check cannot even find the function.
"""
import contextlib
import io
import pathlib
import sys
import tempfile

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name +
          (f"  — {detail}" if detail and not cond else ""))


HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402

print("\n-- the copy guard ------------------------------------------------")
for name in ("model_router.py.bak",
             "model_router.py.20260831-160424.bak",
             "settings.orig", "patch.rej"):
    check(f"{name} is refused", not build._guard(pathlib.Path("app/services") / name))
check("a normal module is still copied", build._guard(pathlib.Path("app/services/model_router.py")))
check("an upper-case .BAK is refused too", not build._guard(pathlib.Path("app/x.BAK")))

tmp = pathlib.Path(tempfile.mkdtemp(prefix="buildguard-"))
src, dst = tmp / "src", tmp / "dst"
(src / "services").mkdir(parents=True)
(src / "services" / "a.py").write_text("x = 1\n")
(src / "services" / "a.py.bak").write_text("x = 0\n")
n = build.copy_tree(src, dst)
check("copy_tree carries the module and not its backup",
      n == 1 and (dst / "services" / "a.py").exists()
      and not (dst / "services" / "a.py.bak").exists())

print("\n-- the build stops on a backup -----------------------------------")
check("find_backups exists", hasattr(build, "find_backups") and hasattr(build, "check_no_backups"))
if hasattr(build, "find_backups"):
    tree = tmp / "tree"
    (tree / "app").mkdir(parents=True)
    (tree / "app" / "ok.py").write_text("1\n")
    check("a clean tree reports nothing", build.find_backups([tree]) == [])
    (tree / "app" / "m.py.20260904-120634.bak").write_text("old\n")
    (tree / "app" / "__pycache__").mkdir()
    (tree / "app" / "__pycache__" / "skipped.bak").write_text("x\n")
    found = build.find_backups([tree])
    check("a dated backup is found", [f.name for f in found] == ["m.py.20260904-120634.bak"],
          str([f.name for f in found]))
    check("a missing folder is not an error", build.find_backups([tmp / "nope"]) == [])

    repo = tmp / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "scripts").mkdir(parents=True)
    (repo / "frontend" / "dist").mkdir(parents=True)
    saved = build.REPO
    build.REPO = repo
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            build.check_no_backups()
        check("a clean repo passes", True)

        (repo / "backend" / "app" / "r.py.bak").write_text("old\n")
        err = io.StringIO()
        code = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                build.check_no_backups()
        except SystemExit as exc:
            code = exc.code
        check("a backup stops the build", code == 1, f"exit code {code}")
        check("and the message names the file", "r.py.bak" in err.getvalue())
        check("and says where to put it", "paraiq-archive" in err.getvalue())
    finally:
        build.REPO = saved

print("\n-- wired into the build ------------------------------------------")
main_src = pathlib.Path(build.__file__).read_text(encoding="utf-8")
body = main_src[main_src.index("def main()"):]
check("main() runs the check before anything is cleared",
      "check_no_backups()" in body
      and body.index("check_no_backups()") < body.index("clear_previous()"))

check("main() runs the tests before anything is cleared",
      "run_preflight()" in body
      and body.index("run_preflight()") < body.index("clear_previous()"))
check("and --skip-tests is the only way past them",
      '"--skip-tests" in sys.argv' in main_src and "preflight.py" in main_src)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
