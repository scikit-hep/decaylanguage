# Copyright (c) 2018-2026, Eduardo Rodrigues and Henry Schreiner.
#
# Distributed under the 3-clause BSD license, see accompanying file LICENSE
# or https://github.com/scikit-hep/decaylanguage for details.

"""
Submodule with classes and utilities to deal with and parse .dec decay files.

Basic assumptions
-----------------

1) For standard particle names *not defined* via aliases:
    - Decay modes defined via a 'Decay' statement.
    - Related antiparticle decay modes either defined via a 'CDecay' statement
      or via a 'Decay' statement. The latter option is often used if CP matters.

2) For particle names defined via aliases:
    - Particle decay modes defined as above.
    - Related antiparticle decay modes defined with either options above,
      *but* there needs to be a 'ChargeConj' statement specifying the
      particle-antiparticle match. Typically::

        Alias MyP+ P+
        Alias MyP- P-
        ChargeConj MyP+ MyP-
        Decay MyP+
        ...
        Enddecay
        CDecay MyP-

3) As a consequence, particles that are self-conjugate should not be used
   in 'CDecay' statements, obviously.

4) Decays defined via a 'CopyDecay' statement are simply (deep) copied
   and no copy of the corresponding antiparticle is performed unless explicitly requested
   with another 'CopyDecay' statement.
"""

from __future__ import annotations

import copy
import os
import re
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from functools import cache
from io import StringIO
from itertools import chain, groupby, zip_longest
from pathlib import Path
from typing import Any, Self

from hepunits import GeV
from lark import Lark, Token, Transformer, Tree, Visitor
from lark.exceptions import UnexpectedInput, VisitError
from lark.lexer import TerminalDef
from particle import Particle, ParticleNotFound
from particle.converters import PDG2EvtGenNameMap
from particle.exceptions import MatchingIDNotFound

from .. import data
from ..decay.decay import DecayModeDict, _expand_decay_modes
from ..utils import charge_conjugate_name, evtgen_name_is_particle
from .enums import PhotosEnum, known_decay_models


class DecFileNotParsed(RuntimeError):
    pass


class DecayNotFound(RuntimeError):
    pass


