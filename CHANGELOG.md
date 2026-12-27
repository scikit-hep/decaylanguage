# Changelog

## Unreleased

* Decay-file parsing and validation:
  - Ignore directories with a .dec suffix during recursive validation while
    validating nested decay files without duplicate diagnostics or counts.

## Version 1.2.0 (2026-12-16)

* New API:
  - Added `decaylanguage.decay_chain_to_dataframe` and `DecayChain.to_dataframe`
    to tabulate a decay chain as a `pandas.DataFrame`.
* Decay-file parsing and validation:
  - Updated to the latest LHCb main file DECAY.DEC.
  - Lark grammar enhancement to reject decay modes with a negative branching fraction as a parse error.
  - Treat particles with empty decay table as stable in `build_decay_chains`.
  - Correctly handle multiple `CDecay` statements for self-conjugate particles.
  - Fixed `DecFileParser.expand_decay_modes(...)` for symmetric decay modes.
  - Speed up parsing of large decay files and other parsing performance improvements.
  - Speed up building decay chains when `minimum_effective_bf` is set.
* Dependencies:
  - Require dependency on ``Particle`` >= 1.1.0
    to pick up the PDG ID scheme changes for tetraquarks and pentaquarks.
* CI and tests:
  - Improve the benchmarking suite to run on large, master, decay files.
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 1.1.4 (2026-11-17)

* API change:
  - Renamed the `pdg_name` argument to `is_pdg_name` in `DaughtersDict.charge_conjugate`, `DecayMode.charge_conjugate`, `charge_conjugate_name`, `DecFileParser.list_decay_modes` and `DecFileParser.print_decay_modes`.
* Decay-file parsing and validation:
  - Added new LHCb models and Belle-II/BES-III specific D decay models.
  - Preserve particle-property lookup errors and clarify validator syntax diagnostics.
  - Report unknown or ambiguous decay models with source locations and validate ModelAlias definitions.
  - Enhanced `DescriptorFormat` context manager to deal with nested formatters.
* Dependencies:
  - Dropped support for Python 3.10.
* Documentation:
  - Improved docstrings of the `dec` and `decay` modules.
* CI and tests:
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 1.1.3 (2026-10-30)

* Parsing of decay files (aka .dec files):
  - Added very new Belle-II EvtGen model.
  - Fixed `DecFileParser.expand_decay_modes` method.
* Decay-file validation:
  - Minor improvements to warnings.

## Version 1.1.2 (2026-10-09)

* Parsing of decay files (aka .dec files):
  - Added latest EvtGen models from Belle-II and LHCb.
  - Minor improvements to documentation.
* Decay-file validation:
  - Added new checks (warnings and diagnostics) for misleading/misconfigured Alias and ChargeConj statements,
    and for ChargeConj statements for self-conjugate particles.
  - Added tests for all new functionality.
* Dependencies:
  - Added support for Python 3.15.
* CI and tests:
  - Improved typing in tests.
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 1.1.1 (2026-08-04)

* Decay-file validation:
  - Renamed diagnostic `DLW003` to `decay-cdecay-conflict` to describe a
    particle defined by both `Decay` and `CDecay`.
  - Added `DLW002` (`duplicate-cdecay`) for repeated `CDecay` statements;
    later occurrences are now ignored.
  - Renumbered `missing-copydecay-source` to `DLW006`.
* CI and tests:
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 1.1.0 (2026-07-27)

* Parsing of decay files (aka .dec files):
  - Updated to the latest LHCb main file DECAY.DEC.
  - Added the `decaylanguage-validate` script and a pre-commit hook for validating
    EvtGen `.dec` files with selectable diagnostic codes.
* Dependencies:
  - Package dependent on ``NumPy`` >= 1.26.0 and ``plumbum`` >=1.9.0.
* CI and tests:
  - Added validation of this repository's own decay files and a
    downstream-style installation test for the published decay-file pre-commit
    hook.
  - Improved testing of all package submodules.

## Version 1.0.0 (2026-06-25)

* Parsing of decay files (aka .dec files):
  - Performance improvements in `DecFileParser`, with caching and lazily-built indexing where possible.
  - A couple of fixes related to the decay file parser.
  - Various improvements to the code, for more robustness.
  - Typing modernisations.
  - Code simplifications to various helper functions.
  - Updated the `known_decay_models` comment in `dec/enums.py` to reflect that
    the list is injected via `edit_terminals` rather than a static grammar terminal.
