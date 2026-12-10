# Copyright (c) 2018-2026, Eduardo Rodrigues and Henry Schreiner.
#
# Distributed under the 3-clause BSD license, see accompanying file LICENSE
# or https://github.com/scikit-hep/decaylanguage for details.

"""
Submodule with utilities to tabulate decay chains as a ``pandas.DataFrame``.
Decay chains are typically provided by the parser of .dec decay files,
see the ``DecFileParser`` class.

``pandas`` is an optional dependency of ``decaylanguage`` (part of the
``modeling`` extra), so it is only imported when
:func:`decay_chain_to_dataframe` is actually called. Importing this module,
and importing ``decaylanguage`` itself, does not require ``pandas``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd

    from .decay import DecayChain, DecayModeDict

__all__ = ("decay_chain_to_dataframe",)


def _params(params: str | Iterable[str | int | float]) -> str:
    """
    Normalise decay-model parameters to a single space-separated string.

    A string is returned unchanged; any other iterable is converted
    element-wise with ``str`` and joined with spaces, so that the
    ``Model params`` column of the table has one entry per decay.
    An empty iterable gives an empty string.

    Examples
    --------
    >>> _params('-0.108 0.775')
    '-0.108 0.775'
    >>> _params('')
    ''
    >>> _params([-0.108, 0.775])
    '-0.108 0.775'
    >>> _params([1, 2.5, 'abc'])
    '1 2.5 abc'
    >>> _params([])
    ''
    """
    return params if isinstance(params, str) else " ".join(map(str, params))


def _expand_decay_chains(
    mother: str, modes: Iterable[DecayModeDict]
) -> Iterator[tuple[float, list[tuple[str, str, str]]]]:
    """
    Yield every fully expanded decay chain starting from ``mother``.

    A fully expanded chain chooses one decay mode for ``mother`` and,
    recursively, one mode for every decaying daughter, so a mother with
    several modes and decaying daughters with several modes each give
    the cross-product of those choices. Each yield is a pair
    ``(bf, steps)`` where ``bf`` is the product of the branching
    fractions of all modes along the chain (the effective BF) and
    ``steps`` is the list of ``(decay, model, model_params)`` tuples along
    the chain, mother first, with ``model_params`` normalised by
    :func:`_params`.

    Parameters
    ----------
    mother: str
        Name of the mother particle of the chain.
    modes: Iterable[DecayModeDict]
        Decay modes of ``mother``, as in the ``DecayChainDict`` format
        produced by ``DecFileParser.build_decay_chains`` or
        ``DecayChain.to_dict``; a final-state entry that is a dict maps
        a decaying daughter to its own list of modes.

    Yields
    ------
    bf: float
        Effective branching fraction of the fully expanded chain.
    steps: list[tuple[str, str, str]]
        ``(decay, model, model_params)`` for each decay along the chain.

    Examples
    --------
    Single nested chain, built with ``DecayChain``:

    >>> from decaylanguage import DecayChain, DecayMode
    >>> dc = DecayChain('D0', {'D0': DecayMode(0.028, 'K_S0 pi+ pi-', model='PHSP'),
    ...                          'K_S0': DecayMode(0.692, 'pi+ pi-', model='TAUHADNU',
    ...                                              model_params=[-0.108, 0.775])})
    >>> for bf, steps in _expand_decay_chains('D0', dc.to_dict()['D0']):
    ...     print(round(bf, 6), steps)
    0.019376 [('D0 -> K_S0 pi+ pi-', 'PHSP', ''), ('K_S0 -> pi+ pi-', 'TAUHADNU', '-0.108 0.775')]

    Several modes give the cross-product of the choices, with the
    effective BF multiplied along each chain:

    >>> modes = [{'bf': 0.5, 'fs': [{'K_S0': [{'bf': 0.7, 'fs': ['pi+', 'pi-'], 'model': '', 'model_params': ''},
    ...                                       {'bf': 0.3, 'fs': ['pi0', 'pi0'], 'model': '', 'model_params': ''}]}, 'pi+'],
    ...           'model': 'PHSP', 'model_params': ''},
    ...          {'bf': 0.5, 'fs': ['pi+', 'pi-'], 'model': 'PHSP', 'model_params': ''}]
    >>> for bf, steps in _expand_decay_chains('D0', modes):
    ...     print(round(bf, 4), [step[0] for step in steps])
    0.35 ['D0 -> K_S0 pi+', 'K_S0 -> pi+ pi-']
    0.15 ['D0 -> K_S0 pi+', 'K_S0 -> pi0 pi0']
    0.5 ['D0 -> pi+ pi-']
    """
    for mode in modes:
        names: list[str] = []
        subs = []
        for part in mode["fs"]:
            if isinstance(part, str):
                names.append(part)
                continue
            for daughter, sub_modes in part.items():
                names.append(daughter)
                subs.append(_expand_decay_chains(daughter, sub_modes))
        step = (
            f"{mother} -> {' '.join(names)}",
            mode["model"],
            _params(mode["model_params"]),
        )
        for combo in itertools.product(*subs):
            yield (
                mode["bf"] * math.prod(bf for bf, _ in combo),
                [step, *itertools.chain.from_iterable(s for _, s in combo)],
            )


def decay_chain_to_dataframe(
    decaychain: dict[str, list[DecayModeDict]] | DecayChain,
    *,
    show_models: bool = True,
    show_model_params: bool = True,
) -> pd.DataFrame:
    """
    Tabulate a decay chain as a ``pandas.DataFrame``.

    Each row corresponds to one fully expanded decay chain, i.e. one
    combination of decay modes obtained by choosing one mode for the
    mother particle and, recursively, one mode for every decaying
    daughter. The ``Effective BF`` column is the effective branching fraction:
    the product of the branching fractions of all modes along the chain.
    An empty decay chain gives an empty table with the requested columns.

    Decay models and their parameters can be added as extra columns with
    ``show_models=True`` and ``show_model_params=True`` (the defaults).

    Note
    ----
    The `tabulate` package is suggested as a means to print out
    the contents of the table as a nicely formatted table.

    Parameters
    ----------
    decaychain: dict or ``DecayChain``
        Input decay chain in dict format, typically created from
        ``decaylanguage.DecFileParser.build_decay_chains`` after parsing
        a .dec decay file, or a ``decaylanguage.DecayChain`` instance.
    show_models: bool, optional, default=True
        If True, add a ``Model`` column with the decay model(s) used along
        each decay chain.
    show_model_params: bool, optional, default=True
        If True, add a ``Model params`` column with the parameters of the
        decay model(s) used along each decay chain.

    Returns
    -------
    pandas.DataFrame
        A table with columns ``Decay`` and ``Effective BF``, plus optionally
        ``Model`` and ``Model params``.

    Raises
    ------
    ModuleNotFoundError
        If ``pandas`` is not installed; install it with
        ``pip install decaylanguage[modeling]``.

    Notes
    -----
    Reading the ``Model`` and ``Model params`` columns: split each on
    ``" ; "`` and the entries line up one-to-one with the decays in
    ``Decay`` (same order: mother first, then sub-decays), with the
    ``Model params`` entry giving the parameters of the ``Model``
    entry at the same position. An empty entry means that decay has
    no model (``Model``) or no parameters (``Model params``) — e.g.
    ``"PHSP ; "`` is a ``PHSP`` decay followed by a sub-decay with
    no model.

    See also
    --------
    ``decaylanguage.DecFileParser.build_decay_chains`` for creating a decay
    chain dict from parsing a .dec file.
    ``decaylanguage.DecayChain``: class for building a decay chain programmatically.
    ``decaylanguage.DecayChainViewer``: class for visualizing decay chains.

    Examples
    --------
    >>> from decaylanguage import DecayChain, DecayMode
    >>> dm1 = DecayMode(0.028, 'K_S0 pi+ pi-', model='PHSP')
    >>> dm2 = DecayMode(0.692, 'pi+ pi-', model='TAUHADNU',
    ...                 model_params=[-0.108, 0.775])
    >>> dc = DecayChain('D0', {'D0': dm1, 'K_S0': dm2})
    >>> df = decay_chain_to_dataframe(dc)
    >>> from tabulate import tabulate
    >>> print(tabulate(df.to_dict(orient="records"), headers="keys", tablefmt="rst", floatfmt=".6g"))
    ====================================  ==============  ===============  ==============
    Decay                                   Effective BF  Model            Model params
    ====================================  ==============  ===============  ==============
    D0 -> K_S0 pi+ pi- ; K_S0 -> pi+ pi-        0.019376  PHSP ; TAUHADNU  ; -0.108 0.775
    ====================================  ==============  ===============  ==============
    """
    try:
        import pandas as pd  # noqa: PLC0415  # pylint: disable=import-outside-toplevel
    except ModuleNotFoundError as err:
        if err.name == "pandas":
            msg = (
                "decay_chain_to_dataframe requires pandas; "
                "install it with `pip install decaylanguage[modeling]`."
            )
            raise ModuleNotFoundError(msg) from err
        raise

    chain = decaychain if isinstance(decaychain, dict) else decaychain.to_dict()
    rows: list[tuple[str, float, str, str]] = []
    for mother, modes in chain.items():
        for bf, steps in _expand_decay_chains(mother, modes):
            decays, models, params = zip(*steps, strict=True)
            rows.append(
                (" ; ".join(decays), bf, " ; ".join(models), " ; ".join(params))
            )
    columns = ["Decay", "Effective BF"]
    columns += ["Model"] * show_models + ["Model params"] * show_model_params
    return pd.DataFrame(
        rows, columns=["Decay", "Effective BF", "Model", "Model params"]
    )[columns]