class ParticlePropertyError(RuntimeError):
    """Particle's default property(ies) cannot be obtained from the particle table."""

    def __init__(
        self,
        message: str,
        *,
        particle_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.particle_name = particle_name


class DecayModelError(ValueError):
    """Invalid or ambiguous decay model input, with its source location."""

    def __init__(
        self,
        message: str,
        *,
        model_name: str | None = None,
        line: int | None = None,
        column: int | None = None,
        path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.model_name = model_name
        self.line = line
        self.column = column
        self.path = path


class UnknownDecayModelError(DecayModelError):
    """A model name matches neither a registered model nor a ModelAlias."""

    @classmethod
    def from_token(cls, token: Token) -> Self:
        name = str(token)
        return cls(
            f"Unknown decay model or undefined ModelAlias {name!r}. "
            "Check the spelling or ModelAlias definition. "
            f"Register custom models with load_additional_decay_models({name!r}) "
            f"before parse() or --additional-decay-model={name}. "
            "Standard models belong in known_decay_models: "
            "https://github.com/scikit-hep/decaylanguage/blob/main/src/decaylanguage/dec/enums.py.",
            model_name=name,
            line=token.line,
            column=token.column,
        )


class AmbiguousDecayModelError(DecayModelError):
    """The decay model cannot be distinguished from particles or parameters."""


class InvalidModelAliasError(DecayModelError):
    """A ModelAlias definition cannot be resolved to a registered model."""


class DecFileWarning(UserWarning):
    """Warning emitted while interpreting a parsed decay file."""

    code: str


class DuplicateDecayWarning(DecFileWarning):
    code = "DLW001"


class DuplicateCDecayWarning(DecFileWarning):
    code = "DLW002"


class DecayAndCDecayWarning(DecFileWarning):
    code = "DLW003"


class MissingCDecaySourceWarning(DecFileWarning):
    code = "DLW004"


class SelfConjugateCDecayWarning(DecFileWarning):
    code = "DLW005"


class MissingCopyDecaySourceWarning(DecFileWarning):
    code = "DLW006"


class MisconfiguredAliasWarning(DecFileWarning):
    code = "DLW010"


class MisconfiguredChargeConjWarning(DecFileWarning):
    code = "DLW011"


class SelfChargeConjWarning(DecFileWarning):
    code = "DLW012"


class _BundledDecFileTree(Tree[Token]):  # type: ignore[misc]  # lark is untyped (Any)
    """Marker subclass for a root ``Tree`` parsed with the bundled ``decfile.lark`` grammar.

    In the bundled grammar, top-level statements (``?line``) are inlined as direct
    children of ``start``, ``decayline`` nodes sit directly under ``decay``, and
    ``model`` nodes sit directly under ``decayline``. Tagging the root lets helpers
    inspect ``.children`` directly instead of recursively traversing large decay files.
    """


@cache
def _bundled_decfile_grammar() -> str:
    """Return the cached text of the bundled ``decfile.lark`` grammar."""
    return data.basepath.joinpath("decfile.lark").read_text(encoding="utf-8")


def _words_fast_regex(words: Iterable[str]) -> str:
    """
    Return a regex that matches any of ``words``, with shared prefixes factored
    out. This is faster to match than a plain alternation, and like a
    longest-first alternation it tries longer words first.

    >>> _words_fast_regex(["PHSP", "PHOTOS", "PHSP_CP"])
    'PH(?:OTOS|SP(?:_CP)?)'
    """
    sorted_words = sorted(set(words))
    optional = sorted_words[:1] == [""]
    branches: list[str] = [
        re.escape(first) + _words_fast_regex(word[1:] for word in group)
        for first, group in groupby(sorted_words, key=lambda word: word[:1])
        if first
    ]

    if not branches:
        return ""
    if len(branches) == 1 and not optional:
        return branches[0]

    return f"(?:{'|'.join(branches)})" + ("?" if optional else "")


def _words_simple_regex(words: Iterable[str]) -> str:
    """
    Return a regex that matches any of ``words``, longest first, so the
    longest match wins.
    """
    return "|".join(re.escape(name) for name in sorted(words, key=len, reverse=True))


@cache
def _build_lark_parser(
    grammar: str,
    parser: str,
    lexer: str,
    decay_models: tuple[str, ...],
) -> Lark:
    """
    Build (and cache) a Lark parser for the given grammar and EvtGen decay
    models. Constructing a Lark parser is comparatively expensive, and it only
    depends on the grammar text, the parser/lexer choice and the set of decay
    model names injected into the ``MODEL_NAME`` terminal. Caching on those
    inputs lets repeated ``DecFileParser`` instances reuse a single parser.

    A cached Lark parser is safe to reuse across ``.parse()`` calls: parsing
    produces a fresh tree each time and does not mutate the parser.
    """

    def edit_model_name_terminals(t: TerminalDef) -> None:
        if t.name != "MODEL_NAME":
            return

        # With the case-insensitive flag, more than one branch of the fast
        # regex can match, so it can miss the longest name. Other flags are safe.
        model_names = (
            _words_simple_regex(decay_models)
            if "i" in t.pattern.flags
            else _words_fast_regex(decay_models)
        )

        t.pattern.value = t.pattern.value.replace(
            "MODEL_NAME_PLACEHOLDER", f"(?:{model_names})"
        )

    return Lark(
        grammar,
        parser=parser,
        lexer=lexer,
        edit_terminals=edit_model_name_terminals,
    )


class DecFileParser:
    """
    The class to parse a .dec decay file.

    Example
    -------
    >>> dfp = DecFileParser('my-decay-file.dec')    # doctest: +SKIP
    >>> dfp.parse()    # doctest: +SKIP
    """

    __slots__ = (
        "_additional_decay_models",
        "_dec_file",
        "_dec_file_names",
        "_decay_modes_index",
        "_grammar",
        "_grammar_info",
        "_include_ccdecays",
        "_parsed_dec_file",
        "_parsed_decays",
        "_source_line_ranges",
    )

    def __init__(self, *filenames: str | os.PathLike[str]) -> None:
        """
        Default constructor. Parse one or more .dec decay files.

        Parameters
        ----------
        filenames: non-keyworded variable length argument
            Input .dec decay file name(s).
        """
        self._grammar: str | None = None  # Loaded Lark grammar definition file
        self._grammar_info: dict[str, Any] | None = (
            None  # Name of Lark grammar definition file
        )

        # Name(s) of the input decay file(s)
        self._dec_file: str | None = None  # Content of input file(s)
        # Combined-input line ranges (start, end, path) for error locations.
        self._source_line_ranges: list[tuple[int, int, str]] = []
        if filenames:
            self._dec_file_names = list(filenames)

            stream = StringIO()
            line_offset = 0
            for filename in map(Path, self._dec_file_names):
                # Check input file
                if not filename.is_file():
                    raise FileNotFoundError(f"{str(filename)!r}!")

                with filename.open(encoding="utf_8") as file:
                    content = self._filter_lines(file)
                    self._source_line_ranges.append(
                        (
                            line_offset + 1,
                            line_offset + len(content.splitlines()),
                            str(filename),
                        )
                    )
                    stream.write(content)
                    stream.write("\n")
                    line_offset += content.count("\n") + 1

            stream.seek(0)
            self._dec_file = stream.read()
        else:
            self._dec_file_names = []

        self._parsed_dec_file: Tree | None = None  # Parsed decay file
        # Particle decays found in the decay file
        self._parsed_decays: list[Tree] | None = None
        # Lazily-built index mapping a mother particle name to the tuple of its
        # decay-mode Trees, avoiding repeated linear scans of self._parsed_decays.
        # Invalidated (set to None) whenever self._parsed_decays is modified.
        self._decay_modes_index: dict[str, tuple[Any, ...]] | None = None

        self._additional_decay_models: Iterable[str] | None = (
            None  # Additional decay models not (yet) known to DecayLanguage
        )

        # By default, consider charge-conjugate decays when parsing
        self._include_ccdecays = True

    @staticmethod
    def _filter_lines(lines: Iterable[str]) -> str:
        """
        Filter out intermediate "End" lines (but not "Enddecay" lines),
        which are present in intermediate decay files and would otherwise
        cause a parsing error. The unicode byte-order mark is stripped before
        the check, if present.
        """
        stream = StringIO()
        for line in lines:
            beg = line.lstrip("﻿").lstrip()
            if not (beg.startswith("End") and not beg.startswith("Enddecay")):
                stream.write(line)
            else:
                # Keep token locations aligned with the original source.
                stream.write("\n")
        return stream.getvalue()

    @classmethod
    def from_string(cls, filecontent: str) -> Self:
        """
        Constructor from a .dec decay file provided as a multi-line string.

        Parameters
        ----------
        filecontent: str
            Input .dec decay file content.
        """
        _cls = cls()
        _cls._dec_file_names = ["<dec file input as a string>"]
        # Apply the same intermediate-"End"-line filtering as the file-based
        # constructor, so identical content parses the same way either way.
        _cls._dec_file = _cls._filter_lines(StringIO(filecontent))

        return _cls

    def parse(self, include_ccdecays: bool = True) -> None:
        """
        Parse the given .dec decay file(s) according to the default Lark parser
        and specified options.

        Use the method ``load_additional_decay_models`` before ``parse`` to load decay models
        that might not yet be available in DecayLanguage.

        Parameters
        ----------
        include_ccdecays: boolean, optional, default=True
            Choose whether or not to consider charge-conjugate decays,
            which are specified via "CDecay <MOTHER>".
            Make sure you understand the consequences of ignoring
            charge conjugate decays - you won't have a complete picture otherwise!

        Raises
        ------
        DecayModelError
            A decay model or ModelAlias is unknown, ambiguous, or cyclic.
        """
        # Has a file been parsed already?
        if self._parsed_decays is not None:
            warnings.warn(
                "Input file being re-parsed ...", DecFileWarning, stacklevel=2
            )

        # Override the parsing settings for charge conjugate decays
        self._include_ccdecays = include_ccdecays or False

        # Retrieve all info on the default Lark grammar and its default options,
        # effectively loading it
        opts = self.grammar_info()
        extraopts = {
            k: v
            for k, v in opts.items()
            if k not in ("lark_file", "parser", "lexer", "edit_terminals")
        }

        # Instantiate the Lark parser according to chosen settings.
        # In the common case (no extra grammar options), reuse a cached parser
        # keyed on the grammar text, parser/lexer choice and decay-model names,
        # since building a Lark parser is comparatively expensive.
        grammar = self.grammar()
        if extraopts:
            parser = Lark(
                grammar,
                parser=opts["parser"],
                lexer=opts["lexer"],
                edit_terminals=opts["edit_terminals"],
                **extraopts,
            )
        else:
            parser = _build_lark_parser(
                grammar,
                opts["parser"],
                opts["lexer"],
                self._decay_models_tuple(),
            )
        try:
            parsed_file = parser.parse(self._dec_file)
        except UnexpectedInput as exc:
            # Preserve the active grammar's literal spellings for diagnostics,
            # including custom grammars, without relying on Lark's private state.
            exc.__dict__["terminal_literals"] = {
                terminal.name: terminal.pattern.value
                for terminal in parser.terminals
                if terminal.pattern.type == "str"
            }
            self._set_exception_source(exc)
            raise

        # Tag the root tree when using the unmodified bundled grammar and default
        # Lark options. Because its `?line` rule is inlined and `decay` / `decayline`
        # children sit at fixed depths, downstream helpers can inspect `.children`
        # directly instead of recursively walking every subtree.
        if not extraopts and grammar == _bundled_decfile_grammar():
            parsed_file = _BundledDecFileTree(
                parsed_file.data, parsed_file.children, parsed_file.meta
            )
        self._parsed_dec_file = parsed_file

        # At last, find all particle decays defined in the .dec decay file ...
        self._find_parsed_decays()
        assert self._parsed_decays is not None
        # Resolve model aliases and replace them only in decay trees that actually
        # reference an alias (with custom grammars, every tree is transformed).
        # DecayModelAliasReplacement deep-copies each substituted subtree so later
        # in-place parameter mutations in DecayModelParamValueReplacement do not
        # leak across decay trees.
        try:
            dict_model_aliases = self._resolve_model_aliases()
            needs_replacement = self._check_unresolved_models(set(dict_model_aliases))
            self._parsed_decays = [
                DecayModelAliasReplacement(
                    model_alias_defs=dict_model_aliases
                ).transform(tree)
                if id(tree) in needs_replacement
                else tree
                for tree in self._parsed_decays
            ]
        except VisitError as exc:
            # Expose the actionable input error rather than Lark's transformer
            # wrapper, retaining the model token's location for diagnostics.
            if isinstance(exc.orig_exc, DecayModelError):
                self._set_exception_source(exc.orig_exc)
                raise exc.orig_exc from None
            raise
        except DecayModelError as exc:
            self._set_exception_source(exc)
            raise
        self._decay_modes_index = None

        # Check Alias statements for misleading or misconfigured constructions
        self._check_aliases()

        # Check ChargeConj statements for misleading or misconfigured constructions
        self._check_charge_conjugates()

        # Check whether certain decay model parameters are defined via
        # variable names with actual values provided via 'Define' statements,
        # and perform the replacements name -> value where relevant.
        # Do also a replacement of 'a_float' with a_float.
        replacement = DecayModelParamValueReplacement(
            define_defs=self.dict_definitions()
        )
        direct = isinstance(parsed_file, _BundledDecFileTree)
        for tree in self._parsed_decays:
            if not direct:
                replacement.visit(tree)
                continue
            # Skip the parent particle. Each decay line ends with a model and its optional parameters.
            for line in tree.children[1:]:
                model = line.children[-1]
                if len(model.children) == 2:
                    replacement.model_options(model.children[1])

        # Create on the fly the decays to be copied, if requested
        if self.dict_decays2copy():
            self._add_decays_to_be_copied()

        # Create on the fly the charge conjugate decays, if requested
        if self._include_ccdecays:
            self._add_charge_conjugate_decays()

        # Once all decays are parsed and, if requested, all charge-conjugates are produced,
        # check for duplicates - should in a way be considered a bug in the .dec file!
        self._check_parsed_decays()

    def _set_exception_source(self, exc: Exception) -> None:
        """Translate a combined-input location back to its originating file."""
        line = getattr(exc, "line", None)
        if isinstance(line, int):
            for start, end, path in reversed(self._source_line_ranges):
                if start <= line:
                    # A synthetic separator or EOF belongs to the preceding
                    # file, at most one line beyond its original content.
                    exc.line = min(line, end + 1) - start + 1  # type: ignore[attr-defined]
                    exc.path = path  # type: ignore[attr-defined]
                    break

    def _resolve_model_aliases(self) -> dict[str, list[Token | Tree[Any]]]:
        """Validate all ModelAlias definitions and resolve references between them."""
        assert self._parsed_dec_file is not None
        raw = self._dict_raw_model_aliases()
        resolved: dict[str, list[Token | Tree[Any]]] = {}
        active: list[str] = []

        def resolve(name: str, token: Token) -> list[Token | Tree[Any]]:
            if name in resolved:
                return resolved[name]
            if name in active:
                raise InvalidModelAliasError(
                    f"Cyclic ModelAlias definitions: {' -> '.join([*active, name])}. "
                    "Define the aliases using a registered decay model.",
                    model_name=name,
                    line=token.line,
                    column=token.column,
                )
            active.append(name)
            children = raw[name]
            if isinstance(children[0], Tree):
                target = children[0].children[0]
                assert isinstance(target, Token)
                if str(target) not in raw:
                    raise UnknownDecayModelError.from_token(target)
                if len(children) > 1:
                    raise InvalidModelAliasError(
                        f"ModelAlias {name!r} adds parameters to another ModelAlias. "
                        "Define it using a registered decay model and its parameters directly.",
                        model_name=name,
                        line=target.line,
                        column=target.column,
                    )
                children = resolve(str(target), target)
            active.pop()
            resolved[name] = children
            return children

        for definition in _top_level_trees(self._parsed_dec_file, "model_alias"):
            token = definition.children[0].children[0]
            assert isinstance(token, Token)
            resolve(str(token), token)
        return resolved

    def _check_unresolved_models(self, model_aliases: set[str]) -> set[int]:
        """Validate unresolved model references and identify decay trees needing alias expansion.

        Each decay line's model is checked so that a missing or unregistered model
        name is not silently mistaken for a daughter particle or parameter.

        Returns the object IDs (``id(tree)``) of decay trees that contain at least
        one model-alias reference and therefore need ``DecayModelAliasReplacement``.
        For custom grammars whose tree structure may differ from the bundled
        grammar, every decay tree ID is returned so none are skipped.
        """
        assert self._parsed_decays is not None
        assert self._parsed_dec_file is not None
        direct = isinstance(self._parsed_dec_file, _BundledDecFileTree)
        declared_particles = set(self.dict_aliases()) | {
            str(tree.children[0])
            for tree in _top_level_trees(self._parsed_dec_file, "particle_def")
        }

        def is_particle(token: Token) -> bool:
            return str(token) in declared_particles or evtgen_name_is_particle(
                str(token)
            )

        trees_needing_alias_replacement: set[int] = set()
        for decay in self._parsed_decays:
            # With custom grammars, always mark the tree for alias replacement
            # since wrapper rules may nest `decayline` or `model` nodes deeper.
            needs_replacement = not direct
            for line in _matching_trees(decay, "decayline", direct=direct):
                model = (
                    line.children[-1]
                    if direct
                    else next(_matching_trees(line, "model", direct=False))
                )
                if not isinstance(model.children[0], Tree):
                    continue
                needs_replacement = True
                token = model.children[0].children[0]
                assert isinstance(token, Token)
                # A defined alias has a known boundary, even when daughters
                # include experiment-specific names absent from the PDG table.
                if str(token) in model_aliases:
                    continue
                uncertain = None
                for daughter in line.find_data("particle"):
                    daughter_token = daughter.children[0]
                    assert isinstance(daughter_token, Token)
                    if not is_particle(daughter_token):
                        uncertain = daughter_token
                        break
                if uncertain is not None or is_particle(token):
                    location = uncertain if uncertain is not None else token
                    raise AmbiguousDecayModelError(
                        "Cannot identify the decay model in this decay line. "
                        "A model may be missing or unregistered. "
                        "Check daughter names and ModelAlias definitions. "
                        "Register custom models with load_additional_decay_models(...) "
                        "before parse() or --additional-decay-model=NAME.",
                        line=location.line,
                        column=location.column,
                    )
            if needs_replacement:
                trees_needing_alias_replacement.add(id(decay))
        return trees_needing_alias_replacement

    def grammar(self) -> str:
        """
        Access the internal Lark grammar definition file,
        effectively loading the default grammar with default parsing options
        if no grammar has been loaded before.

        Returns
        -------
        out: str
            The Lark grammar definition file.
        """
        if not self.grammar_loaded:
            self._load_grammar()
        assert self._grammar is not None

        return self._grammar

    def grammar_info(self) -> dict[str, Any]:
        """
        Access the internal Lark grammar definition file name and
        parser options, effectively loading the default grammar
        with default parsing options if no grammar has been loaded before.

        Returns
        -------
        out: dict
            The Lark grammar definition file name and parser options.
        """
        if not self.grammar_loaded:
            self._load_grammar()
        assert self._grammar_info is not None

        return self._grammar_info

    def load_additional_decay_models(self, *models: str) -> None:
        """
        Add one or more EvtGen decay models in addition to the ones already provided via
        ``decaylanguage.dec.enums.known_decay_models``.

        Parameters
        ----------
        models: str
            names of the additional decay models to be considered.
        """
        # The additional models are injected into the grammar terminals when the
        # grammar is loaded (see ``_generate_edit_terminals_callback``). Once the
        # grammar has been loaded, calling this method has no effect, so warn the
        # user that they called it too late.
        if self.grammar_loaded:
            warnings.warn(
                "The grammar has already been loaded; additional decay models "
                "passed to ``load_additional_decay_models`` will be ignored. "
                "Call this method before ``grammar``/``parse``.",
                DecFileWarning,
                stacklevel=2,
            )

        if self._additional_decay_models is None:
            self._additional_decay_models = list(models)
        else:
            # Store a materialized container, not a one-shot iterator that would
            # be exhausted the first time the grammar callback consumes it.
            self._additional_decay_models = [
                *self._additional_decay_models,
                *models,
            ]

    def _load_grammar(
        self,
        filename: str = "decfile.lark",
        parser: str = "lalr",
        lexer: str = "auto",
        **options: Any,
    ) -> None:
        """
        Load the default Lark grammar definition file with default parser and lexer.

        Parameters
        ----------
        filename: str, optional, default='decfile.lark'
            The Lark grammar file name.
        parser: str, optional, default='lalr'
            The Lark parser engine name.
        lexer: str, optional, default='auto'
            The Lark parser lexer mode to use. Note that the grammar
            distinguishes signed from non-negative numbers, so a lexer aware
            of the parser state is required: 'contextual' (the 'auto' default
            for LALR) or 'dynamic'. The 'basic' lexer is not supported.
        options: keyword arguments, optional
            Extra options to pass on to the parsing algorithm.

        See Lark's Lark class for a description of available options
        for parser, lexer and options.
        """

        self._grammar = (
            _bundled_decfile_grammar()
            if filename == "decfile.lark"
            else data.basepath.joinpath(filename).read_text(encoding="utf-8")
        )

        self._grammar_info = {
            "lark_file": filename,
            "parser": parser,
            "lexer": lexer,
            "edit_terminals": self._generate_edit_terminals_callback(),
            **options,
        }

    def _decay_models_tuple(self) -> tuple[str, ...]:
        """
        Return the tuple of EvtGen decay model names to inject into the grammar,
        i.e. the known models plus any added via ``load_additional_decay_models``.
        """
        if self._additional_decay_models is None:
            return known_decay_models
        return tuple(
            chain.from_iterable([known_decay_models, self._additional_decay_models])
        )

    def _generate_edit_terminals_callback(self) -> Callable[[TerminalDef], None]:
        """
        This closure creates the callback used by Lark to modify the grammar terminals
        and inject the names of the EvtGen models.
        """

        decay_models = self._decay_models_tuple()

        # Build the model regex alternation once, rather than rebuilding it for
        # every terminal passed to the callback below.
        modelstr = rf"(?:{'|'.join(re.escape(dm) for dm in sorted(decay_models, key=len, reverse=True))})"

        def edit_model_name_terminals(t: TerminalDef) -> None:
            """
            Edits the terminals of the grammar to replace the model name placeholder with the actual names of the models,
            see ``Model_NAME_PLACEHOLDER`` in the default grammar file ``decaylanguage/data/decfile.lark``.
            The decay models are sorted by length and escaped to match the default Lark behavior.
            """

            if t.name == "MODEL_NAME":
                t.pattern.value = t.pattern.value.replace(
                    "MODEL_NAME_PLACEHOLDER", modelstr
                )

        return edit_model_name_terminals

    @property
    def grammar_loaded(self) -> bool:
        """
        Check to see if the Lark grammar definition file is loaded.
        """
        return self._grammar is not None

    def dict_decays2copy(self) -> dict[str, str]:
        """
        Return a dictionary of all statements in the input parsed file
        defining a decay to be copied, of the form
        "CopyDecay <NAME> <DECAY_TO_COPY>",
        as {'NAME1': DECAY_TO_COPY1, 'NAME2': DECAY_TO_COPY2, ...}.
        """
        self._check_parsing()
        return get_decays2copy_statements(self._parsed_dec_file)

    def dict_definitions(self) -> dict[str, float]:
        """
        Return a dictionary of all definitions in the input parsed file,
        of the form "Define <NAME> <VALUE>",
        as {'NAME1': VALUE1, 'NAME2': VALUE2, ...}.
        """
        self._check_parsing()
        return get_definitions(self._parsed_dec_file)

    def dict_model_aliases(self) -> dict[str, list[str]]:
        """
        Return a dictionary of all model alias definitions in the input parsed file,
        of the form "ModelAlias <NAME> <MODEL>",
        as as {'NAME1': [MODEL_NAME, MODEL_OPTION1, MODEL_OPTION2,...],}.
        """
        self._check_parsing()
        return get_model_aliases(self._parsed_dec_file)

    def _dict_raw_model_aliases(self) -> dict[str, list[Token | Tree]]:
        """
        Return a dictionary of all model alias definitions in the input parsed file,
        of the form "ModelAlias <NAME> <MODEL>",
        as {'NAME1': MODELTREE1, 'NAME2': MODELTREE2, ...}.
        """
        self._check_parsing()
        assert self._parsed_dec_file is not None
        return {
            tree.children[0].children[0].value: copy.deepcopy(tree.children[1].children)
            for tree in _top_level_trees(self._parsed_dec_file, "model_alias")
        }

    def dict_aliases(self) -> dict[str, str]:
        """
        Return a dictionary of all alias definitions in the input parsed file,
        of the form "Alias <ALIAS> <NAME>",
        as {'ALIAS1': NAME1, 'ALIAS2': NAME2, ...}.
        """
        self._check_parsing()
        return get_aliases(self._parsed_dec_file)

    def dict_charge_conjugates(self) -> dict[str, str]:
        """
        Return a dictionary of all charge conjugate definitions
        in the input parsed file, of the form
        "ChargeConj <PARTICLE> <CC_PARTICLE>", as
        {'PARTICLE1': CC_PARTICLE1, 'PARTICLE2': CC_PARTICLE2, ...}.
        """
        self._check_parsing()
        return get_charge_conjugate_defs(self._parsed_dec_file)

    def get_particle_property_definitions(self) -> dict[str, dict[str, float]]:
        """
        Return a dictionary of all particle property definitions
        in the input parsed file, of the form "Particle <PARTICLE> <MASS> <WIDTH>"
        or "Particle <PARTICLE> <MASS>",
        as::

            {'PARTICLE1': {'mass': MASS1, 'width': WIDTH1},
             'PARTICLE2': {'mass': MASS2, 'width': WIDTH2}, ...}.

        Note
        ----
        1) Masses and widths are in GeV in EvtGen, hence the
           "Particle <PARTICLE> <MASS>" statement needs to use GeV!
           A conversion to MeV may be done on the fly when information is required
           from the Particle package, which uses MeV, the (standard) HEP System of Units.
        2) Particles are often defined via aliases and post-processing may be needed
           to match the mass and width to the actual particle.
        3) The mass (width) parameter is compulsory (optional).
           When not specified, the width is taken from the particle or alias.
        """
        self._check_parsing()
        return get_particle_property_definitions(self._parsed_dec_file)

    def dict_pythia_definitions(self) -> dict[str, dict[str, str | float]]:
        """
        Return a dictionary of all Pythia 8 commands
        "PythiaGenericParam" and/or "PythiaAliasParam" and/or "PythiaBothParam",
        with keys corresponding to the 3 types specifying whether the command is for
        generic decays, alias decays, or both.
        The commands are set in the input parsed file with statements of the form
        "Pythia<TYPE>Param <MODULE>:<PARAM>=<LABEL_OR_VALUE>.
        The dictionary takes the form::

            {"PythiaAliasParam": {'<MODULE1>:<PARAM1>': 'LABEL1', '<MODULE1>:<PARAM2>': VALUE2, ...},
             "PythiaBothParam": {'<MODULE2>:<PARAM3>': 'LABEL3', '<MODULE3>:<PARAM4>': VALUE4, ...},
             "PythiaGenericParam": {'<MODULE4>:<PARAM5>': 'LABEL5', '<MODULE5>:<PARAM6>': VALUE6, ...}}.
        """
        self._check_parsing()
        return get_pythia_definitions(self._parsed_dec_file)

    def dict_jetset_definitions(self) -> dict[str, dict[int, int | float | str]]:
        """
        Return a dictionary of all JETSET definitions in the input parsed file,
        of the form
        "JetSetPar <MODULE>(<PARAMETER>)=<VALUE>"
        as::

            {'MODULE1': {PARAMETER1: VALUE1, PARAMETER2: VALUE2, ...},
             'MODULE2': {...},
             ...}.
        """
        self._check_parsing()
        return get_jetset_definitions(self._parsed_dec_file)

    def expand_decay_modes(self, particle: str) -> list[str]:
        """
        Return a list of expanded decay descriptors for the given (mother) particle.
        The set of decay final states is effectively split and returned as a list.

        Note
        ----
        1) Care is taken with "symmetric" decay modes, which are indistinguishable,
        such as
            Decay B0
            1.0   pi0   pi0   PHSP;
            Enddecay

            Decay pi0
            0.99   gamma   gamma                   PHSP;
            0.01   e+      e-      gamma           PI0_DALITZ;
            Enddecay
        In this particular case the following list is returned:
            ['B0 -> (pi0 -> gamma gamma) (pi0 -> gamma gamma)',
            'B0 -> (pi0 -> e+ e- gamma) (pi0 -> gamma gamma)',
            'B0 -> (pi0 -> e+ e- gamma) (pi0 -> e+ e- gamma)']
        since 'B0 -> (pi0 -> gamma gamma) (pi0 -> e+ e- gamma)'
        is effectively the same as the second decay mode above.
        Calculating effective branching fractions would need to count this mode double, though!

        2) This implicitly reverts aliases to the original (EvtGen) names
           according to the 'Alias' statements provided.
           (alias names with unmatched 'Alias' statements will be unaffected.)
        """
        self._check_parsing()
        decay_chains = self.build_decay_chains(particle)
        aliases = self.dict_aliases()
        return _expand_decay_modes(decay_chains, aliases=aliases)

    def dict_lineshape_settings(self) -> dict[str, dict[str, str | float]]:
        """
        Return a dictionary of all lineshape settings,
        with keys corresponding to particle names or aliases, as::

            {PARTICLE1: {'lineshape': 'NAME1',  # E.g. "LSFLAT" or "LSNONRELBW"
              'BlattWeisskopf': VALUE1,
              'ChangeMassMin': VALUE12,
              'ChangeMassMax': VALUE13},
             PARTICLE2: {'lineshape': 'NAME2',
              'BlattWeisskopf': VALUE2,
              'ChangeMassMin': VALUE22,
              'ChangeMassMax': VALUE23,
              'IncludeBirthFactor': TRUE_OR_FALSE,
              'IncludeDecayFactor': TRUE_OR_FALSE},
             ...
            }

        where not all "sub-dictionaries" may contain all and/or the same keys.
        """
        self._check_parsing()
        return get_lineshape_settings(self._parsed_dec_file)

    def list_lineshapePW_definitions(self) -> list[tuple[list[str], int]]:
        """
        Return a list of all SetLineshapePW definitions in the input parsed file,
        of the form
        "SetLineshapePW <MOTHER> <DAUGHTER1> <DAUGHTER2> <VALUE>",
        as::

            [(['MOTHER1', 'DAUGHTER1-1', 'DAUGHTER1-2'], VALUE1),
             (['MOTHER2', 'DAUGHTER2-1', 'DAUGHTER2-2'], VALUE2),
             ...]
        """
        self._check_parsing()
        return get_lineshapePW_definitions(self._parsed_dec_file)

    def global_photos_flag(self) -> int:
        """
        Return a boolean-like PhotosEnum enum specifying whether or not PHOTOS
        has been enabled.

        Note
        ----
        PHOTOS is turned on(off) for all decays with the global flag yesPhotos(noPhotos).

        Returns
        -------
        out: PhotosEnum, default=PhotosEnum.no
            PhotosEnum.yes / PhotosEnum.no if PHOTOS enabled / disabled
        """
        self._check_parsing()
        return get_global_photos_flag(self._parsed_dec_file)

    def list_charge_conjugate_decays(self) -> list[str]:
        """
        Return a (sorted) list of all charge conjugate decay definitions
        in the input parsed file, of the form "CDecay <MOTHER>", as
        ['MOTHER1', 'MOTHER2', ...].
        """
        self._check_parsing()
        return get_charge_conjugate_decays(self._parsed_dec_file)

    def _find_parsed_decays(self) -> None:
        """
        Find all decay definitions in the input parsed file,
        which are of the form "Decay <MOTHER>", and save them internally
        as a list of Lark Tree instances with Tree.data=='decay', i.e.,
        [Tree(decay, [Tree(particle, [Token(LABEL, <MOTHER1>]), ...),
        Tree(decay, [Tree(particle, [Token(LABEL, <MOTHER2>]), ...)].

        Duplicate definitions (a bug, of course) are removed, issuing a warning.

        Note
        ----
        1) Method not meant to be used directly!
        2) Charge conjugates need to be dealt with differently,
        see 'self._add_charge_conjugate_decays()'.
        """
        self._parsed_decays = get_decays(self._parsed_dec_file)
        self._decay_modes_index = None

    def _first_decay_trees(self) -> dict[str, Tree]:
        """
        Map each mother particle name to its first decay Tree.

        If a particle has several 'Decay' blocks, ``_check_parsed_decays`` keeps
        the first one, so 'CopyDecay' and 'CDecay' need to use that one too.
        """
        assert self._parsed_decays is not None
        name2tree: dict[str, Tree] = {}
        for tree in self._parsed_decays:
            name2tree.setdefault(get_decay_mother_name(tree), tree)
        return name2tree

    def _add_decays_to_be_copied(self) -> None:
        """
        Create the copies of the Lark Tree instances of decays specified
        in the input parsed file via the statements of the form
        "CopyDecay <NAME> <DECAY_TO_COPY>".
        These are added to the internal list of decays stored in the class
        in variable 'self._parsed_decays'.

        Note
        ----
        1) There is no check that for a requested copy of non self-conjugate decay
           the copy of the corresponding antiparticle is also requested in the file!
           In other terms, only explicit copies are performed.
        2) Method not meant to be used directly!
        """
        decays2copy = self.dict_decays2copy()
        assert self._parsed_decays is not None

        name2tree = self._first_decay_trees()

        # Make the copies taking care to change the name of the mother particle
        copied_decays = []
        misses = []
        for decay2copy, decay2becopied in decays2copy.items():
            try:
                match = name2tree[decay2becopied]
                copied_decay = copy.deepcopy(match)
                copied_decay.children[0].children[0].value = decay2copy
                copied_decays.append(copied_decay)
            except Exception:  # noqa: BLE001
                misses.append(f"{decay2copy} (from {decay2becopied})")
        if misses:
            msg = """\nCorresponding 'Decay' statement for 'CopyDecay' statement(s) of following particle(s) not found:\n{}.
Skipping creation of these copied decay trees.""".format("\n".join(misses))

            warnings.warn(msg, MissingCopyDecaySourceWarning, stacklevel=2)

        # Actually add all these copied decays to the list of decays!
        self._parsed_decays.extend(copied_decays)
        self._decay_modes_index = None

    def _add_charge_conjugate_decays(self) -> None:
        """
        If requested (see the 'self._include_ccdecays' class attribute),
        create the Lark Tree instances describing the charge conjugate decays
        specified in the input parsed file via the statements of the form
        "CDecay <MOTHER>".
        These are added to the internal list of decays stored in the class
        in variable 'self._parsed_decays', performing a charge conjugate (CC)
        transformation on each CC-related decay, which is cloned.
        The CC transformations are based on particle ChargeConj statements.

        Note
        ----
        1) If a decay file only defines 'Decay' decays and no 'CDecay',
        then no charge conjugate decays will be created!
        This seems correct given the "instructions" in the decay file:
        - There should be no 'CDecay' statement related to a 'Decay' statement
          for a self-conjugate decaying particle such as the pi0 (it would be a bug).
        - Else the decay file should be considered incomplete, hence buggy.
        2) Method not meant to be used directly!
        """
        # Related cross-check - since the CC transformations make use of CC info
        # specified by ChargeConj statements, catch immediately those that make no sense
        # since referring to self-conjugate particles.
        # Note that particle aliases are to be ignored since statements for them are necessary to have.

        def _is_self_conj_non_alias(name: str) -> bool:
            """
            Only non-alias particles are checked in practice
            since alias names are by construction unknown to EvtGen, and False is returned.
            """
            try:
                return Particle.from_evtgen_name(name).is_self_conjugate
            except Exception:  # noqa: BLE001
                return False

        # Dictionary of all charge conjugate definitions, which are defined via ChargeConj statements
        dict_cc_names = self.dict_charge_conjugates()

        # Test ChargeConj statements not using aliases for the same key and value,
        # which states they refer to self-conjugate particles
        redundants = [
            k for k, v in dict_cc_names.items() if k == v and _is_self_conj_non_alias(k)
        ]
        if len(redundants) > 0:
            str_redundants = ", ".join(r for r in redundants)
            msg = f"""Found 'ChargeConj' statements for the following non-alias self-conjugate particles: {str_redundants}!
The 'ChargeConj' definition(s) will be ignored ..."""
            warnings.warn(msg, SelfChargeConjWarning, stacklevel=2)

        # List of all charge conjugate decay definitions with CDecay statements
        mother_names_ccdecays = self.list_charge_conjugate_decays()
        # Do not add any charge conjugate decays if the input parsed file
        # does not define any!
        if len(mother_names_ccdecays) == 0:
            return

        assert self._parsed_decays is not None

        # As for duplicate Decay blocks, retain only the first CDecay
        # statement for each particle.
        counts = Counter(mother_names_ccdecays)
        duplicate_cdecays = [name for name, count in counts.items() if count > 1]
        if duplicate_cdecays:
            msg = """The following particle(s) is(are) redefined in the input .dec file with 'CDecay': {}!
All but the first occurrence(s) will be discarded/removed ...""".format(
                ", ".join(duplicate_cdecays)
            )
            warnings.warn(msg, DuplicateCDecayWarning, stacklevel=2)
            mother_names_ccdecays = list(dict.fromkeys(mother_names_ccdecays))

        # Cross-check - make sure charge conjugate decays are not defined
        # with both 'Decay' and 'CDecay' statements!
        mother_names_decays = [
            get_decay_mother_name(tree) for tree in self._parsed_decays
        ]

        duplicates = [n for n in mother_names_ccdecays if n in mother_names_decays]
        if len(duplicates) > 0:
            str_duplicates = ", ".join(d for d in duplicates)
            msg = f"""The following particles are defined in the input .dec file with both 'Decay' and 'CDecay': {str_duplicates}!
The 'CDecay' definition(s) will be ignored ..."""
            warnings.warn(msg, DecayAndCDecayWarning, stacklevel=2)

        # If that's the case, proceed using the decay definitions specified
        # via the 'Decay' statement, hence discard/remove the definition
        # via the 'CDecay' statement.
        for d in duplicates:
            mother_names_ccdecays.remove(d)

        # We're done if there are no more 'CDecay' decays to treat!
        if len(mother_names_ccdecays) == 0:
            return

        # At last, create the charge conjugate decays.
        # First, make a (deep) copy of the list of relevant Tree instances.
        # Example:
        # if mother_names_ccdecays = ['anti-M10', 'anti-M2+'],
        # the relevant Trees are the ones describing the decays of ['M10', 'M2-'].

        # Dictionary of all charge conjugate definitions,
        # which are defined via ChargeConj statements
        dict_cc_names = self.dict_charge_conjugates()

        name2tree = self._first_decay_trees()

        trees_to_conjugate = []
        misses = []
        for ccname in mother_names_ccdecays:
            name = find_charge_conjugate_match(ccname, dict_cc_names)
            try:
                match = name2tree[name]
                trees_to_conjugate.append(match)
            except Exception:  # noqa: BLE001
                misses.append(ccname)
        if len(misses) > 0:
            msg = """\nCorresponding 'Decay' statement for 'CDecay' statement(s) of following particle(s) not found:\n{}.
Skipping creation of these charge-conjugate decay trees.""".format(
                "\n".join(m for m in misses)
            )
            warnings.warn(msg, MissingCDecaySourceWarning, stacklevel=2)

        cdecays = [copy.deepcopy(tree) for tree in trees_to_conjugate]

        # Finally, perform all particle -> anti(particle) replacements,
        # taking care of charge conjugate decays defined via aliases,
        # passing them as charge conjugates to be processed manually.
        aliases = get_aliases(self._parsed_dec_file)

        def _is_not_self_conj(t: Tree) -> bool:
            try:
                # Check not only the Lark Tree (string) name itself
                # but also the actual alias name pointed at by the alias, if it exists
                mname = t.children[0].children[0].value
                aname = aliases.get(mname, mname) if aliases else mname
                if Particle.from_evtgen_name(aname).is_self_conjugate:
                    printname = f"{mname} (aliased to {aname})" if aliases else mname
                    msg = f"""Found 'CDecay' statement for self-conjugate particle {printname}. This is a bug!
Skipping creation of charge-conjugate decay Tree."""
                    warnings.warn(msg, SelfConjugateCDecayWarning, stacklevel=2)
                    return False
                return True
            except Exception:  # noqa: BLE001
                return True

        # ... dropping the Trees of self-conjugate particles, which are not CC replaced
        cdecays = [t for t in cdecays if _is_not_self_conj(t)]
        for t in cdecays:
            ChargeConjugateReplacement(charge_conj_defs=dict_cc_names).visit(t)

        # ... and add all these charge-conjugate decays to the list of decays!
        self._parsed_decays.extend(cdecays)
        self._decay_modes_index = None

    def _check_parsing(self) -> None:
        """Has the .parse() method been called already?"""
        if self._parsed_dec_file is None:
            raise DecFileNotParsed("Hint: call 'parse()'!")

    def _check_parsed_decays(self) -> None:
        """
        Is the number of decays parsed consistent with the number of
        decay mother names? An inconsistency can arise if decays are redefined.

        Duplicates are removed, starting from the second occurrence.
        """
        # Count occurrences of each decay mother name in a single pass
        lmn = self.list_decay_mother_names()
        counts = Counter(lmn)
        duplicates = {n for n, c in counts.items() if c > 1}

        # Issue a helpful warning if duplicates are found
        if duplicates:
            msg = """The following particle(s) is(are) redefined in the input .dec file with 'Decay': {}!
All but the first occurrence(s) will be discarded/removed ...""".format(
                ", ".join(duplicates)
            )

            warnings.warn(msg, DuplicateDecayWarning, stacklevel=2)

            # Rebuild the list keeping only the first occurrence of each name
            assert self._parsed_decays is not None
            seen: set[str] = set()
            kept = []
            for tree in self._parsed_decays:
                val = tree.children[0].children[0].value
                if val in seen:
                    continue
                seen.add(val)
                kept.append(tree)
            self._parsed_decays = kept
            self._decay_modes_index = None

    def _check_aliases(self) -> None:
        """Check "Alias" statements for misleading or misconfigured constructions."""
        aliases = get_aliases(self._parsed_dec_file)

        misconfs = [
            k
            for k, v in aliases.items()
            if k == v or evtgen_name_is_particle(k) or not evtgen_name_is_particle(v)
        ]
        if len(misconfs) > 0:
            str_misconfs = ", ".join(r for r in misconfs)
            msg = f"""Found 'Alias' misleading/misconfigured statements for the following alias names: {str_misconfs}!
Continuing but be warned of possible side effects ..."""
            warnings.warn(msg, MisconfiguredAliasWarning, stacklevel=2)

    def _check_charge_conjugates(self) -> None:
        """Check "ChargeConj" statements for misleading or misconfigured constructions."""
        charge_conj_defs = get_charge_conjugate_defs(self._parsed_dec_file)

        misconfs = [
            k
            for k, v in charge_conj_defs.items()
            if evtgen_name_is_particle(k) or evtgen_name_is_particle(v)
        ]
        if len(misconfs) > 0:
            str_misconfs = ", ".join(r for r in misconfs)
            msg = f"""Found 'ChargeConj' misleading/misconfigured statements for the following particle names: {str_misconfs}!
Continuing but be warned of possible side effects ..."""
            warnings.warn(msg, MisconfiguredChargeConjWarning, stacklevel=2)

    @property
    def number_of_decays(self) -> int:
        """
        Return the number of particle decays, as defined by
        ``Decay ... Enddecay`` statements, in the parsed .dec file.

        Empty statements (a particle defined as stable, with no decay modes)
        are counted as well.
        """
        self._check_parsing()
        assert self._parsed_decays is not None

        return len(self._parsed_decays)

    def list_decay_mother_names(self) -> list[str | Any]:
        """
        Return a list of all decay mother names found in the parsed decay file.
        """
        self._check_parsing()
        assert self._parsed_decays is not None

        return [get_decay_mother_name(d) for d in self._parsed_decays]

    def _find_decay_modes(self, mother: str) -> tuple[Any, ...]:
        """
        Return a tuple of Lark Tree instances describing all the decay modes
        of the input mother particle as defined in the parsed .dec file.

        Parameters
        ----------
        mother: str
            Input mother particle name.
        """
        self._check_parsing()
        assert self._parsed_decays is not None

        if self._decay_modes_index is None:
            # Build the index once; later lookups are O(1). The index is
            # invalidated (reset to None) whenever self._parsed_decays changes.
            index: dict[str, tuple[Any, ...]] = {}
            for decay_Tree in self._parsed_decays:
                name = get_decay_mother_name(decay_Tree)
                # Keep the first occurrence, mirroring _find_decay_modes' old
                # behavior of returning the first matching decay Tree.
                if name not in index:
                    index[name] = tuple(decay_Tree.find_data("decayline"))
            self._decay_modes_index = index

        try:
            return self._decay_modes_index[mother]
        except KeyError:
            raise DecayNotFound(
                f"Decays of particle '{mother}' not found in .dec file!"
            ) from None

    def list_decay_modes(
        self, mother: str, is_pdg_name: bool = False
    ) -> list[list[str]]:
        """
        Return a list of decay modes for the given mother particle.

        Parameters
        ----------
        mother: str
            Input mother particle name.
        is_pdg_name: bool, optional, default=False
            Input mother particle name is the PDG name,
            not the (default) EvtGen name.

        Example
        -------
        >>> parser = DecFileParser('my-decay-file.dec')    # doctest: +SKIP
        >>> parser.parse()    # doctest: +SKIP
        >>> # Inspect what decays are defined
        >>> parser.list_decay_mother_names()    # doctest: +SKIP
        >>> parser.list_decay_modes('pi0')    # doctest: +SKIP
        """
        if is_pdg_name:
            mother = PDG2EvtGenNameMap[mother]

        return [
            get_final_state_particle_names(mode)
            for mode in self._find_decay_modes(mother)
        ]

    def _decay_mode_details(
        self, decay_mode: Tree, display_photos_keyword: bool = True
    ) -> DecayModeDict:
        """
        Parse a decay mode (Tree instance)
        and return the relevant bits of information in it.

        Parameters
        ----------
        decay_mode: Tree
            Input decay mode to list its details.
        display_photos_keyword: boolean
            Omit or not the "PHOTOS" keyword in decay models.
        """

        bf = get_branching_fraction(decay_mode)
        fsp_names = get_final_state_particle_names(decay_mode)
        model = get_model_name(decay_mode)
        model_params = get_model_parameters(decay_mode)

        if display_photos_keyword and list(decay_mode.find_data("photos")):
            model = "PHOTOS " + model

        return DecayModeDict(
            bf=bf, fs=fsp_names, model=model, model_params=model_params
        )

    def print_decay_modes(
        self,
        mother: str,
        is_pdg_name: bool = False,
        print_model: bool = True,
        display_photos_keyword: bool = True,
        ascending: bool = False,
        normalize: bool = False,
        scale: float | None = None,
    ) -> None:
        """
        Pretty print of the decay modes of a given particle,
        optionally with decay model information and/or normalisation or scaling
        of the branching fractions.

        Note
        ----
        Branching fractions are truncated to 7 significant digits for readability.

        Parameters
        ----------
        mother: str
            Input mother particle name.
        is_pdg_name: bool, optional, default=False
            Input mother particle name is the PDG name,
            not the (default) EvtGen name.
        print_model: bool, optional, default=True
            Specify whether to print the decay model and model parameters,
            if available.
        display_photos_keyword: bool, optional, default=True
            Display the "PHOTOS" keyword in decay models.
        ascending: bool, optional, default=False
            Print the list of decay modes ordered in ascending/descending order
            of branching fraction.
        normalize: bool, optional, default=False
            Print the branching fractions normalized to unity.
            The printing does not affect the values parsed and actually stored in memory.
        scale: float | None, optional, default=None
            If not None, the branching fractions (BFs) are normalized to the given value,
            which is taken to be the BF of the highest-BF mode of the list.
            Must be a number in the range ]0, 1].

        Examples
        --------
        >>> s = '''Decay MyD_0*+
        ...  0.533   MyD0   pi+        PHSP;
        ...  0.08    MyD*0  pi+  pi0   PHSP;
        ...  0.0271  MyD*+  pi0  pi0   PHSP;
        ...  0.0542  MyD*+  pi+  pi-   PHSP;
        ... Enddecay
        ... '''
        >>> p = DecFileParser.from_string(s)
        >>> p.parse()
        >>>
        >>> # Simply print what has been parsed
        >>> p.print_decay_modes("MyD_0*+")
          0.533        MyD0 pi+            PHSP;
          0.08         MyD*0 pi+ pi0       PHSP;
          0.0542       MyD*+ pi+ pi-       PHSP;
          0.0271       MyD*+ pi0 pi0       PHSP;
        >>>
        >>> # Print normalizing the sum of all mode BFs to unity
        >>> p.print_decay_modes("MyD_0*+", normalize=True)
          0.7676797    MyD0 pi+            PHSP;
          0.115224     MyD*0 pi+ pi0       PHSP;
          0.07806424   MyD*+ pi+ pi-       PHSP;
          0.03903212   MyD*+ pi0 pi0       PHSP;
        >>>
        >>> # Print scaling all BFs relative to the BF of the highest-BF mode in the list,
        >>> # the latter being set to the value of "scale".
        >>> # In this example the decay file as printed would effectively signal, for inspection,
        >>> # that about 35% of the total decay width is not accounted for in the list of modes,
        >>> # since the sum of probabilities, interpreted as BFs, sum to about 65%.
        >>> p.print_decay_modes("MyD_0*+", scale=0.5)
          0.5          MyD0 pi+            PHSP;
          0.0750469    MyD*0 pi+ pi0       PHSP;
          0.05084428   MyD*+ pi+ pi-       PHSP;
          0.02542214   MyD*+ pi0 pi0       PHSP;
        """

        if scale is not None:
            # One cannot normalize and scale at the same time, clearly
            if normalize:
                raise RuntimeError(
                    "Be consistent - use either 'normalize' and 'scale'!"
                )
            if not 0.0 < scale <= 1.0:
                raise RuntimeError(
                    f"A branching fraction must be in the range ]0, 1]! You set scale = {scale}."
                )

        if is_pdg_name:
            mother = PDG2EvtGenNameMap[mother]

        dms = self._find_decay_modes(mother)

        max_length: int = 0
        ls = []
        for dm in dms:
            dmdict: DecayModeDict = self._decay_mode_details(dm, display_photos_keyword)
            model_params_list: list[str] = [str(i) for i in dmdict["model_params"]]
            model_params: str = (
                "" if model_params_list == [] else " ".join(model_params_list)
            )
            decay_chain: str = " ".join(list(dmdict["fs"]))  # type: ignore[arg-type]
            max_length = max(len(decay_chain), max_length)
            ls.append((dmdict["bf"], decay_chain, dmdict["model"], model_params))

        # Sort decays by branching fraction, ascending or descending as requested
        ls = sorted(ls, key=lambda x: x[0], reverse=not ascending)

        norm: float = 1.0
        if normalize:
            norm = sum(bf for bf, _, _, _ in ls)
        elif scale is not None:
            # Normalize relative to the largest branching fraction,
            # independently of the chosen sort order
            norm = max(bf for bf, _, _, _ in ls) / scale

        max_length_string = str(max_length + 2)
        for bf, fs, model, model_params in ls:
            if print_model:
                line = "  {:<10.7g}   {:<{max_length}}     {}  {}".format(
                    bf / norm, fs, model, model_params, max_length=max_length_string
                )
            else:
                line = f"  {bf / norm:<10.7g}   {fs}"
            print(line.rstrip() + ";")  # noqa: T201

    @staticmethod
    def _align_items(
        to_align: str, align_mode: str = "left", sep: str = " "
    ) -> list[str]:
        """
        Left or right align all strings in a list to the same length.
        By default the string is space-broke into sub-strings and each sub-string aligned individually.

        Parameters
        ----------
        align_mode: {"left", "right"}, optional, default="left"
            Specify whether each sub-string set should be left or right aligned.
        sep: str, optional, default=" "
            Specify the separation between sub-strings.
        """
        if not isinstance(to_align[0], (list, tuple)):
            max_len = max(len(s) for s in to_align)
            if align_mode == "left":
                return [s.ljust(max_len) for s in to_align]
            if align_mode == "right":
                return [s.rjust(max_len) for s in to_align]
            raise ValueError(f"Unknown align mode: {align_mode}")

        aligned = []
        for cat in zip_longest(*to_align, fillvalue=""):
            max_len = max(len(s) for s in cat)

            if align_mode == "left":
                row = [s.ljust(max_len) for s in cat]
            elif align_mode == "right":
                row = [s.rjust(max_len) for s in cat]
            else:
                raise ValueError(f"Unknown align mode: {align_mode}")

            aligned.append(row)

        return [sep.join(row) for row in zip(*aligned, strict=True)]

    def build_decay_chains(
        self,
        mother: str,
        stable_particles: list[str] | set[str] | tuple[str] | tuple[()] = (),
        minimum_effective_bf: float | None = None,
    ) -> dict[str, list[DecayModeDict]]:
        """
        Iteratively build the entire decay chains of a given mother particle,
        optionally considering, on the fly, certain particles as stable.
        This way, for example, only the B -> D E F part in a decay chain
        A -> B (-> D E F (-> G H)) C
        can be trivially selected for inspection.

        Parameters
        ----------
        mother: str
            Input mother particle name.
        stable_particles: iterable, optional, default=()
            If provided, stops the decay-chain parsing,
            taking the "list" as particles to be considered stable.
        minimum_effective_bf: float | None, optional, default=None
            If provided, only decay chains where the product of branching
            fractions from the mother down to the stable particles
            (the "effective branching fraction") is at least this value will
            be returned. This prunes less likely or negligible decay paths.

        Returns
        -------
        out: dict
            Decay chain as a dictionary of the form
            {mother: [{'bf': float, 'fs': list, 'model': str, 'model_params': str}]}
            where
            'bf' stands for the decay mode branching fraction,
            'fs' is a list of final-state particle names (strings)
            and/or dictionaries of the same form as the decay chain above,
            'model' is the model name, if found, else '',
            'model_params' are the model parameters, if specified, else ''

        Examples
        --------
        >>> parser = DecFileParser('a-Dplus-decay-file.dec')    # doctest: +SKIP
        >>> parser.parse()    # doctest: +SKIP
        >>> parser.build_decay_chains('D+')    # doctest: +SKIP
        {'D+': [{'bf': 1.0,
           'fs': ['K-',
            'pi+',
            'pi+',
            {'pi0': [{'bf': 0.988228297,
               'fs': ['gamma', 'gamma'],
               'model': 'PHSP',
               'model_params': ''},
              {'bf': 0.011738247,
               'fs': ['e+', 'e-', 'gamma'],
               'model': 'PI0_DALITZ',
               'model_params': ''},
              {'bf': 3.3392e-05,
              'fs': ['e+', 'e+', 'e-', 'e-'],
              'model': 'PHSP',
              'model_params': ''},
              {'bf': 6.5e-08, 'fs': ['e+', 'e-'], 'model': 'PHSP', 'model_params': ''}]}],
           'model': 'PHSP',
           'model_params': ''}]}
        >>> p.build_decay_chains('D+', stable_particles=['pi0'])    # doctest: +SKIP
        {'D+': [{'bf': 1.0, 'fs': ['K-', 'pi+', 'pi+', 'pi0'], 'model': 'PHSP', 'model_params': ''}]}
        """
        # Standardize inputs for hashing
        stable_set = frozenset(stable_particles)

        # When no branching-fraction cut is requested, the decay subtree of a
        # given particle is independent of the path taken to reach it, so we can
        # key the cache on the particle name alone. This makes a particle that
        # appears under several parents recurse (and deepcopy) only once.
        # With a BF cut active, the result genuinely depends on the effective BF
        # accumulated along the path, so that value must remain part of the key.
        cache_on_name_only = minimum_effective_bf is None

        # Define the actual computation logic within a helper function.
        # This function returns the raw, mutable result, which is cached.
        @cache
        def _cached_recurse_raw(
            p_name: str,
            current_effective_bf: float = 1.0,
        ) -> dict[str, list[DecayModeDict]]:
            info: list[DecayModeDict] = []

            for dm in self._find_decay_modes(p_name):
                # Check the cut before extracting final states and model details.
                if minimum_effective_bf is not None and (
                    get_branching_fraction(dm) * current_effective_bf
                    < minimum_effective_bf
                ):
                    continue

                d = self._decay_mode_details(dm, display_photos_keyword=False)
                for i, fs in enumerate(d["fs"]):
                    if fs in stable_set:
                        continue
                    try:
                        assert isinstance(fs, str)

                        # Use the wrapper function `_recurse`
                        # to ensure it gets a deepcopy of the child's decay chain.
                        _info = _recurse(
                            fs,
                            current_effective_bf=current_effective_bf * d["bf"],
                        )
                        if not _info[fs]:
                            if self._find_decay_modes(fs):
                                break  # daughter had decays but all were filtered
                            continue  # an empty decay table means stable
                        d["fs"][i] = _info  # type: ignore[index]
                    # if fs does not have decays defined in the parsed file
                    except DecayNotFound:
                        pass
                else:
                    info.append(d)

            return {p_name: info}

        # This is the wrapper function that external callers (and recursive calls) will use.
        # It always returns a deepcopy of the (potentially cached) raw result,
        # since callers mutate the returned dict in place.
        def _recurse(
            p_name: str,
            current_effective_bf: float = 1.0,
        ) -> dict[str, list[DecayModeDict]]:
            # Collapse the cache key to the particle name when no BF cut applies.
            key_bf = 1.0 if cache_on_name_only else current_effective_bf
            raw_result = _cached_recurse_raw(p_name, key_bf)
            return copy.deepcopy(raw_result)

        return _recurse(mother)

    def __repr__(self) -> str:
        if self._parsed_dec_file is not None:
            return f"<{self.__class__.__name__}: decfile(s)={self._dec_file_names}, n_decays={self.number_of_decays}>"
        return f"<{self.__class__.__name__}: decfile(s)={self._dec_file_names}>"

    def __str__(self) -> str:
        return repr(self)


class DecayModelAliasReplacement(Transformer):  # type: ignore[misc]
    """
    Lark Transformer implementing the replacement of decay model aliases
    with the model provided in 'ModelAlias' statements.
    This replaces the model_label with a subtree containing both the model name
    and its options.
    The replacement is only relevant for Lark Tree instances of name
    'model' (Tree.data == 'model').

    Parameters
    ----------
    model_alias_defs: dict, optional, default={}
        Dictionary with the 'ModelAlias' definitions in the parsed file.
        Argument to be passed to the class constructor.

    """

    def __init__(self, model_alias_defs: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.define_defs = model_alias_defs or {}

    def _replacement(self, t: Token) -> Token:
        if t.value not in self.define_defs:
            raise UnknownDecayModelError.from_token(t)
        # Deep-copy so that every use of a model alias gets its own Token/Tree
        # instances. Otherwise all decay trees using the alias would share the
        # same children, and the in-place mutations done by
        # DecayModelParamValueReplacement would corrupt them across trees.
        return copy.deepcopy(self.define_defs[t.value])

    def model(self, treelist: list[Tree]) -> Tree:
        """
        Method for the rule (here, a replacement) we wish to implement.
        Must happen on model level to replace a Lark Token with a Lark Tree.
        Doesn't do anything if no model_label is found.
        """
        if isinstance(treelist[0], Tree):
            assert treelist[0].data == "model_label", (
                f"Instead of a subtree of type 'model_label' one of type {treelist[0].data} has been passed."
            )
            return Tree("model", self._replacement(treelist[0].children[0]))

        return Tree("model", treelist)


class DecayModelParamValueReplacement(Visitor[Token]):  # type: ignore[misc]
    """
    Lark Visitor implementing the replacement of decay model parameter names
    with the actual parameter values provided in 'Define' statements,
    and replacement of floats stored as strings to the actual floating values.
    The replacement is only relevant for Lark Tree instances of name
    'model_options' (Tree.data == 'model_options').

    Parameters
    ----------
    define_defs: dict, optional, default={}
        Dictionary with the 'Define' definitions in the parsed file.
        Argument to be passed to the class constructor.

    Examples
    --------
    >>> from lark import Tree, Token
    >>> ...  # doctest: +SKIP
    >>> t = Tree('decay', [Tree('particle', [Token('LABEL', 'Upsilon(4S)')]),
    ...         Tree('decayline', [Tree('branching_fraction', [Token('NON_NEGATIVE_NUMBER', '1.0')]),
    ...         Tree('particle', [Token('LABEL', 'B0')]),
    ...         Tree('particle', [Token('LABEL', 'anti-B0')]),
    ...         Tree('model', [Token('MODEL_NAME', 'VSS_BMIX'),
    ...         Tree('model_options', [Token('LABEL', 'dm')])])])])
    >>> dict_define_defs = {'dm': 0.507e12}
    >>> DecayModelParamValueReplacement(define_defs=dict_define_defs).visit(t)    # doctest: +NORMALIZE_WHITESPACE
    Tree('decay', [Tree('particle', [Token('LABEL', 'Upsilon(4S)')]),
    Tree('decayline', [Tree('branching_fraction', [Token('NON_NEGATIVE_NUMBER', '1.0')]),
    Tree('particle', [Token('LABEL', 'B0')]),
    Tree('particle', [Token('LABEL', 'anti-B0')]),
    Tree('model', [Token('MODEL_NAME', 'VSS_BMIX'),
    Tree('model_options', [Token('LABEL', 507000000000.0)])])])])
    """

    def __init__(self, define_defs: dict[str, Any] | None = None) -> None:
        self.define_defs = define_defs or {}

    def _replacement(self, t: Tree) -> None:
        try:
            t.children[0].value = float(t.children[0].value)
        except AttributeError:
            negative_param = (
                t.value[0] == "-"
            )  # account for uncommon cases such as "MODEL_NAME ... -DEFINE_NAME"
            value = t.value if not negative_param else t.value[1:]
            if value in self.define_defs:
                t.value = (
                    self.define_defs[value]
                    if not negative_param
                    else -self.define_defs[value]
                )

    def model_options(self, tree: Tree) -> None:
        """
        Method for the rule (here, a replacement) we wish to implement.
        """
        assert tree.data == "model_options"

        for child in tree.children:
            self._replacement(child)


class ChargeConjugateReplacement(Visitor[Token]):  # type: ignore[misc]
    """
    Lark Visitor implementing the replacement of all particle names
    with their charge conjugate particle names
    in a Lark Tree of name 'particle' (Tree.data == 'particle').

    Note
    ----
    1) There is no check of whether the mother particle is self-conjugate or not.
    It is the responsibility of the caller to make sure the operation
    is not trivial, meaning returning the same (self-conjugate) decay!
    2) If a particle name (say, 'UNKOWN') is not found or known,
    (search done via the Particle class in the particle package),
    its charge conjugate name is denoted as 'ChargeConj(UNKOWN)'.

    Parameters
    ----------
    charge_conj_defs: dict, optional, default={}
        Dictionary with the charge conjugate particle definitions
        in the parsed file. Argument to be passed to the class constructor.

    Examples
    --------
    >>> from lark import Tree, Token
    >>> ...    # doctest: +SKIP
    >>> t = Tree('decay', [Tree('particle', [Token('LABEL', 'D0')]), Tree('decayline', [Tree
    ... ('branching_fraction', [Token('NON_NEGATIVE_NUMBER', '1.0')]), Tree('particle', [Token('LABEL', 'K-')]),
    ... Tree('particle', [Token('LABEL', 'pi+')]), Tree('model', [Token('MODEL_NAME', 'PHSP')])])])
    >>> ChargeConjugateReplacement().visit(t)    # doctest: +NORMALIZE_WHITESPACE
    Tree('decay', [Tree('particle', [Token('LABEL', 'anti-D0')]),
    Tree('decayline', [Tree('branching_fraction', [Token('NON_NEGATIVE_NUMBER', '1.0')]),
    Tree('particle', [Token('LABEL', 'K+')]),
    Tree('particle', [Token('LABEL', 'pi-')]),
    Tree('model', [Token('MODEL_NAME', 'PHSP')])])])
    """

    def __init__(self, charge_conj_defs: dict[str, str] | None = None) -> None:
        # Copy the user-provided dict, since it is used internally as a cache.
        # Mutating the caller's dict would silently pollute it.
        self.charge_conj_defs = dict(charge_conj_defs) if charge_conj_defs else {}

    def particle(self, tree: Tree) -> None:
        """
        Method for the rule (here, a replacement) we wish to implement.
        """
        assert tree.data == "particle"
        pname = tree.children[0].value
        ccpname = find_charge_conjugate_match(pname, self.charge_conj_defs)
        # Do not cache failure sentinels of the form 'ChargeConj(<name>)':
        # they are not genuine matches and, if cached, the reverse lookup in
        # find_charge_conjugate_match could spuriously match against them.
        if not ccpname.startswith("ChargeConj("):
            self.charge_conj_defs[pname] = ccpname
        tree.children[0].value = ccpname


def find_charge_conjugate_match(
    pname: str, dict_cc_names: dict[str, str] | None = None
) -> str:
    """
    Find the charge-conjugate particle name making use of user information
    from "ChargeConj" statements in a decay file.

    The name ``ChargeConj(pname)`` is returned if all matching "routes" fail,
    see ``charge_conjugate_name(...)`` function.
    """
    # Check the list of particle-antiparticle matches provided ;-)
    if dict_cc_names:
        match = dict_cc_names.get(pname)
        if match is not None:
            return match
        # Yes, both 'ChargeConj P CCP' and 'ChargeConj CCP P' are relevant
        for p, ccp in dict_cc_names.items():
            if ccp == pname:
                return p

    return charge_conjugate_name(pname)


def get_decay_mother_name(decay_tree: Tree) -> str | Any:
    """
    Return the mother particle name for the decay mode defined
    in the input Tree of name 'decay'.

    Parameters
    ----------
    decay_tree: Lark Tree instance
        Input Tree satisfying Tree.data=='decay'.
    """
    if decay_tree.data != "decay":
        raise RuntimeError("Input not an instance of a 'decay' Tree!")

    # For a 'decay' Tree, tree.children[0] is the mother particle Tree
    # and tree.children[0].children[0].value is the mother particle name
    return decay_tree.children[0].children[0].value


def get_branching_fraction(decay_mode: Tree) -> float:
    """
    Return the branching fraction (float) for the decay mode defined
    in the input Tree of name 'decayline'.

    Parameters
    ----------
    decay_mode: Lark Tree instance
        Input Tree satisfying Tree.data=='decayline'.
    """
    if decay_mode.data != "decayline":
        raise RuntimeError("Check your input, not an instance of a 'decayline' Tree!")

    # For a 'decayline' Tree, Tree.children[0] is the branching fraction Tree
    # and tree.children[0].children[0].value is the BF stored as a str
    try:  # the branching fraction value as a float
        return float(decay_mode.children[0].children[0].value)
    except (AttributeError, IndexError, ValueError) as e:
        raise RuntimeError(
            "'decayline' Tree does not seem to have the usual structure. Check it."
        ) from e


def get_final_state_particles(decay_mode: Tree) -> list[Tree]:
    """
    Return a list of Lark Tree instances describing the final-state particles
    for the decay mode defined in the input Tree of name 'decayline'.

    Parameters
    ----------
    decay_mode: Lark Tree instance
        Input Tree satisfying Tree.data=='decayline'.

    Examples
    --------
    For a decay::

        Decay MyB_s0
            1.000     K+     K-     SSD_CP 20.e12 0.1 1.0 0.04 9.6 -0.8 8.4 -0.6;
        Enddecay

    the list
    ``[Tree(particle, [Token(LABEL, 'K+')]), Tree(particle, [Token(LABEL, 'K-')])]``
    will be returned.
    """
    if decay_mode.data != "decayline":
        raise RuntimeError("Input not an instance of a 'decayline' Tree!")

    # list of Trees of final-state particles
    return list(decay_mode.find_data("particle"))


def get_final_state_particle_names(decay_mode: Tree) -> list[str]:
    """
    Return a list of final-state particle names for the decay mode defined
    in the input Tree of name 'decayline'.

    Parameters
    ----------
    decay_mode: Lark Tree instance
        Input Tree satisfying Tree.data=='decayline'.

    Examples
    --------
    For a decay::

        Decay MyB_s0
            1.000     K+     K-     SSD_CP 20.e12 0.1 1.0 0.04 9.6 -0.8 8.4 -0.6;
        Enddecay

    the list ``['K+', 'K-']`` will be returned.
    """
    if decay_mode.data != "decayline":
        raise RuntimeError("Input not an instance of a 'decayline' Tree!")

    fsps = get_final_state_particles(decay_mode)
    # list of final-state particle names
    return [str(fsp.children[0].value) for fsp in fsps]


def get_model_name(decay_mode: Tree) -> str:
    """
    Return the decay model name in a Tree of name 'decayline'.

    Parameters
    ----------
    decay_mode: Lark Tree instance
        Input Tree satisfying Tree.data=='decayline'.

    Examples
    --------
    For a decay::

        Decay MyB_s0
            1.000     K+     K-     SSD_CP 20.e12 0.1 1.0 0.04 9.6 -0.8 8.4 -0.6;
        Enddecay

    the string ``'SSD_CP'`` will be returned.
    """
    if decay_mode.data != "decayline":
        raise RuntimeError("Input not an instance of a 'decayline' Tree!")

    lm = list(decay_mode.find_data("model"))
    return str(lm[0].children[0].value)


def get_model_parameters(decay_mode: Tree) -> str | list[str | Any]:
    """
    Return a list of decay model parameters in a Tree of name 'decayline',
    if defined, else an empty string.

    Parameters
    ----------
    decay_mode: Lark Tree instance
        Input Tree satisfying Tree.data=='decayline'.

    Examples
    --------
    For a decay::

        Decay MyB_s0
            1.000     K+     K-     SSD_CP 20.e12 0.1 1.0 0.04 9.6 -0.8 8.4 -0.6;
        Enddecay

    the list
    ``[20000000000000.0, 0.1, 1.0, 0.04, 9.6, -0.8, 8.4, -0.6]``
    will be returned.

    For a decay::

        Decay MyD0
            1.00      K-   pi-   pi+   pi+     LbAmpGen DtoKpipipi_v1 ;
        Enddecay

    the list
    ``['DtoKpipipi_v1']``
    will be returned.
    """
    if decay_mode.data != "decayline":
        raise RuntimeError("Input not an instance of a 'decayline' Tree!")

    lmo = list(decay_mode.find_data("model_options"))

    def _value(t: Tree) -> str | Any:
        try:
            return t.children[0].value
        except AttributeError:
            return t.value

    return [_value(tree) for tree in lmo[0].children] if len(lmo) == 1 else ""


def _matching_trees(tree: Tree, rule: str, *, direct: bool) -> Iterator[Tree]:
    """Yield child subtrees matching ``rule``, using a shallow scan when ``direct`` is true.

    When ``direct`` is true, only immediate children of ``tree`` are checked,
    avoiding a full recursive traversal via ``tree.find_data(rule)``.
    """
    if not direct:
        yield from tree.find_data(rule)
        return
    yield from (
        child
        for child in tree.children
        if isinstance(child, Tree) and child.data == rule
    )


def _top_level_trees(parsed_file: Tree, rule: str) -> Iterator[Tree]:
    """Yield top-level statement subtrees matching ``rule``.

    When ``parsed_file`` comes from the bundled grammar (marked as
    ``_BundledDecFileTree``), statements are direct children of the root, so
    we can iterate over them directly without walking into every decay block.
    Otherwise, falls back to a full ``find_data`` search.
    """
    return _matching_trees(
        parsed_file, rule, direct=isinstance(parsed_file, _BundledDecFileTree)
    )


def get_decays(parsed_file: Tree) -> list[Tree]:
    """
    Return a list of all decay definitions in the input parsed file,
    of the form "Decay <MOTHER>",
    as a tuple of Lark Tree instances with Tree.data=='decay', i.e.::

        [Tree(decay, [Tree(particle, [Token(LABEL, <MOTHER1>]), ...),
         Tree(decay, [Tree(particle, [Token(LABEL, <MOTHER2>]), ...)].

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    try:
        return list(_top_level_trees(parsed_file, "decay"))
    # This line should never be reached given that Lark's find_data
    # returns an iterator and we then provide in the "worst-case scenario" an empty list.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def get_charge_conjugate_decays(parsed_file: Tree) -> list[str]:
    """
    Return a (sorted) list of all charge conjugate decay definitions
    in the input parsed file, of the form "CDecay <MOTHER>", as
    ['MOTHER1', 'MOTHER2', ...].

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """

    try:
        return sorted(
            tree.children[0].value for tree in _top_level_trees(parsed_file, "cdecay")
        )
    # This line should never be reached given that Lark's find_data
    # returns an iterator and we then provide in the "worst-case scenario" an empty list.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def _extract_two_token_dict(
    parsed_file: Tree,
    rule: str,
    *,
    value_converter: Callable[[Any], Any] = str,
    nested_tokens: bool = False,
) -> dict[str, Any]:
    """
    Shared helper for extractors that build a ``{key: value}`` dict from a grammar
    rule whose children are two tokens (or two single-child sub-trees when
    ``nested_tokens=True``).

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    rule: str
        Grammar rule name to iterate over (passed to ``find_data``).
    value_converter: callable, optional, default=str
        Applied to the raw token value of the second child.
    nested_tokens: bool, optional, default=False
        When ``True``, the key and value are taken from
        ``children[i].children[0].value`` (one level of nesting) instead of
        ``children[i].value`` directly.
    """
    try:
        if nested_tokens:
            return {
                tree.children[0].children[0].value: value_converter(
                    tree.children[1].children[0].value
                )
                for tree in _top_level_trees(parsed_file, rule)
            }
        return {
            tree.children[0].value: value_converter(tree.children[1].value)
            for tree in _top_level_trees(parsed_file, rule)
        }
    # This line should never be reached given that Lark's find_data
    # returns an iterator and we then provide in the "worst-case scenario" an empty dict.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def get_decays2copy_statements(parsed_file: Tree) -> dict[str, str]:
    """
    Return a dictionary of all statements in the input parsed file
    defining a decay to be copied, of the form
    "CopyDecay <NAME> <DECAY_TO_COPY>",
    as {'NAME1': DECAY_TO_COPY1, 'NAME2': DECAY_TO_COPY2, ...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    return _extract_two_token_dict(parsed_file, "copydecay", nested_tokens=True)


def get_definitions(parsed_file: Tree) -> dict[str, float]:
    """
    Return a dictionary of all definitions in the input parsed file, of the form
    "Define <NAME> <VALUE>", as {'NAME1': VALUE1, 'NAME2': VALUE2, ...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    return _extract_two_token_dict(parsed_file, "define", value_converter=float)


def get_model_aliases(parsed_file: Tree) -> dict[str, list[str]]:
    """
    Return a dictionary of all model alias definitions in the input parsed file, of the form
    "ModelAlias <NAME> <MODEL_NAME> <MODEL_OPTIONS>", as {'NAME1': [MODEL_NAME, MODEL_OPTION1, MODEL_OPTION2,...],
    'NAME2': [MODEL_NAME, ...]...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.

    """
    try:
        model_alias_tokens = [
            list(t.scan_values(lambda v: isinstance(v, Token)))
            for t in parsed_file.find_data("model_alias")
        ]

        return {
            model_alias[0].value: [model.value for model in model_alias[1:]]
            for model_alias in model_alias_tokens
        }
    # This line should never be reached given that Lark's find_data
    # returns an iterator and we then provide in the "worst-case scenario" an empty dict.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def get_aliases(parsed_file: Tree) -> dict[str, str]:
    """
    Return a dictionary of all aliases in the input parsed file, of the form
    "Alias <ALIAS> <NAME>", as {'ALIAS1': NAME1, 'ALIAS2': NAME2, ...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    return _extract_two_token_dict(parsed_file, "alias")


def get_charge_conjugate_defs(parsed_file: Tree) -> dict[str, str]:
    """
    Return a dictionary of all charge conjugate definitions
    in the input parsed file, of the form "ChargeConj <PARTICLE> <CC_PARTICLE>",
    as {'PARTICLE1': CC_PARTICLE1, 'PARTICLE2': CC_PARTICLE2, ...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    return _extract_two_token_dict(parsed_file, "chargeconj")


def get_particle_property_definitions(parsed_file: Tree) -> dict[str, dict[str, float]]:
    """
    Return a dictionary of all particle property definitions
    in the input parsed file, of the form "Particle <PARTICLE> <MASS> <WIDTH>"
    or "Particle <PARTICLE> <MASS>",
    as::

        {'PARTICLE1': {'mass': MASS1, 'width': WIDTH1},
         'PARTICLE2': {'mass': MASS2, 'width': WIDTH2}, ...}.

    Note
    ----
    1) Masses and widths are in GeV in EvtGen, hence the
       "Particle <PARTICLE> <MASS>" statement needs to use GeV!
       A conversion to MeV may be done on the fly when information is required
       from the Particle package, which uses MeV, the (standard) HEP System of Units.
    2) Particles are often defined via aliases and post-processing may be needed
       to match the mass and width to the actual particle.
    3) The mass (width) parameter is compulsory (optional).
       When not specified, the width is taken from the particle or alias.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    # Get particle aliases since "Particle" statements often use name aliases
    aliases = get_aliases(parsed_file)

    def get_set_width_or_default(children: list[Tree]) -> float:
        if len(children) > 2:
            return float(children[2].value)

        # Get the particle name or the alias
        token_name: str = children[0].value
        pname: str = aliases.get(token_name, token_name) if aliases else token_name
        try:
            particle = Particle.from_evtgen_name(pname)
        except (ParticleNotFound, MatchingIDNotFound) as err:
            raise ParticlePropertyError(
                f"Particle {pname!r} (referenced as {token_name!r}) is unknown to the particle table. "
                "Check the particle name or Alias definition, or supply an explicit width "
                "in the Particle statement (in GeV).",
                particle_name=token_name,
            ) from err
        if particle.width is None:
            raise ParticlePropertyError(
                f"Particle {pname!r} (referenced as {token_name!r}) has no known width. "
                "Supply an explicit width in the Particle statement (in GeV).",
                particle_name=token_name,
            )
        # Convert the particle table's width from MeV to the decfile's GeV.
        return particle.width / GeV

    try:
        return {
            tree.children[0].value: {
                "mass": float(tree.children[1].value),
                "width": get_set_width_or_default(tree.children),
            }
            for tree in parsed_file.find_data("particle_def")
        }
    except ParticlePropertyError:
        raise
    # This line should never be reached
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def get_pythia_definitions(parsed_file: Tree) -> dict[str, dict[str, str | float]]:
    """
    Return a dictionary of all Pythia 8 commands
    "PythiaGenericParam" and/or "PythiaAliasParam" and/or "PythiaBothParam",
    with keys corresponding to the 3 types specifying whether the command is for
    generic decays, alias decays, or both.
    The commands are set in the input parsed file with statements of the form
    "Pythia<TYPE>Param <MODULE>:<PARAM>=<LABEL_OR_VALUE>.
    The dictionary takes the form::

        {"PythiaAliasParam": {'<MODULE1>:<PARAM1>': 'LABEL1', '<MODULE1>:<PARAM2>': VALUE2, ...},
         "PythiaBothParam": {'<MODULE2>:<PARAM3>': 'LABEL3', '<MODULE3>:<PARAM4>': VALUE4, ...},
         "PythiaGenericParam": {'<MODULE4>:<PARAM5>': 'LABEL5', '<MODULE5>:<PARAM6>': VALUE6, ...}}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    d: dict[str, dict[str, str | float]] = {}

    try:
        for tree in parsed_file.find_data("pythia_def"):
            d.setdefault(tree.children[0].value, {})[
                f"{tree.children[1].value}:{tree.children[2].value}"
            ] = _str_or_float(tree.children[3].value)
        return d
    # This line should never be reached given that the decfile parsing
    # run before in any standard workflow will have stumbled over the unexpected structure.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err  # pragma: no cover


def get_jetset_definitions(
    parsed_file: Tree,
) -> dict[str, dict[int, int | float | str]]:
    """
    Return a dictionary of all JETSET definitions in the input parsed file,
    of the form
    "JetSetPar <MODULE>(<PARAMETER>)=<VALUE>"
    as::

        {'MODULE1': {PARAMETER1: VALUE1, PARAMETER2: VALUE2, ...},
         'MODULE2': {...},
         ...}.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    get_jetsetpar = re.compile(
        r"""
    ^                                     # Beginning of string
        (?P<pname>      [a-zA-Z]+?  )     # One or more characters, non-greedy
     \( (?P<pnumber>    \d+         ) \)  # parameter number in ()
    """,
        re.VERBOSE,
    )

    def to_int_or_float(n: str) -> int | float | str:
        """
        Trivial helper function to convert the parsed (as strings)
        JETSET parameters into what they are, namely integers or floats.
        """
        try:
            return int(n)
        except ValueError:
            try:
                return float(n)
            # This line should never be reached given that the decfile parsing
            # and regex above require a number as string, int or float
            except ValueError:  # pragma: no cover
                # pass though non-numbers unchanged
                return n

    try:
        dict_params: dict[str, dict[int, int | float | str]] = {}
        for tree in parsed_file.find_data("jetset_def"):
            # This will throw an error if match is None
            param = get_jetsetpar.match(tree.children[0].value).groupdict()  # type: ignore[union-attr]
            dict_params.setdefault(param["pname"], {})[int(param["pnumber"])] = (
                to_int_or_float(tree.children[1].value)
            )
        return dict_params
    # This line should never be reached given that the decfile parsing
    # run before in any standard workflow will have stumbled over the unexpected structure.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err  # pragma: no cover


def get_lineshape_settings(
    parsed_file: Tree,
) -> dict[str, dict[str, str | float]]:
    """
    Return a dictionary of all lineshape settings,
    with keys corresponding to particle names or aliases, as::

        {PARTICLE1: {'lineshape': 'NAME1',  # E.g. "LSFLAT" or "LSNONRELBW"
          'BlattWeisskopf': VALUE11,
          'ChangeMassMin': VALUE12,
          'ChangeMassMax': VALUE13},
         PARTICLE2: {'lineshape': 'NAME2',
          'BlattWeisskopf': VALUE21,
          'ChangeMassMin': VALUE22,
          'ChangeMassMax': VALUE23,
          'IncludeBirthFactor': TRUE_OR_FALSE,
          'IncludeDecayFactor': TRUE_OR_FALSE},
         ...
        }

    where not all "sub-dictionaries" may contain all and/or the same keys.

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    d: dict[str, dict[str, str | float]] = {}
    try:
        # Lineshape definitions
        for tree in parsed_file.find_data("ls_def"):
            if tree.children[1].value not in d:
                d[tree.children[1].value] = {"lineshape": tree.children[0].value}
            else:
                # This line should never be reached
                raise RuntimeError(
                    "Input parsed file does not seem to have the expected structure for the lineshape definitions."
                )  # pragma: no cover

        # Blatt-Weisskopf barrier factor for a lineshape
        for tree in parsed_file.find_data("setlsbw"):
            particle_or_alias = tree.children[0].value
            if particle_or_alias in d:
                if "BlattWeisskopf" in d[particle_or_alias]:
                    raise RuntimeError(
                        f"The Blatt-Weisskopf barrier factor for particle/alias {particle_or_alias} seems to be redefined."
                    )
                d[particle_or_alias]["BlattWeisskopf"] = float(tree.children[1].value)
            else:
                d[particle_or_alias] = {"BlattWeisskopf": float(tree.children[1].value)}

        # Upper and lower mass cuts on a lineshape
        for tree in parsed_file.find_data("changemasslimit"):
            particle_or_alias = tree.children[1].value
            if particle_or_alias in d:
                if tree.children[0].value in d[particle_or_alias]:
                    raise RuntimeError(
                        f"The upper/lower mass cut on the lineshape for particle/alias {particle_or_alias} seems to be redefined."
                    )
                d[particle_or_alias][f"{tree.children[0].value}"] = float(
                    tree.children[2].value
                )
            else:
                d[particle_or_alias] = {
                    f"{tree.children[0].value}": float(tree.children[2].value)
                }

        # Presence of the birth/decay momentum factor and form-factor
        for tree in parsed_file.find_data("inc_factor"):
            particle_or_alias = tree.children[1].value
            if particle_or_alias in d:
                if tree.children[0].value in d[particle_or_alias]:
                    raise RuntimeError(
                        f"The birth/decay momentum factor for particle/alias {particle_or_alias} seems to be redefined."
                    )
                d[particle_or_alias][f"{tree.children[0].value}"] = _str_to_bool(
                    tree.children[2].value
                )
            else:
                d[particle_or_alias] = {
                    f"{tree.children[0].value}": _str_to_bool(tree.children[2].value)
                }

        return d

    except RuntimeError:
        # Let the specific, informative "redefined"/structure diagnostics
        # raised above propagate unchanged.
        raise
    except Exception as err:
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err


def get_lineshapePW_definitions(
    parsed_file: Tree,
) -> list[tuple[list[str], int]]:
    """
    Return a list of all SetLineshapePW definitions in the input parsed file,
    of the form
    "SetLineshapePW <MOTHER> <DAUGHTER1> <DAUGHTER2> <VALUE>",
    as::

        [(['MOTHER1', 'DAUGHTER1-1', 'DAUGHTER1-2'], VALUE1),
         (['MOTHER2', 'DAUGHTER2-1', 'DAUGHTER2-2'], VALUE2),
         ...]

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.
    """
    try:
        d = []
        for tree in parsed_file.find_data("setlspw"):
            particles = [p.value for p in tree.children[:-1]]
            val = int(tree.children[3].value)
            d.append((particles, val))
        return d
    # This line should never be reached given that the decfile parsing
    # run before in any standard workflow will have stumbled over the unexpected structure.
    except Exception as err:  # pragma: no cover
        raise RuntimeError(
            "Input parsed file does not seem to have the expected structure."
        ) from err  # pragma: no cover


def get_global_photos_flag(parsed_file: Tree) -> int:
    """
    Return a boolean-like PhotosEnum enum specifying whether or not PHOTOS
    has been enabled.

    Note: PHOTOS is turned on(off) for all decays with the global flag
    yesPhotos(noPhotos).

    Parameters
    ----------
    parsed_file: Lark Tree instance
        Input parsed file.

    Returns
    -------
    out: PhotosEnum, default=PhotosEnum.no
        PhotosEnum.yes / PhotosEnum.no if PHOTOS enabled / disabled
    """
    # Check if the flag is not set more than once, just in case ...
    tree = tuple(parsed_file.find_data("global_photos"))
    if not tree:
        return PhotosEnum.no
    if len(tree) > 1:
        warnings.warn(
            "PHOTOS flag re-set! Using flag set in last ...",
            DecFileWarning,
            stacklevel=2,
        )

    end_item = tree[-1]  # Use the last one if several are present !
    val = end_item.children[0].data
    return PhotosEnum.yes if val == "yes" else PhotosEnum.no


def _str_or_float(arg: str) -> str | float:
    try:
        return float(arg)
    except ValueError:
        return arg


def _str_to_bool(arg: str) -> bool:
    if arg == "yes":
        return True
    if arg == "no":
        return False

    raise ValueError(
        f"String {arg!r} cannot be converted to boolean! Only 'yes/no' accepted."
    )  # pragma: no cover
