# Copyright (c) 2018-2026, Eduardo Rodrigues and Henry Schreiner.
#
# Distributed under the 3-clause BSD license, see accompanying file LICENSE
# or https://github.com/scikit-hep/decaylanguage for details.

"""Command-line validation for EvtGen ``.dec`` files."""

from __future__ import annotations

import argparse
import os
import re
import sys
import warnings
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from lark.exceptions import (
    UnexpectedCharacters,
    UnexpectedEOF,
    UnexpectedToken,
)

from .dec import DecFileParser, DecFileWarning


@dataclass(frozen=True)
class DiagnosticRule:
    """
    A selectable EvtGen ``.dec`` file validation diagnostic.

    Helper class meant for internal use.
    """

    code: str
    name: str
    description: str


@dataclass(frozen=True)
class Diagnostic:
    """
    One validation finding for an EvtGen ``.dec`` decay file.

    Helper class meant for internal use.
    """

    code: str
    name: str
    path: Path
    message: str
    line: int | None = None
    column: int | None = None
    source_line: str | None = None


# The available validation diagnostic rules

DLP001 = DiagnosticRule(
    "DLP001",
    "parse-error",
    "The file could not be read or parsed by DecFileParser.",
)
DLW001 = DiagnosticRule(
    "DLW001",
    "duplicate-decay",
    "A particle has multiple Decay blocks; only the first is retained.",
)
DLW002 = DiagnosticRule(
    "DLW002",
    "duplicate-cdecay",
    "A particle has multiple CDecay statements; only the first is retained.",
)
DLW003 = DiagnosticRule(
    "DLW003",
    "decay-cdecay-conflict",
    "A particle is defined with both Decay and CDecay; CDecay is ignored.",
)
DLW004 = DiagnosticRule(
    "DLW004",
    "missing-cdecay-source",
    "A CDecay statement has no corresponding Decay source.",
)
DLW005 = DiagnosticRule(
    "DLW005",
    "self-conjugate-cdecay",
    "A CDecay statement targets a self-conjugate particle.",
)
DLW006 = DiagnosticRule(
    "DLW006",
    "missing-copydecay-source",
    "A CopyDecay statement references a missing Decay source.",
)
DLW007 = DiagnosticRule(
    "DLW007",
    "redundant-charge-conjugate-decay",
    "An explicit Decay block mirrors another Decay block up to charge conjugation and can be replaced with CDecay.",
)
DLW010 = DiagnosticRule(
    "DLW010",
    "misconfigured-alias",
    "An Alias statement is misleading/misconfigured.",
)
DLW011 = DiagnosticRule(
    "DLW011",
    "misconfigured-chargeconj",
    "A ChargeConj statement is misleading/misconfigured.",
)
DLW012 = DiagnosticRule(
    "DLW012",
    "self-conjugate-chargeconj",
    "A ChargeConj statement targets a non-alias self-conjugate particle.",
)
DLW999 = DiagnosticRule(
    "DLW999",
    "parser-warning",
    "An otherwise unclassified warning emitted by DecFileParser.",
)

DIAGNOSTIC_RULES = (
    DLP001,
    DLW001,
    DLW002,
    DLW003,
    DLW004,
    DLW005,
    DLW006,
    DLW007,
    DLW010,
    DLW011,
    DLW012,
    DLW999,
)
_RULES_BY_CODE = {rule.code: rule for rule in DIAGNOSTIC_RULES}
_DEFAULT_MAX_DIAGNOSTICS = 100


