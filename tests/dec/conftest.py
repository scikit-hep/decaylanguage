# Copyright (c) 2018-2026, Eduardo Rodrigues and Henry Schreiner.
#
# Distributed under the 3-clause BSD license, see accompanying file LICENSE
# or https://github.com/scikit-hep/decaylanguage for details.

from __future__ import annotations

from pathlib import Path

import pytest

from decaylanguage.dec.dec import DecFileParser


@pytest.fixture
def belle2_dec_file_path() -> Path:
    return (
        Path(__file__).resolve().parents[2] / "src/decaylanguage/data/DECAY_BELLE2.DEC"
    )


@pytest.fixture
def belle2_dec_file(belle2_dec_file_path: Path) -> DecFileParser:
    parser = DecFileParser(belle2_dec_file_path)
    parser.parse()
    return parser