* Universal representation of decay chains:
  - Added `DaughtersDict.__sub__`, returning a `DaughtersDict` (mirrors `__add__`).
  - Fixed `DecayChain.from_dict` so it can read back its own `to_dict` output when the same particle
    appears more than once with an identical sub-decay (e.g. `eta -> pi0 pi0` with `pi0 -> gamma gamma`);
    genuinely conflicting redefinitions still raise.
  - `DecayChainViewer` now uses a per-instance node counter,
    so rendering the same chain twice yields identical, reproducible DOT output.
  - `DecayChainViewer` now HTML-escapes particle names in its fallback label path,
     producing valid DOT for names containing `&`, `<`, `>`.
  - Modernisations in `decay/` and `utils/`.
  - Other minor fixes.
* Modeling submodule (`modeling/`):
  - Migrated `ModelDecay` and `AmplitudeChain` to modern `@attrs.define`/`attrs.field`.
  - Several AmpGen to GooFit conversion fixes (fix/free flags, polar-to-cartesian error propagation, spin factor mappings, state leakage, output formatting, and more).
  - Various other fixes and minor improvements.
* Utilities submodule:
  - Fixed a bug in `split()` where a trailing comma was not handled correctly
    (e.g. `split("a,")` returned `["a,"]` instead of `["a", ""]`).
  - Fixed `filter_lines()` to collect matched lines and residuals in a single pass
    instead of running the regex twice per line.
* Documentation:
  - Expanded the README to cover recently added, Flavour-Physics-oriented features:
    inspecting decay modes (`list_decay_modes`, `print_decay_modes`, `expand_decay_modes`),
    pruning decay chains via `build_decay_chains(..., minimum_effective_bf=...)`
    and annotating them with `DecayChainViewer(..., show_effective_bf=True)`,
    and text-based decay-chain tools (`to_string`, `print_as_tree`, `flatten`,
    `DaughtersDict` arithmetic and charge conjugation).
* Dependencies:
  - Moved `numpy`, `pandas` and `plumbum` into an optional `decaylanguage[modeling]` extra; they are only needed by the `modeling` subpackage and the command-line interface. Core `.dec` parsing and decay-chain functionality no longer pull them in.
* Miscellaneous - typing:
  - Reviewed and reduced `# type: ignore` comments across submodules.
* CI and tests:
  - Minor updates of tests for Particle 1.0.0
  - Several improvements, enhancements and clean_ups.
  - Removed dead `filterwarnings` ignore for PyArrow/pandas deprecation (pandas >=2.2.2 no longer emits it).
  - Trimmed mypy pre-commit hook's `additional_dependencies` to only what the covered code actually imports (`particle`, `hepunits`).
  - Raised minimum dependency floors to oldest versions with cp310 wheels: `numpy>=1.21.6`, `pandas>=1.4`.

## Version 0.20.4 (2026-04-16)

* Parsing of decay files (aka .dec files):
  - An extra optional argument called `minimum_effective_bf` to filter decay chains based on their effective branching fraction; added related validation and benchmark tests.
* Universal representation of decay chains:
  - Added `show_effective_bf` argument to `DecayChainViewer`.
* Added a comprehensive ReadTheDocs documentation.
* CI and tests:
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 0.20.3 (2026-03-06)

* Parsing of decay files (aka .dec files):
  - Speed improvements in building decay chains; added a related benchmark test.
* Dependencies:
  - Dropped support for Python 3.9.
* CI and tests:
  - Updates and improvements to pre-commit hooks and CI YAML files.

## Version 0.20.2 (2026-01-10)

* Dependencies:
  - Added support for Python 3.14.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.20.1 (2025-10-02)

* Dependencies:
  - Package dependent on ``Particle`` >= 0.26.0 and `hepunits` >= 2.4.0.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.20.0 (2025-08-15)

* Parsing of decay files (aka .dec files):
  - Updated to the latest Belle II's main DECAY.DEC file.
* Miscellaneous:
  - Remove invalid `-y` argument to `uv pip install` in the nox script.
* CI and tests:
  - Updates and clean-up to pre-commit hooks and CI YAML files.

## Version 0.19.0 (2025-07-04)