class Style:
    """
    Provide printing style for EvtGen ``.dec`` file validation diagnostics.

    Helper class meant for internal use.
    """

    def __init__(self, use_color: bool) -> None:
        self.use_color = use_color

    def color(self, text: str, code: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def fail(self, text: str) -> str:
        return self.color(text, "31")

    def ok(self, text: str) -> str:
        return self.color(text, "32")

    def bold(self, text: str) -> str:
        return self.color(text, "1")

    def muted(self, text: str) -> str:
        return self.color(text, "2")


def validate_files(
    paths: Iterable[Path],
    *,
    ignore: Iterable[str] = (),
    additional_decay_models: Iterable[str] = (),
) -> list[Diagnostic]:
    """Validate EvtGen ``.dec`` decay files and return non-ignored diagnostics."""

    ignored = tuple(ignore)
    additional_models = tuple(additional_decay_models)
    diagnostics: list[Diagnostic] = []
    for path in _iter_decay_files(paths):
        diagnostics.extend(
            diagnostic
            for diagnostic in _validate_file(path, additional_models)
            if not _is_ignored(diagnostic.code, ignored)
        )
    return diagnostics


def _iter_decay_files(paths: Iterable[Path]) -> Iterable[Path]:
    for path in paths:
        if path.is_dir():
            yield from sorted(
                item for item in path.rglob("*") if item.suffix.lower() == ".dec"
            )
        else:
            yield path


def _validate_file(
    path: Path,
    additional_decay_models: Iterable[str],
) -> list[Diagnostic]:
    if not path.is_file():
        return [
            Diagnostic(
                code=DLP001.code,
                name=DLP001.name,
                path=path,
                message="file does not exist or is not a regular file",
            )
        ]
    caught_warnings: list[warnings.WarningMessage]
    try:
        # DecFileParser reports recoverable validation issues as warnings.
        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            parser = DecFileParser(path)
            parser.load_additional_decay_models(*additional_decay_models)
            parser.parse(check_redundant_cdecays=True)
    except Exception as exc:  # noqa: BLE001
        return [_diagnostic_from_exception(path, exc)]

    return [_diagnostic_from_warning(path, warning) for warning in caught_warnings]


def _diagnostic_from_exception(path: Path, exc: Exception) -> Diagnostic:
    source_path = getattr(exc, "path", None)
    if source_path is not None:
        path = Path(source_path)
    line = getattr(exc, "line", None)
    column = getattr(exc, "column", None)
    source_line = None
    is_eof = isinstance(exc, UnexpectedEOF) or (
        isinstance(exc, UnexpectedToken) and exc.token.type == "$END"
    )
    if isinstance(line, int) or is_eof:
        try:
            # Keep parse-error output useful even when the parser gives only
            # location attributes on the exception.
            source_lines = path.read_text(encoding="utf_8").splitlines()
            if is_eof:
                # The parser appends a separator newline to each file.
                # Point EOF diagnostics at the original input, including empty files.
                line = max(len(source_lines), 1)
                source_line = source_lines[-1] if source_lines else ""
                column = len(source_line) + 1
            elif isinstance(line, int) and line > 0:
                source_line = source_lines[line - 1]
        except Exception:  # noqa: BLE001
            source_line = None

    if isinstance(exc, (UnexpectedToken, UnexpectedEOF, UnexpectedCharacters)):
        message = _format_syntax_error(exc)
    else:
        message_lines = str(exc).strip().splitlines()
        message = exc.__class__.__name__
        if message_lines:
            message += f": {message_lines[0]}"

    return Diagnostic(
        code=DLP001.code,
        name=DLP001.name,
        path=path,
        message=message,
        line=line if isinstance(line, int) else None,
        column=column if isinstance(column, int) else None,
        source_line=source_line,
    )


def _format_syntax_error(
    exc: UnexpectedToken | UnexpectedEOF | UnexpectedCharacters,
) -> str:
    """Translate Lark input failures and expected terminals into decfile syntax."""
    expected: Iterable[str] = ()
    if isinstance(exc, UnexpectedToken):
        detail = (
            "Unexpected end of file"
            if exc.token.type == "$END"
            else f"Unexpected token {str(exc.token)!r}"
        )
        expected = exc.expected
    elif isinstance(exc, UnexpectedEOF):
        detail = "Unexpected end of file"
        expected = exc.expected
    else:
        detail = f"Unexpected character {exc.char!r}"
        expected = exc.allowed or ()

    # A negative branching fraction fails at the start of a decay line, where
    # many other statements could begin; name the actual problem instead of
    # listing every alternative.
    if "NON_NEGATIVE_NUMBER" in set(expected) and (
        (isinstance(exc, UnexpectedToken) and exc.token.value.startswith("-"))
        or (isinstance(exc, UnexpectedCharacters) and exc.char == "-")
    ):
        return (
            f"{type(exc).__name__}: {detail}; "
            "a branching fraction must be a non-negative number"
        )

    # Literal keywords and punctuation come from the grammar. Only regex
    # terminals and the synthetic EOF token need semantic descriptions.
    token_labels = {
        "$END": "end of file",
        "_NEWLINE": "a newline",
        "SIGNED_NUMBER": "a number",
        "NON_NEGATIVE_NUMBER": "a non-negative number",
        "INT": "an integer",
        "LABEL": "a name",
        "MODEL_NAME": "a registered decay model",
        "LABEL_PYTHIA8_COMMANDS": "a Pythia command",
        "LABEL_LINESHAPE": "a lineshape setting",
        "LABEL_INCLUDE_FACTOR": "a momentum-factor setting",
        "BOOLEAN_INCLUDE_FACTOR": "a yes/no flag",
        "LABEL_CHANGE_MASS": "a mass-limit setting",
    }
    literals = getattr(exc, "terminal_literals", {})
    choices = sorted(
        {
            repr(literals[name]) if name in literals else token_labels.get(name, name)
            for name in expected
        }
    )
    if choices:
        detail += f"; expected {', '.join(choices)}"
    return f"{type(exc).__name__}: {detail}"


def _diagnostic_from_warning(
    path: Path,
    warning: warnings.WarningMessage,
) -> Diagnostic:
    message = _normalize_warning_message(warning)
    category = warning.category
    code = category.code if issubclass(category, DecFileWarning) else DLW999.code
    rule = _RULES_BY_CODE.get(code, DLW999)
    return Diagnostic(
        code=rule.code,
        name=rule.name,
        path=path,
        message=_compact_warning_message(rule, message),
    )


def _normalize_warning_message(warning: warnings.WarningMessage) -> str:
    return " ".join(str(warning.message).split())


def _compact_warning_message(rule: DiagnosticRule, message: str) -> str:
    # Warning text from DecFileParser is user-facing but verbose; keep the
    # diagnostic stable by extracting only the particle names we need.
    if rule is DLW001:
        particles = _search_message(message, r"with 'Decay': (?P<particles>.*?)!")
        if particles is not None:
            return f"duplicate Decay block(s): {particles}; later definitions ignored"
    if rule is DLW002:
        particles = _search_message(message, r"with 'CDecay': (?P<particles>.*?)!")
        if particles is not None:
            return (
                f"duplicate CDecay statement(s): {particles}; later statements ignored"
            )
    if rule is DLW003:
        particles = _search_message(message, r"'CDecay': (?P<particles>.*?)!")
        if particles is not None:
            return f"both Decay and CDecay defined: {particles}; CDecay ignored"
    if rule is DLW004:
        particles = _search_message(message, r"not found: (?P<particles>.*?)\.")
        if particles is not None:
            return f"missing Decay source for CDecay: {particles}"
    if rule is DLW005:
        particle = _search_message(
            message,
            r"self-conjugate particle (?P<particles>.*?)\.",
        )
        if particle is not None:
            return f"CDecay targets self-conjugate particle: {particle}"
    if rule is DLW006:
        particles = _search_message(message, r"not found: (?P<particles>.*?)\.")
        if particles is not None:
            return f"missing Decay source for CopyDecay: {particles}"
    if rule is DLW007:
        match = re.search(
            r"Explicit 'Decay (?P<redundant>.*?)' block is identical up to charge "
            r"conjugation to 'Decay (?P<source>.*?)'\.",
            message,
        )
        if match is not None:
            redundant = match.group("redundant")
            source = match.group("source")
            return (
                f"explicit Decay {redundant} mirrors Decay {source}; "
                f"consider replacing with CDecay {redundant}"
            )
    if rule is DLW010:
        particles = _search_message(message, r"alias names: (?P<particles>.*?)\!")
        if particles is not None:
            return f"Alias statement is misleading/misconfigured: {particles}"
    if rule is DLW011:
        particles = _search_message(message, r"particle names: (?P<particles>.*?)\!")
        if particles is not None:
            return f"ChargeConj statement is misleading/misconfigured: {particles}"
    if rule is DLW012:
        particles = _search_message(
            message,
            r"self-conjugate particles: (?P<particles>.*?)\!",
        )
        if particles is not None:
            return f"ChargeConj targets non-alias self-conjugate particles: {particles}"
    return message


def _search_message(message: str, pattern: str) -> str | None:
    match = re.search(pattern, message)
    if match is None:
        return None
    return match.group("particles")


def _is_ignored(code: str, ignored: Sequence[str]) -> bool:
    return any(code == item or code.startswith(item) for item in ignored)


def _validate_ignore_codes(codes: Iterable[str]) -> list[str]:
    # Accept exact diagnostic codes and family prefixes such as "DLW".
    prefixes = {rule.code[:3] for rule in DIAGNOSTIC_RULES}
    invalid = [
        code for code in codes if code not in _RULES_BY_CODE and code not in prefixes
    ]
    if invalid:
        known = ", ".join(sorted(_RULES_BY_CODE.keys() | prefixes))
        msg = f"unknown diagnostic code(s): {', '.join(invalid)}. Known codes: {known}"
        raise SystemExit(msg)
    return list(codes)


def _use_color(color: str) -> bool:
    if color == "always":
        return True
    if color == "never":
        return False
    return sys.stderr.isatty() and "NO_COLOR" not in os.environ


def _print_diagnostics(
    diagnostics: list[Diagnostic],
    *,
    files: Sequence[Path],
    show_ok: bool,
    color: str,
    max_diagnostics: int,
) -> None:
    style = Style(_use_color(color))
    if diagnostics:
        shown_diagnostics = (
            diagnostics if max_diagnostics == 0 else diagnostics[:max_diagnostics]
        )
        sys.stderr.write(
            style.fail(
                style.bold(
                    f"DecayLanguage: {len(diagnostics)} diagnostic(s) in "
                    f"{len({diagnostic.path for diagnostic in diagnostics})} file(s)"
                )
            )
            + "\n"
        )
        for diagnostic in shown_diagnostics:
            sys.stderr.write(
                f"{_format_location(diagnostic)}: "
                f"{style.fail(diagnostic.code)} "
                f"{diagnostic.name}: {diagnostic.message}\n"
            )
            if diagnostic.line is not None and diagnostic.source_line is not None:
                source_prefix = f"       {diagnostic.line}: "
                expanded_source_line = diagnostic.source_line.expandtabs()
                sys.stderr.write(
                    style.muted(f"{source_prefix}{expanded_source_line}") + "\n"
                )
                if diagnostic.column is not None:
                    source_before_column = diagnostic.source_line[
                        : max(diagnostic.column - 1, 0)
                    ]
                    # Expand tabs before measuring so the caret aligns with
                    # the rendered source line.
                    pointer = (
                        " " * len(source_prefix)
                        + " " * len(source_before_column.expandtabs())
                        + "^"
                    )
                    sys.stderr.write(style.muted(pointer) + "\n")
        hidden = len(diagnostics) - len(shown_diagnostics)
        if hidden:
            sys.stderr.write(
                style.muted(
                    f"... {hidden} additional diagnostic(s) hidden; "
                    "use --max-diagnostics=0 to show all"
                )
                + "\n"
            )
        stats = ", ".join(
            f"{code}={count}"
            for code, count in sorted(Counter(d.code for d in diagnostics).items())
        )
        sys.stderr.write(style.muted(f"summary: {stats}") + "\n")
        return

    if show_ok:
        sys.stderr.write(style.ok(f"DecayLanguage: {len(files)} file(s) passed") + "\n")


def _format_location(diagnostic: Diagnostic) -> str:
    parts = [_display_path(diagnostic.path)]
    if diagnostic.line is not None:
        parts.append(str(diagnostic.line))
        if diagnostic.column is not None:
            parts.append(str(diagnostic.column))
    return ":".join(parts)


def _display_path(path: Path) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:
        return str(path)


def _print_rules() -> None:
    for rule in DIAGNOSTIC_RULES:
        sys.stdout.write(f"{rule.code} {rule.name}: {rule.description}\n")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate EvtGen decay files with decaylanguage.DecFileParser.",
    )
    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        metavar="CODE",
        help=(
            "ignore a diagnostic code or code prefix, for example DLW004 or DLW; "
            "may be used more than once"
        ),
    )
    parser.add_argument(
        "--additional-decay-model",
        action="append",
        default=[],
        metavar="NAME",
        help="allow an experiment-specific EvtGen decay model name",
    )
    parser.add_argument(
        "--show-ok",
        action="store_true",
        help="print a message when all files pass",
    )
    parser.add_argument(
        "--max-diagnostics",
        type=int,
        default=_DEFAULT_MAX_DIAGNOSTICS,
        metavar="N",
        help=(
            "maximum diagnostics to print before summarising; "
            "use 0 to print all diagnostics"
        ),
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="control colored output",
    )
    parser.add_argument(
        "--list-diagnostics",
        action="store_true",
        help="list available diagnostic codes and exit",
    )
    parser.add_argument(
        "files",
        nargs="*",
        type=Path,
        metavar="PATH",
        help="decay files or directories containing .dec/.DEC files",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.list_diagnostics:
        _print_rules()
        return 0
    if not args.files:
        raise SystemExit("at least one decay file must be provided!")

    ignored = _validate_ignore_codes(args.ignore)
    if args.max_diagnostics < 0:
        raise SystemExit("--max-diagnostics must be non-negative")
    files = list(_iter_decay_files(args.files))
    diagnostics = validate_files(
        files,
        ignore=ignored,
        additional_decay_models=args.additional_decay_model,
    )
    _print_diagnostics(
        diagnostics,
        files=files,
        show_ok=args.show_ok,
        color=args.color,
        max_diagnostics=args.max_diagnostics,
    )
    return 1 if diagnostics else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
