"""Your profile and the remembered suppliers, stored as TOML files.

    ~/.config/pdfodactyl/
      profile.toml          your own details
      suppliers/*.toml      one file per supplier

Set PDFODACTYL_HOME to use a different folder.
"""

from __future__ import annotations

import os
import re
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .textindex import compact, fold, phone_digits, tokens

PROFILE_TEMPLATE = """\
# pdfodactyl profile: your own details.
# Everything listed here is blacked out wherever it appears, in every document.
# Write each entry the way it is printed on one line; spelling of umlauts,
# upper/lower case and punctuation do not matter.

# Each name is matched as a whole and word by word ("Musterfrau" alone is found too).
names = []

# One entry per printed line, e.g. "Musterweg 5" and "12345 Musterstadt".
# Add the building site if it differs from your home address.
addresses = []

# Any formatting works: "0171 2345678" also finds "+49 (0)171-234 56 78".
phones = []

emails = []
ibans = []

# Anything else that identifies you: plot numbers, customer numbers, ...
other = []

# Text that should never be blacked out, even if a rule would match it.
keep = []
"""

FREEMAIL = {
    "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "gmx.at", "web.de", "t-online.de",
    "outlook.com", "outlook.de", "hotmail.com", "hotmail.de", "live.de", "icloud.com", "me.com",
    "yahoo.com", "yahoo.de", "freenet.de", "posteo.de", "mailbox.org", "aol.com", "arcor.de",
}


def home() -> Path:
    env = os.environ.get("PDFODACTYL_HOME")
    return Path(env).expanduser() if env else Path.home() / ".config" / "pdfodactyl"


def profile_path() -> Path:
    return home() / "profile.toml"


def suppliers_dir() -> Path:
    return home() / "suppliers"


# -- profile -------------------------------------------------------------------


@dataclass
class Profile:
    names: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    ibans: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    path: Path | None = None

    @property
    def empty(self) -> bool:
        return not (self.names or self.addresses or self.phones or self.emails or self.ibans or self.other)

    def phrases(self) -> list[str]:
        """Text values matched as token sequences."""
        out = list(self.names) + list(self.addresses) + list(self.emails) + list(self.other)
        for name in self.names:
            out += [t for t in name.split() if len(tokens(t)) == 1 and len(tokens(t)[0]) >= 3]
        return out

    def contains(self, text: str) -> bool:
        """Does this text include any of your details?"""
        stream = " " + " ".join(tokens(text)) + " "
        for p in self.phrases():
            t = tokens(p)
            if t and (" " + " ".join(t) + " ") in stream:
                return True
        digits = phone_digits(text)
        if any(phone_digits(p) and phone_digits(p) in digits for p in self.phones):
            return True
        c = compact(text)
        return any(compact(i) and compact(i) in c for i in self.ibans)

    def owns_identifier(self, value: str) -> bool:
        v = fold(value)
        return any(fold(e) == v or fold(e).endswith("@" + v) for e in self.emails) or any(
            compact(i) == compact(value) for i in self.ibans
        )


def load_profile() -> Profile:
    path = profile_path()
    if not path.exists():
        return Profile(path=path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    p = Profile(path=path)
    for key in ("names", "addresses", "phones", "emails", "ibans", "other", "keep"):
        value = data.get(key, [])
        setattr(p, key, [str(v) for v in value] if isinstance(value, list) else [str(value)])
    return p


def init_profile() -> tuple[Path, bool]:
    path = profile_path()
    if path.exists():
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PROFILE_TEMPLATE, encoding="utf-8")
    return path, True


# -- suppliers -----------------------------------------------------------------


@dataclass
class Zone:
    label: str
    pages: str | list[int]  # "all" | "first" | "last" | "rest" | [1-based page numbers]
    rect: list[float]

    def applies_to(self, page: int, page_count: int) -> bool:
        p = self.pages
        if p == "all":
            return True
        if p == "first":
            return page == 0
        if p == "last":
            return page == page_count - 1
        if p == "rest":
            return page > 0
        if isinstance(p, list):
            return (page + 1) in p
        return False