* Dependencies:
  - Package dependent on ``Particle`` >= 0.25.4 and `hepunits` >= 2.3.5 to adapt to change in `Particle`.
  - Removed support for Python 3.8.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.6 (2025-01-17)

* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.5 (2024-10-07)

* Parsing of decay files (aka .dec files):
  - Remove deprecated method DecFileParser.load_grammar.
* Miscellaneous:
  - Added support for Python 3.13.
  - Added attestations.
* CI and tests:
  - Codecov back working again - required tokens.
  - Faster CI with `uv`.
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.4 (2024-08-09)

* Parsing of decay files (aka .dec files):
  - Fixes for a couple of bugs.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.3 (2024-05-29)

* Parsing of decay files (aka .dec files):
  - Added new EvtGen models for full support for all known Belle-II and LHCb models.
* Dependencies:
  - Support for Python 3.12 added and support for Python 3.7 removed.
* Miscellaneous:
  - Moved to PyPI Trusted Publishers.
  - Use Ruff format instead of Black.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.2 (2024-02-08)

* Parsing of decay files (aka .dec files):
  - EvtGen "Particle" statement understands optional widths.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.1 (2023-12-21)

* Parsing of decay files (aka .dec files):
  - Dynamically supply a list of decay models to the parsing grammar.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.18.0 (2023-12-01)

* Parsing of decay files (aka .dec files):
  - Major update of test suite to verify all EvtGen models are parsed correctly.
  - Hence full support for all known Belle-II and LHCb EvtGen models.
  - Lark parser grammar for decay files parsing refactored and simplified.
  - Minor fixes to decay model parsing.
  - Better type hints in decay file parsing classes.
  - General test suite enhanced.
* Miscellaneous:
  - Modernisation of Ruff configuration in `pyproject.toml`.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.17.0 (2023-10-18)

* Parsing of decay files (aka .dec files):
  - Introduced at test suite to verify that all EvtGen models are parsed correctly (half work done).
  - Fixed an LHCb decay model name.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.16.0 (2023-07-25)

* Parsing of decay files (aka .dec files):
  - Updated to the latest LHCb main file DECAY.DEC.
  - Significant enhancements, improvements and simplifications to the parsing Lark grammar.
  - Allow dec file Decay statements to effectively be able to set a particle as stable.
    The package can now successfully parse all 8000-ish LHCb decay files.
  - Test suite enhanced with various new tests.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.5 (2023-07-21)

* Parsing of decay files (aka .dec files):
  - Addition of get methods and tests for recently added EvtGen keywords.
  - Minor clean-up.
* Modeling for GooFit/AmpGen:
  - Fix in generating code for mass combinations in cascade decays.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.4 (2023-06-30)

* Parsing of decay files (aka .dec files):
  - Added support for many new EvtGen models and keywords (mostly for LHCb).
  - Added first implementation of decay descriptors, decay chains represented as strings.
  - Added support for empty or minimalistic decay files.
* Universal representation of decay chains:
  - Several enhancements,e.g. for handling of decay descriptors.
  - Improvements to type hints.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.3 (2023-04-06)

* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.2 (2023-03-28)

* Universal representation of decay chains:
  - Better test coverage for dec and decay submodules.
* Modeling for GooFit/AmpGen:
  - Major update to AmpGen2GooFit parsing.
* Miscellaneous:
  - Moved over to using Ruff.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.1 (2023-02-02)

* Universal representation of decay chains:
  - Test suite extended for a significantly better test coverage.
* CI and tests:
  - Run doctests via pytest.
  - Updates to pre-commit hooks and CI YAML files.

## Version 0.15.0 (2022-11-08)

* Dependencies:
  - Package dependent on ``Particle`` version 0.21.x.
  - Adapted to Python 3 only Lark 1.x series.
  - Support for Python 3.11 added and support for Python 3.6 removed.
* Parsing of decay files (aka .dec files):
  - Updated to the latest Belle II main file DECAY.DEC.
  - Added support for ModelAlias keyword used in Belle II decay files.
* Miscellaneous:
  - Added a CITATION.cff file.
  - Moved over to using hatchling.
  - Started using AllContributors to acknowledge contributions explicitly.
* CI and tests:
  - Updates to pre-commit hooks and CI YAML files.
  - Various improvements to the CI.

## Version 0.14.2 (2022-07-11)

* Parsing of decay files (aka .dec files):
  - Minor improvements such as in type checking.
  - Documentation updates.
  - More tests.
