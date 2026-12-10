"""Build Finder Quick Actions (right-click > Quick Actions) for pdfodactyl.

    python3 macos/make_quick_actions.py            # writes macos/Schnellaktionen/*.workflow
    python3 macos/make_quick_actions.py --install  # also copies them to ~/Library/Services

The actions call this checkout's pdfodactyl with its full path, because
Finder does not load your shell settings. Run the script again if you move
the project folder.
"""

from __future__ import annotations

import argparse
import plistlib
import shlex
import shutil
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
OUT = HERE / "Schnellaktionen"
SERVICES = Path.home() / "Library" / "Services"

PRELUDE = """\
# pdfodactyl Quick Action, made by macos/make_quick_actions.py
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PDFODACTYL={exe}
LOG="$HOME/Library/Logs/pdfodactyl.log"
mkdir -p "$HOME/Library/Logs"

melde() {{
  /usr/bin/osascript - "$1" <<'APPLESCRIPT'
on run argv
  display dialog (item 1 of argv) with title "pdfodactyl" buttons {{"OK"}} default button 1
end run
APPLESCRIPT
}}

if [ ! -x "$PDFODACTYL" ]; then
  melde "pdfodactyl wurde nicht gefunden: $PDFODACTYL — bitte macos/make_quick_actions.py erneut ausführen."
  exit 1
fi
{{ echo; echo "=== $(date '+%Y-%m-%d %H:%M:%S') {title}"; printf '%s\\n' "$@"; }} >> "$LOG"
"""

ACTIONS = {
    "Schwärzen": """\
# Opens the review page for the selected PDFs. Ends when you click Finish
# on the page or close its tab.
if ! "$PDFODACTYL" review "$@" >> "$LOG" 2>&1; then
  melde "Das hat nicht geklappt. Details stehen in $LOG"
fi
""",
    "Schwärzen (bekannte Lieferanten)": """\
# Blacks out documents from known suppliers right away; the rest opens on the
# review page. Shows a summary at the end.
OUT="$HOME/Library/Logs/pdfodactyl-batch.txt"
"$PDFODACTYL" batch "$@" > "$OUT" 2>&1
cat "$OUT" >> "$LOG"
SUMMARY=$(grep -v -e '^Review page:' -e '^When you are done' "$OUT" | head -40)
melde "${SUMMARY:-Keine PDFs gefunden.}"
""",
    "Auf persönliche Daten prüfen": """\
# Lists everything in the selected PDFs that could identify someone.
REPORT="$HOME/Library/Logs/pdfodactyl-pruefung.txt"
"$PDFODACTYL" check "$@" > "$REPORT" 2>&1
cat "$REPORT" >> "$LOG"
if [ "$(wc -l < "$REPORT")" -le 25 ]; then
  melde "$(cat "$REPORT")"
else
  open -e "$REPORT"
fi
""",
}


def _info_plist(title: str) -> dict:
    return {
        "NSServices": [
            {
                "NSBackgroundColorName": "background",
                "NSIconName": "NSActionTemplate",
                "NSMenuItem": {"default": title},
                "NSMessage": "runWorkflowAsService",
                "NSRequiredContext": {"NSApplicationIdentifier": "com.apple.finder"},
                "NSSendFileTypes": ["com.adobe.pdf", "public.folder"],
            }
        ]
    }


def _document(script: str) -> dict:
    params = {"CheckedForUserDefaultShell": True, "COMMAND_STRING": script, "inputMethod": 1, "shell": "/bin/zsh", "source": ""}
    names = ["inputMethod", "CheckedForUserDefaultShell", "source", "COMMAND_STRING", "shell"]
    defaults = [0, False, "", "", "/bin/sh"]
    action = {
        "ActionBundlePath": "/System/Library/Automator/Run Shell Script.action",
        "ActionName": "Run Shell Script",
        "ActionParameters": params,
        "AMAccepts": {"Container": "List", "Optional": True, "Types": ["com.apple.cocoa.string"]},
        "AMActionVersion": "2.0.3",
        "AMApplication": ["Automator"],
        "AMParameterProperties": {k: {} for k in params},
        "AMProvides": {"Container": "List", "Types": ["com.apple.cocoa.string"]},
        "arguments": {
            str(i): {"default value": d, "name": n, "required": "0", "type": "0", "uuid": str(i)}
            for i, (n, d) in enumerate(zip(names, defaults))
        },
        "BundleIdentifier": "com.apple.RunShellScript",
        "CanShowSelectedItemsWhenRun": False,
        "CanShowWhenRun": True,
        "Category": ["AMCategoryUtilities"],
        "CFBundleVersion": "2.0.3",
        "Class Name": "RunShellScriptAction",
        "conversionLabel": 0,
        "InputUUID": str(uuid.uuid4()).upper(),
        "isViewVisible": 1,
        "Keywords": ["Shell", "Script", "Command", "Run", "Unix"],
        "location": "309.000000:305.000000",
        "nibPath": "/System/Library/Automator/Run Shell Script.action/Contents/Resources/Base.lproj/main.nib",
        "OutputUUID": str(uuid.uuid4()).upper(),
        "UnlocalizedApplications": ["Automator"],
        "UUID": str(uuid.uuid4()).upper(),
    }
    return {
        "actions": [{"action": action, "isViewVisible": 1}],
        "AMApplicationBuild": "534",
        "AMApplicationVersion": "2.10",
        "AMDocumentVersion": "2",
        "connectors": {},
        "workflowMetaData": {
            "applicationBundleIDsByPath": {},
            "applicationPaths": [],
            "inputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "outputTypeIdentifier": "com.apple.Automator.nothing",
            "presentationMode": 15,
            "processesInput": False,
            "serviceApplicationBundleID": "com.apple.finder",
            "serviceInputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "serviceOutputTypeIdentifier": "com.apple.Automator.nothing",
            "serviceProcessesInput": False,
            "systemImageName": "NSActionTemplate",
            "useAutomaticInputType": False,
            "workflowTypeIdentifier": "com.apple.Automator.servicesMenu",
        },
    }


def build(exe: Path, out: Path = OUT) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    made = []
    for title, body in ACTIONS.items():
        bundle = out / f"{title}.workflow"
        if bundle.exists():
            shutil.rmtree(bundle)
        contents = bundle / "Contents"
        contents.mkdir(parents=True)
        script = PRELUDE.format(exe=shlex.quote(str(exe)), title=title) + "\n" + body
        with open(contents / "Info.plist", "wb") as f:
            plistlib.dump(_info_plist(title), f)
        with open(contents / "document.wflow", "wb") as f:
            plistlib.dump(_document(script), f)
        made.append(bundle)
    return made


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--install", action="store_true", help=f"also copy the actions to {SERVICES}")
    parser.add_argument("--exe", type=Path, default=PROJECT / ".venv" / "bin" / "pdfodactyl", help="pdfodactyl to call")
    args = parser.parse_args()
    if not args.exe.exists():
        print(f"warning: {args.exe} does not exist yet (see README: Install)")
    made = build(args.exe.resolve() if args.exe.exists() else args.exe)
    for bundle in made:
        print(f"made {bundle}")
    if args.install:
        SERVICES.mkdir(parents=True, exist_ok=True)
        for bundle in made:
            target = SERVICES / bundle.name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(bundle, target)
            print(f"installed {target}")
        print("Right-click a PDF in Finder > Quick Actions. If they don't show up yet, log out and back in.")


if __name__ == "__main__":
    main()
