"""Command line: pdfodactyl [review|batch|check|init|suppliers] ..."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, config, redact
from .session import Session

COMMANDS = {"review", "batch", "check", "init", "suppliers"}


def collect(paths: list[str]) -> list[Path]:
    """PDF files from the arguments; folders are searched one level deep."""
    out: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() == ".pdf" and not f.name.startswith("."))
        elif p.is_file():
            out.append(p)
        else:
            print(f"Not found: {p}", file=sys.stderr)
    pdfs = []
    for f in out:
        if redact.is_output(f):
            print(f"Skipping {f.name}: it is already a blacked-out copy.")
        elif f.suffix.lower() != ".pdf":
            print(f"Skipping {f.name}: not a PDF.")
        else:
            pdfs.append(f.resolve())
    return pdfs


def _profile_hint() -> None:
    prof = config.load_profile()
    if prof.empty:
        print(
            "Note: no profile with your own details yet, so only general patterns are used.\n"
            "      Run `pdfodactyl init` and fill in your names, addresses and phone numbers.\n"
        )


def cmd_review(args: argparse.Namespace) -> int:
    pdfs = collect(args.paths)
    if not pdfs:
        print("No PDFs to review.")
        return 1
    _profile_hint()
    from .server import serve

    print(f"Reading {len(pdfs)} document{'s' if len(pdfs) != 1 else ''}...")
    session = Session(pdfs, args.out)
    serve(session, port=args.port, open_browser=not args.no_browser)
    done = [d for d in session.docs if d.done]
    for d in done:
        print(f"{'✓' if d.report and d.report.ok else '!'} {d.out}")
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    pdfs = collect(args.paths)
    if not pdfs:
        print("No PDFs found.")
        return 1
    _profile_hint()
    session = Session(pdfs, args.out)
    to_review = []
    for d in session.docs:
        a = d.analysis
        if a is None:
            print(f"✕ {d.path.name}: {d.error}")
            continue
        if a.supplier is None:
            print(f"? {d.path.name}: supplier not known yet, needs a review")
            to_review.append(d.path)
            continue
        if a.warnings:
            print(f"? {d.path.name}: {a.warnings[0]}")
            to_review.append(d.path)
            continue
        report = session.apply_all_enabled(d)
        mark = "✓" if report.ok else "!"
        print(f"{mark} {d.path.name} → {d.out.name}  ({a.supplier.name})")
        if d.name_removed:
            print(f"    file name: left out {', '.join(repr(x) for x in d.name_removed)}")
        for c in report.checks:
            if not c.ok:
                print(f"    ✕ {c.name}: {c.detail}")
        for w in report.warnings:
            print(f"    ! {w}")
        if not report.ok:
            to_review.append(d.path)
    if to_review and not args.no_review:
        print(f"\nOpening the review page for {len(to_review)} document(s)...")
        from .server import serve

        serve(Session(to_review, args.out), port=args.port, open_browser=not args.no_browser)
    elif to_review:
        print(f"\n{len(to_review)} document(s) need a review: pdfodactyl review " + " ".join(f'"{p}"' for p in to_review))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    pdfs = [p for raw in args.paths for p in ([Path(raw)] if Path(raw).is_file() else collect([raw]))]
    prof = config.load_profile()
    sups = config.load_suppliers()
    if prof.empty:
        print("(No profile set up, so your own details are not looked for. Run `pdfodactyl init`.)\n")
    worst = 0
    for p in pdfs:
        findings = redact.audit(p, prof, sups)
        print(f"{p.name}: {'nothing found' if not findings else f'{len(findings)} finding(s)'}")
        for f in findings:
            print(f"  - {f}")
        worst = max(worst, 1 if findings else 0)
    return worst


def cmd_init(args: argparse.Namespace) -> int:
    path, created = config.init_profile()
    print(("Created " if created else "Your profile is at ") + str(path))
    print("Open it in a text editor and fill in your details.")
    return 0


def cmd_suppliers(args: argparse.Namespace) -> int:
    sups = config.load_suppliers()
    if not sups:
        print(f"No suppliers remembered yet ({config.suppliers_dir()}).")
        return 0
    for s in sups:
        ids = ", ".join(sorted(s.match.vat_ids | s.match.domains | s.match.emails)) or "-"
        print(f"{s.name}  [{s.path}]\n    recognised by: {ids}\n    {len(s.zones)} areas, {len(s.always)} texts")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdfodactyl",
        description="Black out personal and supplier details in PDF quotes and invoices.",
        epilog="Shortcut: `pdfodactyl FILE...` is the same as `pdfodactyl review FILE...`.",
    )
    parser.add_argument("--version", action="version", version=f"pdfodactyl {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def outputs(p: argparse.ArgumentParser) -> None:
        p.add_argument("paths", nargs="+", help="PDF files or folders")
        p.add_argument("--out", type=Path, help="folder for the blacked-out copies (default: next to each original)")
        p.add_argument("--port", type=int, default=0, help="port for the review page (default: any free port)")
        p.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")

    r = sub.add_parser("review", help="mark and black out documents in your browser")
    outputs(r)
    r.set_defaults(func=cmd_review)
    b = sub.add_parser("batch", help="black out documents from known suppliers; review the rest")
    outputs(b)
    b.add_argument("--no-review", action="store_true", help="only process known suppliers, don't open the review page")
    b.set_defaults(func=cmd_batch)
    c = sub.add_parser("check", help="list everything in a PDF that could identify someone")
    c.add_argument("paths", nargs="+")
    c.set_defaults(func=cmd_check)
    i = sub.add_parser("init", help="create your profile file")
    i.set_defaults(func=cmd_init)
    s = sub.add_parser("suppliers", help="list the suppliers remembered so far")
    s.set_defaults(func=cmd_suppliers)
    return parser


def main(argv: list[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in and args_in[0] not in COMMANDS and not args_in[0].startswith("-"):
        args_in.insert(0, "review")
    args = build_parser().parse_args(args_in)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