* CI and tests:
  - Several improvements to GHAs.
  - Various hooks version updates.
  - Added a `dependabot.yml`.

## Version 0.14.1 (2022-02-03)

* Universal representation of decay chains:
  - Extra documentation and examples of usage.
  - Test suite extended.
* Miscellaneous:
  - Type checking introduced.
* Tests:
  - CI now tests the notebooks as well.
  - Various hooks version updates.

## Version 0.14.0 (2022-01-17)

Package dependent on Python 3 only ``Particle`` version 0.20.
Otherwise identical to series 0.13.

## Version 0.13.1 (2022-01-15)

* Universal representation of decay chains:
  - Adapt DOT representations to work with graphviz >= 0.19, which broke the API removing `_repr_svg_()`.
* Tests:
  - Various hooks version updates.

## Version 0.13.0 (2021-11-10)

* Dependencies:
  - Dropped Python 2 (2.7) support.
  - Added support for Python 3.10 and dropped 3.5.
  - Dependency on `lark-parser` upgraded to recent versions.
* Tests:
  - Dependency on Pytest upgraded.
  - Added new pre-commit hooks and updated various versions of existing hooks.
* Miscellaneous:
  - Added Nox support.

## Version 0.12.0 (2021-09-02)

* Dependencies:
  - Package dependent on ``Particle`` version 0.16.
  - Support for Python 3.5 removed.
* Universal representation of decay chains:
  - Documentation updates.
* Tests:
  - CI enhanced adding isort checks to pre-commit hooks.
  - Various hooks version updates.

## Version 0.11.4 (2021-08-23)

* CI and tests:
  - Run the CI on Linux, MacOS and Windows.
  - Re-added coverage tests replacing Coveralls with Codecov.
  - Removed Azure pipelines since superseded by GitHub Actions.

## Version 0.11.3 (2021-07-28)

* Parsing of decay files (aka .dec files):
  - Fix to parsing of a couple of decay models (subtletly of Lark parsing priorities).
* Miscellaneous:
  - CI updates.

## Version 0.11.2 (2021-06-24)

* Universal representation of decay chains:
  - ``DecFileParser.print_decay_modes()`` enhanced.
  - Fix to visualisation of ``DecayChainViewer`` instances in notebooks.
* Miscellaneous:
  - CI improvements and updates.

## Version 0.11.1 (2021-06-07)

* Notebook clean-ups and improvement to ``environment.yml``.

## Version 0.11.0 (2021-05-28)

* Universal representation of decay chains:
  - More documentation and testing.
  - Allow default class method `DecayMode.from_pdgids()` mimicking the default constructor `DecayMode()`.
  - Fix in logic of ``DecayChain.flatten()``.
  - `DecayChainViewer` class adapted to make use of ``graphviz``.
* Dependencies:
  - Got rid of dependency on ``pydot``, as the package is no longer maintained.
  - Replaced with dependency on ``graphviz``, made a requirement.
* Tests:
  - Check for some expected warnings, to get rid of obvious warnings.
* Miscellaneous:
  - Follow Scikit-HEP org guidelines for code development and packaging.

## Version 0.10.3 (2021-03-23)

* Miscellaneous:
  - Code refactored in the CI by Sourcery.ai.
  - Updates to versions of pre-commit hooks.

## Version 0.10.2 (2021-01-19)

* Parsing of decay files (aka .dec files):
  - New decay models as taken from most-recent EvtGen documentation.

## Version 0.10.1 (2020-12-10)

* Environment YAML file updated to ``Particle`` version 0.14.

## Version 0.10.0 (2020-12-10)

* Dependencies:
  - Package dependent on ``Particle`` version 0.14.
* Miscellaneous:
  - Pre-commit hooks added - Black formatting, check-manifest, etc.

## Version 0.9.1 (2020-11-04)

* Parsing of decay files (aka .dec files):
  - ``DecFileParser`` class enhanced to understand EvtGen's CopyDecay statement in decay files.
* Tests:
  - Added tests for Python 3.8 and 3.9 on Windows.
* Miscellaneous:
  - Conda badge added to the README, since package now available in Conda.

## Version 0.9.0 (2020-10-31)

* Dependencies and Python version support:
  - Package dependent on ``Particle`` version 0.13.
  - Support for Python 3.9 added.

## Version 0.8.0 (2020-09-29)

