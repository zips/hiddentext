"""hiddentext: find invisible characters in text before it reaches an LLM.

Text can carry characters that people cannot see but models can read. The
best known trick, "ASCII smuggling", hides a whole instruction in Unicode
tag characters: it is invisible in a web page, an email or a pull request,
and a language model reads it as plain words. Zero-width characters and
direction overrides are used the same way, or to slip past keyword filters.

    import hiddentext
    report = hiddentext.scan(document)
    if report.findings:
        document = hiddentext.clean(document)

Standard library only. The source is plain ASCII: every special character
is written as a code point number, so nothing is hidden in this file either.
"""

from __future__ import annotations

import sys
import unicodedata
from dataclasses import dataclass, field

__version__ = "0.1.0"

# (first code point, last code point, kind, description)
_RANGES: list[tuple[int, int, str, str]] = [
    (0xE0000, 0xE007F, "tag", "Unicode tag character (can spell hidden ASCII text)"),
    (0x200B, 0x200B, "zero-width", "zero width space"),
    (0x200C, 0x200C, "zero-width", "zero width non-joiner"),
    (0x200D, 0x200D, "zero-width", "zero width joiner"),
    (0x2060, 0x2060, "zero-width", "word joiner"),
    (0xFEFF, 0xFEFF, "zero-width", "zero width no-break space (byte order mark)"),
    (0x00AD, 0x00AD, "zero-width", "soft hyphen"),
    (0x180E, 0x180E, "zero-width", "Mongolian vowel separator"),
    (0x202A, 0x202E, "bidi", "text direction override"),
    (0x2066, 0x2069, "bidi", "text direction isolate"),
    (0x200E, 0x200F, "bidi", "text direction mark"),
    (0x061C, 0x061C, "bidi", "Arabic letter mark"),
    (0x2061, 0x2064, "invisible", "invisible math operator"),
    (0x115F, 0x1160, "invisible", "Hangul filler"),
    (0x3164, 0x3164, "invisible", "Hangul filler"),
    (0xFFA0, 0xFFA0, "invisible", "halfwidth Hangul filler"),
    (0xFE00, 0xFE0F, "variation", "variation selector"),
    (0xE0100, 0xE01EF, "variation", "variation selector supplement"),
    (0xFFF9, 0xFFFB, "invisible", "interlinear annotation mark"),
]

KINDS = ("tag", "zero-width", "bidi", "invisible", "variation", "control")
_ALLOWED_CONTROLS = {0x09, 0x0A, 0x0D}  # tab, line feed, carriage return
_ZWJ, _VS16 = 0x200D, 0xFE0F


def classify(char: str) -> tuple[str, str] | None:
    """Return (kind, description) if the character is invisible or a control, else None."""
    code = ord(char)
    for first, last, kind, description in _RANGES:
        if first <= code <= last:
            return kind, description
    if code not in _ALLOWED_CONTROLS and unicodedata.category(char) == "Cc":
        return "control", "control character"
    return None


def _is_emoji_part(char: str) -> bool:
    return unicodedata.category(char) in ("So", "Sk") or 0x1F000 <= ord(char) <= 0x1FAFF


@dataclass
class Finding:
    kind: str
    description: str
    line: int
    column: int
    """Position of the first character of the run, counting from 1."""
    count: int
    codes: str
    """The code points, for example "U+200B"; long runs are shortened."""
    decoded: str = ""
    """For tag characters: the hidden ASCII text they spell."""


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    @property
    def hidden_text(self) -> list[str]:
        """Every message that was spelled out in tag characters."""
        return [f.decoded for f in self.findings if f.decoded]

    def counts(self) -> dict[str, int]:
        """How many characters of each kind were found."""
        out: dict[str, int] = {}
        for finding in self.findings:
            out[finding.kind] = out.get(finding.kind, 0) + finding.count
        return out


