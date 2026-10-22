"""
The Inno script, checked before a 90 MB build finds the problem.

    python iss_test.py

WHY. A wrapped Pascal string whose continuation begins with #13#10 fails the
compile with "Unknown preprocessor directive" — Inno's preprocessor reads a
leading hash as a directive and #13 is not one. The error names the character
code, not the wrapping, which is why it reads as nonsense. It cost a full
rebuild to discover, and there were TWO of them: the second was in the
uninstall message and would have failed the very next compile.
"""
import pathlib
import re
import sys

DIRECTIVES = {"define", "undef", "include", "if", "ifdef", "ifndef", "elif",
              "else", "endif", "error", "pragma", "expr", "emit", "sub",
              "endsub", "for", "dim", "file"}

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok   " if cond else "  FAIL ") + name +
          (f"  — {detail}" if detail and not cond else ""))


iss = pathlib.Path(__file__).with_name("paraplanner.iss")
text = iss.read_text(encoding="utf-8")
lines = text.splitlines()

# The product name, AppId, folders and port come from the generated channel.iss,
# not from the script, so the name checks below look at the two together - the way
# the compiler sees them.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import channel_iss                                       # noqa: E402
generated = channel_iss.render(channel_iss._channel.load())
combined = generated + "\n" + text

print("\n-- the preprocessor trap ------------------------------------")
bad = []
for i, line in enumerate(lines, 1):
    stripped = line.lstrip()
    if stripped.startswith("#"):
        word = re.split(r"\W+", stripped[1:], 1)[0].lower()
        if word not in DIRECTIVES:
            bad.append(f"line {i}: {stripped[:60]}")
check("no line begins with a non-directive '#'", not bad, "; ".join(bad))

print("\n-- the pieces the build needs -------------------------------")
for needed in ["[Setup]", "[Files]", "[Icons]", "[Run]", "[Dirs]", "[Code]"]:
    check(f"{needed} section present", needed in text)

check("the bundle is the source",
      'Source: "build\\Paraplanner\\*"' in text)
check("an icon is set", "SetupIconFile=" in text)
check("the data folder is writable by users",
      "Permissions: users-modify" in text)
check("the firewall rule is private-profile only",
      "profile=private" in text and "profile=public" not in text)
check("the uninstaller does not delete client data",
      "{#DataDir}" in text and "Type: filesandordirs; Name: \"{#DataDir}\"" not in text)

print("\n-- names -----------------------------------------------------")
m = re.search(r'#define\s+AppName\s+"([^"]+)"', combined)
check("AppName is set", bool(m), "")
if m:
    # "ParaIQ" for the live app, "ParaIQ DEMO" for the demo app.
    check(f"AppName starts with ParaIQ (found '{m.group(1)}')", m.group(1).startswith("ParaIQ"))
pub = re.search(r'#define\s+AppPublisher\s+"([^"]+)"', text)
check("AppPublisher is set", bool(pub))
if pub:
    # Shown in Add/Remove Programs and on the SmartScreen prompt, so a demo
    # firm name left in here is the one place a wrong name looks careless.
    check("AppPublisher is not leftover demo data",
          pub.group(1) not in ("Bridge Point Consultancy", "Elevate Consultancy",
                              "SET_YOUR_COMPANY_NAME"),
          f"still says '{pub.group(1)}'")

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  -", f)
sys.exit(1 if FAIL else 0)