* Dependencies:
  - Package dependent on ``Particle`` version 0.12.

## Version 0.7.0 (2020-08-13)

* Dependencies:
  - Package dependent on ``Particle`` version 0.11.
  - Dependencies on `lark-parser` and others upgraded.


## Version 0.6.2 (2020-06-05)

* Dependencies:
  - Package dependency on ``pydot`` made a requirement.


## Version 0.6.1 (2020-01-15)

* Parsing of decay files (aka .dec files):
  - Simplifications in various methods of class ``DecFileParser``.
  - A couple more tests added.
* Minor fixes.


## Version 0.6.0 (2020-01-10)

* Parsing of decay files (aka .dec files):
  - Master Belle II DECAY.DEC file added to the package.
  - Certain ``DecFileParser`` class methods made more versatile.
  - ``Lark`` parsing grammar file improved.
* Universal representation of decay chains:
  - Classes ``DecayChain``, ``DecayMode``, ``DaughtersDict`` and ``DecayChainViewer`` enhanced.
* Dependencies and Python version support:
  - Package dependent on ``Particle`` versions 0.9.
  - Support for Python 3.8 added.


## Version 0.5.3 (2019-10-28)

* Dict-like representation of particle decay chains improved.
* Documentation added to README.


## Version 0.5.2 (2019-10-23)

* Parsing of decay files (aka .dec files):
  - New Belle II decay models added.
* README updated to provide basic coverage of recent new features.
* Clean-up of obsolete files.


## Version 0.5.1 (2019-10-14)

* Universal representation of decay chains:
  - Classes ``DecayChain`` and ``DecayMode`` enhanced.
  - Tests for class ``DecayChain`` added.
* Parsing of decay files (aka .dec files):
  - ``DecFileParser`` class extended.


## Version 0.5.0 (2019-10-11)

* Universal representation of decay chains:
  - Class ``DecayChain`` introduced.
  - Classes ``DaughtersDict`` and ``DecayMode`` enhanced.
* Changes in API:
  - ``DecFileParser.build_decay_chain()`` renamed to ``DecFileParser.build_decay_chains()``.
* Package dependent on ``Particle`` package version 0.6.


## Version 0.4.0 (2019-09-02)

* Package dependent on ``Particle`` version 0.6.0.
  Otherwise identical to version 0.3.2.


## Version 0.3.2 (2019-08-29)

* Parsing of decay files (aka .dec files):
  - ``DecFileParser`` class extended to understand JETSET definitions.
* Visualisation of decay chains:
  - ``DecayChainViewer`` class simplified and improved.
  - Decay chain DOT graphs now display HTML particle names.
  - More tests.


## Version 0.3.1 (2019-07-18)

* Parsing of decay files (aka .dec files):
  - Update to latest LHCb DECAY.DEC file.
* Visualisation of decay chains:
  - ``DecayChainViewer`` class made more robust.
  - Better tests.
* Miscellaneous:
  - Demo notebook updated.
  - README updated with latest package functionality.
  - Python wheels generation added.
  - Zenodo DOI badge added to README.


## Version 0.3.0 (2019-06-26)

* Decays modelling:
  - Updates to Mint related particle data files.
* Parsing of decay files (aka .dec files):
  - Lark parser files added, for ``.dec`` decay files.
  - ``DecFileParser`` class introduced, with documentation and test suite.
  - Various ``.dec`` test decay files added.
* Visualisation of decay chains:
  - ``DecayChainViewer`` class introduced, with documentation and test suite.
* Universal representation of decay chains:
  - First "building block" classes ``DaughtersDict`` and ``DecayMode`` introduced,
    with documentation and test suite.
* Package dependencies:
  - Package made dependent on Scikit-HEP's ``Particle`` package.
  - Redundant code removed.
* Continuous integration:
  - CI with Azure pipelines introduced.
  - CI with Travis and AppVeyor removed.
* Miscellaneous:
  - Demo notebook added, with a launcher for Binder.
  - Copyright statements added to repository files.
  - General clean-up and minor bug fixes.


## Version 0.2.0 (2018-08-02)

* First release as part of Scikit-HEP.
* Using new data package with ``importlib_resources`` (or ``importlib.resources`` on Python 3.7).
* Better docs and examples.
* Some method renaming.
* Generalized converter script.


## Version 0.1.0 (2018-03-13)

* First release on PyPI.