def _expected(text: str, index: int) -> bool:
    """Joiners and variation selectors are legitimate inside emoji and some scripts; do not flag those."""
    code = ord(text[index])
    before = text[index - 1] if index else ""
    after = text[index + 1] if index + 1 < len(text) else ""
    if code == _VS16:
        return bool(before) and classify(before) is None and not before.isspace()
    if code == _ZWJ and before and after and (_is_emoji_part(before) or ord(before) == _VS16) and _is_emoji_part(after):
        return True
    if code in (0x200C, _ZWJ):
        # Persian, Arabic and Indic scripts use joiners between letters and marks as ordinary spelling.
        letters = bool(before and after) and all(unicodedata.category(c)[0] in "LM" for c in (before, after))
        return letters and not (before.isascii() and after.isascii())
    if code == 0xFEFF:
        return index == 0  # a byte order mark at the very start of a file is normal
    return False


def scan(text: str, allow: tuple[str, ...] = ()) -> Report:
    """List the invisible characters in ``text``, grouped into runs.

    ``allow`` names kinds to ignore, for example ("variation",). Joiners and
    variation selectors that are part of an emoji or of ordinary spelling in
    scripts that need them are not reported.
    """
    unknown = set(allow) - set(KINDS)
    if unknown:
        raise ValueError(f"unknown kind: {', '.join(sorted(unknown))}. Known kinds: {', '.join(KINDS)}")
    report = Report()
    line, column = 1, 1
    run: list[str] = []
    run_info: tuple[str, str, int, int] | None = None

    def flush() -> None:
        nonlocal run, run_info
        if run_info:
            kind, description, at_line, at_column = run_info
            codes = " ".join(f"U+{ord(c):04X}" for c in run[:6]) + (" ..." if len(run) > 6 else "")
            decoded = "".join(chr(ord(c) - 0xE0000) for c in run if 0xE0020 <= ord(c) <= 0xE007E) if kind == "tag" else ""
            report.findings.append(Finding(kind, description, at_line, at_column, len(run), codes, decoded))
        run, run_info = [], None

    for index, char in enumerate(text):
        found = classify(char)
        if found and found[0] not in allow and not _expected(text, index):
            if run_info and run_info[0] != found[0]:
                flush()
            if not run_info:
                run_info = (found[0], found[1], line, column)
            run.append(char)
        else:
            flush()
        if char == "\n":
            line, column = line + 1, 1
        else:
            column += 1
    flush()
    return report


def clean(text: str, allow: tuple[str, ...] = ()) -> str:
    """Return ``text`` without the characters ``scan`` would report."""
    unknown = set(allow) - set(KINDS)
    if unknown:
        raise ValueError(f"unknown kind: {', '.join(sorted(unknown))}. Known kinds: {', '.join(KINDS)}")
    out = []
    for index, char in enumerate(text):
        found = classify(char)
        if not (found and found[0] not in allow and not _expected(text, index)):
            out.append(char)
    return "".join(out)


USAGE = "usage: hiddentext [file ...] [--clean] [--allow KIND[,KIND]]   (reads standard input when no file is given)"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    allow: tuple[str, ...] = ()
    cleaning = False
    files: list[str] = []
    try:
        while args:
            arg = args.pop(0)
            if arg == "--allow":
                allow = tuple(kind for kind in args.pop(0).split(",") if kind)
            elif arg == "--clean":
                cleaning = True
            elif arg.startswith("--"):
                raise IndexError
            else:
                files.append(arg)
        scan("", allow)
        if cleaning and len(files) > 1:
            raise IndexError
    except (IndexError, ValueError):
        print(USAGE, file=sys.stderr)
        return 2

    found_any = False
    for name in files or ["-"]:
        try:
            text = sys.stdin.read() if name == "-" else open(name, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError) as error:
            print(f"hiddentext: {name}: {error}", file=sys.stderr)
            return 2
        report = scan(text, allow)
        found_any = found_any or bool(report.findings)
        if cleaning:
            sys.stdout.write(clean(text, allow))
        label = "<stdin>" if name == "-" else name
        for f in report.findings:
            line = f"{label}:{f.line}:{f.column}: {f.count} x {f.description} ({f.codes})"
            if f.decoded:
                line += f" hidden text: {f.decoded!r}"
            print(line, file=sys.stderr if cleaning else sys.stdout)
    return 1 if found_any and not cleaning else 0


if __name__ == "__main__":
    raise SystemExit(main())