@dataclass
class Identifiers:
    """Things that identify the sender of a document."""

    vat_ids: set[str] = field(default_factory=set)
    ibans: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)  # full addresses, only for free-mail providers
    domains: set[str] = field(default_factory=set)

    def add_email(self, email: str) -> None:
        email = email.lower().strip(".,;:")
        domain = email.rsplit("@", 1)[-1]
        if domain in FREEMAIL:
            self.emails.add(email)
        else:
            self.domains.add(domain)

    def as_dict(self) -> dict[str, list[str]]:
        return {k: sorted(getattr(self, k)) for k in ("vat_ids", "ibans", "emails", "domains") if getattr(self, k)}


@dataclass
class Supplier:
    name: str
    slug: str
    match: Identifiers = field(default_factory=Identifiers)
    zones: list[Zone] = field(default_factory=list)
    always: list[str] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    path: Path | None = None

    def score(self, ids: Identifiers) -> int:
        return (
            3 * len(self.match.vat_ids & ids.vat_ids)
            + 3 * len(self.match.ibans & ids.ibans)
            + 2 * len(self.match.emails & ids.emails)
            + len(self.match.domains & ids.domains)
        )

    def to_toml(self) -> str:
        def q(v: str) -> str:
            return json.dumps(v, ensure_ascii=False)  # a JSON string is a valid TOML basic string

        def strings(values) -> str:
            items = sorted(set(values), key=fold)
            if not items:
                return "[]"
            return "[\n" + "".join(f"    {q(v)},\n" for v in items) + "]"

        out = [
            f"# pdfodactyl supplier: {self.name}",
            "# [match]   identifiers that recognise this supplier's documents",
            "# [[zones]] fixed areas in PDF points: x0, y0, x1, y1 from the top left corner",
            "#           pages = \"all\", \"first\", \"last\", \"rest\" or a list like [2, 3]",
            "# [text]    always = blacked out wherever found; keep = never blacked out",
            "",
            f"name = {q(self.name)}",
            "",
            "[match]",
        ]
        for key, values in self.match.as_dict().items():
            out.append(f"{key} = {strings(values)}")
        for z in self.zones:
            pages = q(z.pages) if isinstance(z.pages, str) else "[" + ", ".join(str(int(n)) for n in z.pages) + "]"
            rect = ", ".join(f"{v:.1f}" for v in z.rect)
            out += ["", "[[zones]]", f"label = {q(z.label)}", f"pages = {pages}", f"rect = [{rect}]"]
        out += ["", "[text]", f"always = {strings(self.always)}", f"keep = {strings(self.keep)}", ""]
        return "\n".join(out)


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")
    return s or "supplier"


def load_suppliers() -> list[Supplier]:
    out = []
    d = suppliers_dir()
    if not d.is_dir():
        return out
    for path in sorted(d.glob("*.toml")):
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            print(f"warning: skipping {path}: {exc}")
            continue
        m = data.get("match", {})
        ids = Identifiers(
            vat_ids={compact(v) for v in m.get("vat_ids", [])},
            ibans={compact(v) for v in m.get("ibans", [])},
            emails={v.lower() for v in m.get("emails", [])},
            domains={v.lower() for v in m.get("domains", [])},
        )
        zones = [
            Zone(z.get("label", "Area"), z.get("pages", "all"), [float(v) for v in z["rect"]])
            for z in data.get("zones", [])
            if "rect" in z and len(z["rect"]) == 4
        ]
        text = data.get("text", {})
        out.append(
            Supplier(
                name=data.get("name", path.stem),
                slug=path.stem,
                match=ids,
                zones=zones,
                always=list(text.get("always", [])),
                keep=list(text.get("keep", [])),
                path=path,
            )
        )
    return out


def find_supplier(ids: Identifiers, suppliers: list[Supplier]) -> Supplier | None:
    best, best_score = None, 0
    for s in suppliers:
        sc = s.score(ids)
        if sc > best_score:
            best, best_score = s, sc
    return best


def save_supplier(s: Supplier) -> Path:
    d = suppliers_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = s.path or d / f"{s.slug}.toml"
    if s.path is None:
        n = 2
        while path.exists():
            path = d / f"{s.slug}-{n}.toml"
            n += 1
    path.write_text(s.to_toml(), encoding="utf-8")
    s.path = path
    return path
