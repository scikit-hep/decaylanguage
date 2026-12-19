# Copyright (c) 2018-2026, Eduardo Rodrigues and Henry Schreiner.
#
# Distributed under the 3-clause BSD license, see accompanying file LICENSE
# or https://github.com/scikit-hep/decaylanguage for details.

from __future__ import annotations

import io
import pickle
import sys
from pathlib import Path

import pytest
from lark import Token, Tree, UnexpectedToken
from lark.exceptions import VisitError

from decaylanguage.dec.dec import (
    AmbiguousDecayModelError,
    ChargeConjugateReplacement,
    DecayAndCDecayWarning,
    DecayModelAliasReplacement,
    DecayModelError,
    DecayModelParamValueReplacement,
    DecayNotFound,
    DecFileNotParsed,
    DecFileParser,
    DecFileWarning,
    DuplicateCDecayWarning,
    DuplicateDecayWarning,
    InvalidModelAliasError,
    MisconfiguredAliasWarning,
    MisconfiguredChargeConjWarning,
    MissingCDecaySourceWarning,
    MissingCopyDecaySourceWarning,
    ParticlePropertyError,
    SelfChargeConjWarning,
    SelfConjugateCDecayWarning,
    UnknownDecayModelError,
    _build_lark_parser,
    get_branching_fraction,
    get_decay_mother_name,
    get_final_state_particle_names,
    get_final_state_particles,
    get_model_name,
    get_model_parameters,
)
from decaylanguage.dec.enums import PhotosEnum

DIR = Path(__file__).parent.resolve()


def test_default_constructor() -> None:
    p = DecFileParser()
    assert p is not None


@pytest.mark.parametrize("alias", [False, True])
def test_unknown_particle_default_width_error(alias: bool) -> None:
    content = "Alias MyParticle UNKNOWN_PARTICLE\n" if alias else ""
    name = "MyParticle" if alias else "UNKNOWN_PARTICLE"
    parser = DecFileParser.from_string(content + f"Particle {name} 1.0\nEnd\n")
    if alias:
        with pytest.warns(MisconfiguredAliasWarning, match="MyParticle"):
            parser.parse()
    else:
        parser.parse()
    with pytest.raises(
        ParticlePropertyError, match="unknown to the particle table"
    ) as caught:
        parser.get_particle_property_definitions()
    assert caught.value.particle_name == name
    assert "UNKNOWN_PARTICLE" in str(caught.value)
    assert "explicit width" in str(caught.value)
    restored = pickle.loads(pickle.dumps(caught.value))
    assert str(restored) == str(caught.value)
    assert restored.__dict__ == caught.value.__dict__


def test_particle_with_unavailable_default_width() -> None:
    parser = DecFileParser.from_string("Particle d 1.0\nEnd\n")
    parser.parse()
    with pytest.raises(ParticlePropertyError, match="has no known width"):
        parser.get_particle_property_definitions()


@pytest.mark.parametrize("name", ["UNKNOWN_PARTICLE", "d"])
def test_explicit_particle_width_does_not_require_table_properties(name: str) -> None:
    parser = DecFileParser.from_string(f"Particle {name} 1.0 0.25\nEnd\n")
    parser.parse()
    assert parser.get_particle_property_definitions() == {
        name: {"mass": 1.0, "width": 0.25}
    }


def test_constructor_1_file() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")

    assert p is not None
    assert len(p._dec_file_names) == 1


def test_constructor_multiple_files() -> None:
    p = DecFileParser(
        DIR / "../data/test_Xicc2XicPiPi.dec", DIR / "../data/test_Bc2BsPi_Bs2KK.dec"
    )

    with pytest.warns(MissingCDecaySourceWarning, match="anti-Xi_cc-sig") as record:
        p.parse()
    assert len(record) == 1

    assert len(p._dec_file_names) == 2
    assert p.number_of_decays == 7


def test_from_string() -> None:
    s = """Decay pi0
0.988228297   gamma   gamma                   PHSP;
0.011738247   e+      e-      gamma           PI0_DALITZ;
0.000033392   e+      e+      e-      e-      PHSP;
0.000000065   e+      e-                      PHSP;
Enddecay
"""

    p = DecFileParser.from_string(s)
    p.parse()

    assert p.number_of_decays == 1


def test_double_parsing() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()
    # The second call to parse() issues the warning
    # DecFileWarning: Input file being re-parsed ...
    with pytest.warns(DecFileWarning, match="Input file being re-parsed ...") as record:
        p.parse()
    assert len(record) == 1


def test_unknown_decfile() -> None:
    with pytest.raises(FileNotFoundError):
        DecFileParser("non-existent.dec")


def test_minimalistic_decfile() -> None:
    p = DecFileParser(DIR / "../data/minimalistic.dec")
    p.parse()
    assert p.number_of_decays == 0


def test_non_parsed_decfile() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    with pytest.raises(DecFileNotParsed):
        p.list_decay_mother_names()


def test_decfile_defining_stable_particle() -> None:
    p = DecFileParser(DIR / "../data/test_stable-particle.dec")
    p.parse()

    assert (
        p.number_of_decays == 1
    )  # The decay of K_S0, even if no decay modes are defined
    assert p.list_decay_modes("K_S0") == []


def test_non_existent_decay() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()
    with pytest.raises(DecayNotFound):
        p.list_decay_modes("XYZ")


def test_negative_branching_fraction_is_a_parse_error() -> None:
    p = DecFileParser.from_string(
        """Decay pi0
0.988228297   gamma   gamma                   PHSP;
-0.011738247  e+      e-      gamma           PI0_DALITZ;
Enddecay
"""
    )
    with pytest.raises(UnexpectedToken) as caught:
        p.parse()
    # The offending decay mode is rejected, with a pointer to the sign
    assert (caught.value.line, caught.value.column) == (3, 1)
    assert "NON_NEGATIVE_NUMBER" in caught.value.expected


@pytest.mark.parametrize("branching_fraction", ["-0.5", "-.5", "-0.0"])
def test_negative_branching_fraction_forms_are_rejected(
    branching_fraction: str,
) -> None:
    p = DecFileParser.from_string(
        f"""Decay pi0
{branching_fraction} gamma gamma PHSP;
Enddecay
"""
    )
    with pytest.raises(UnexpectedToken) as caught:
        p.parse()
    assert (caught.value.line, caught.value.column) == (2, 1)


@pytest.mark.parametrize(
    ("branching_fraction", "expected"),
    [("0.5", 0.5), ("+0.5", 0.5), (".5", 0.5), ("5.", 5.0)],
)
def test_non_negative_branching_fraction_forms_are_accepted(
    branching_fraction: str, expected: float
) -> None:
    p = DecFileParser.from_string(
        f"""Decay pi0
{branching_fraction} gamma gamma PHSP;
Enddecay
"""
    )
    p.parse()
    decayline = next(iter(p._parsed_decays[0].find_data("decayline")))
    assert get_branching_fraction(decayline) == pytest.approx(expected)


def test_no_grammar_loading_by_default() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    assert not p.grammar_loaded


def test_default_grammar_loading() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    assert p.grammar() is not None
    assert p.grammar_loaded


def test_string_representation() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")

    assert "n_decays" not in p.__str__()

    p.parse()
    assert "n_decays=5" in p.__str__()


def test_copydecay_statement_parsing() -> None:
    p = DecFileParser(DIR / "../data/test_CopyDecay_RemoveDecay.dec")
    p.parse()

    assert len(p.dict_decays2copy()) == 2
    assert p.number_of_decays == 4  # 2 original + 2 copied
    assert p.list_decay_modes("phi_copy") == p.list_decay_modes("phi")


def test_copydecay_statement_with_missing_decay_statement() -> None:
    s = """Alias phi_copy phi
CopyDecay phi_copy phi
End"""

    dfp = DecFileParser.from_string(s)

    with pytest.warns(MissingCopyDecaySourceWarning):
        dfp.parse()


def test_definitions_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert len(p.dict_definitions()) == 24


def test_aliases_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert len(p.dict_aliases()) == 136


def test_alias_to_itself() -> None:
    s = """Alias   B0sig   B0sig
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredAliasWarning):
        p.parse()


def test_alias_not_aliased_to_standard_particle_name() -> None:
    s = """Alias   B0sig   B0Alias
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredAliasWarning):
        p.parse()


def test_alias_name_is_standard_particle_name() -> None:
    s = """Alias   B0   B0
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredAliasWarning):
        p.parse()


def test_alias_statement_swapped() -> None:
    s = """Alias   B0   B0sig
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredAliasWarning):
        p.parse()


def test_model_aliases_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert len(p.dict_model_aliases()) == 7
    assert p.dict_model_aliases()["SLBKPOLE_DtoKlnu"] == [
        "SLBKPOLE",
        "1.0",
        "0.303",
        "1.0",
        "2.112",
    ]

    assert p.dict_model_aliases()["SLBKPOLE_Dtopilnu"] == [
        "SLBKPOLE",
        "1.0",
        "0.281",
        "1.0",
        "2.010",
    ]


def test_charge_conjugates_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert len(p.dict_charge_conjugates()) == 77


def test_ChargeConj_minimalistic_and_incomplete() -> None:
    """
    ChargeConj statements for non-self-conjugate particles are unnecessary/irrrelevant
    but are not wrong.
    """
    s = """ChargeConj   D-   D+
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredChargeConjWarning):
        p.parse()


def test_ChargeConj_statement_mixed() -> None:
    s = """ChargeConj   D+sig   D-
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredChargeConjWarning):
        p.parse()


def test_ChargeConj_statement_mixed_swapped() -> None:
    s = """ChargeConj   D-   D+sig
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(MisconfiguredChargeConjWarning):
        p.parse()


def test_ChargeConj_with_related_Aliases() -> None:
    """
    ChargeConj statements for non-self-conjugate particles defined via aliases are necessary/relevant.
    """
    s = """Alias   D+sig   D+
Alias   D-sig   D-
ChargeConj   D-sig   D+sig
End
"""
    p = DecFileParser.from_string(s)
    p.parse()


def test_ChargeConj_minimalistic_and_incomplete_with_Alias() -> None:
    """
    A ChargeConj statement for non-self-conjugate particles defined via aliases is necessary/relevant,
    though this file is of course incomplete since it misses Alias statements
    specifying to what the alias names in ChargeConj actually refer to.
    """
    s = """ChargeConj   D-sig   D+sig
End
"""
    p = DecFileParser.from_string(s)
    p.parse()


def test_ChargeConj_with_related_Alias_for_self_conjugate() -> None:
    """
    A ChargeConj statement for a self-conjugate particle defined via an alias is necessary/relevant
    since the combination of the two statements is what specifies the self-conjugate nature
    of the particle alias.
    """
    s = """Alias My_phi phi
ChargeConj My_phi My_phi
End
"""
    p = DecFileParser.from_string(s)
    p.parse()


def test_ChargeConj_minimalistic_and_incomplete_for_self_conjugate() -> None:
    """
    A ChargeConj statement for a self-conjugate particle defined via an alias is necessary/relevant,
    though this file is of course incomplete since it misses the Alias statement
    specifying to what the alias name in ChargeConj actually refers to.
    """
    s = """ChargeConj My_phi My_phi
End
"""
    p = DecFileParser.from_string(s)
    p.parse()


def test_ChargeConj_self_conjugate() -> None:
    """A ChargeConj statement for a non-alias self-conjugate particle is redundant / a buglet."""
    s = """ChargeConj   phi   phi
End
"""
    p = DecFileParser.from_string(s)
    with (
        pytest.warns(MisconfiguredChargeConjWarning),
        pytest.warns(
            SelfChargeConjWarning,
            match="Found 'ChargeConj' statements for the following non-alias self-conjugate particles",
        ),
    ):
        p.parse()


def test_particle_property_definitions() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.get_particle_property_definitions() == {
        "MyK*0": {"mass": 0.892, "width": 0.051},
        "MyPhi": {"mass": 1.02, "width": 0.004},
        "rho0": {"mass": 0.8, "width": 0.2},
        "MyRho0": {"mass": 0.77, "width": 0.1474},
        "chi_c0": {"mass": 3.42, "width": 0.0124},
    }


def test_pythia_definitions_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.dict_pythia_definitions() == {
        "PythiaAliasParam": {
            "ParticleDecays:sophisticatedTau": 3.0,
            "ParticleDecays:tauPolarization": -1.0,
        },
        "PythiaBothParam": {
            "Init:showChangedParticleData": "off",
            "Init:showChangedSettings": "off",
            "Next:numberShowEvent": 0.0,
            "ParticleDecays:mixB": "off",
        },
    }


def test_jetset_definitions_parsing() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.dict_jetset_definitions() == {
        "MSTU": {1: 0, 2: 0},
        "PARU": {11: 0.001},
        "MSTJ": {26: 0},
        "PARJ": {21: 0.36},
    }


def test_dict_lineshape_settings() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.dict_lineshape_settings() == {
        "MyK*0": {
            "lineshape": "LSNONRELBW",
            "BlattWeisskopf": 0.0,
            "ChangeMassMin": 0.5,
            "ChangeMassMax": 3.5,
        },
        "MyPhi": {
            "lineshape": "LSNONRELBW",
            "BlattWeisskopf": 0.0,
            "ChangeMassMin": 1.0,
            "ChangeMassMax": 1.04,
        },
        "MyKS0pipi": {
            "lineshape": "LSFLAT",
            "ChangeMassMin": 1.1,
            "ChangeMassMax": 2.4,
        },
        "rho0": {
            "lineshape": "LSNONRELBW",
            "BlattWeisskopf": 3.0,
            "ChangeMassMax": 0.9,
            "ChangeMassMin": 0.7,
            "IncludeBirthFactor": False,
            "IncludeDecayFactor": True,
        },
    }


def test_list_lineshapePW_definitions() -> None:
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.list_lineshapePW_definitions() == [
        (["D_1+", "D*+", "pi0"], 2),
        (["D_1+", "D*0", "pi+"], 2),
        (["D_1-", "D*-", "pi0"], 2),
        (["D_1-", "anti-D*0", "pi-"], 2),
        (["D_10", "D*0", "pi0"], 2),
        (["D_10", "D*+", "pi-"], 2),
        (["anti-D_10", "anti-D*0", "pi0"], 2),
        (["anti-D_10", "D*-", "pi+"], 2),
    ]


def test_global_photos_flag() -> None:
    """
    Check that PHOTOS is on for all decays.
    """
    p = DecFileParser(DIR / "../data/defs-aliases-chargeconj.dec")
    p.parse()

    assert p.global_photos_flag()


def test_global_photos_off() -> None:
    """
    Check that PHOTOS is off for all decays.
    """
    s = """
    # Turn off PHOTOS for all decays
    noPhotos

    Decay D0
      1.0   K-      pi+        PHSP;
    Enddecay
    """
    p = DecFileParser.from_string(s)
    p.parse()

    assert p.global_photos_flag() == PhotosEnum.no


def test_missing_global_photos_flag() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert not p.global_photos_flag()


def test_duplicated_global_photos_flag() -> None:
    s = """
    # Turn on PHOTOS for all decays
    yesPhotos
    yesPhotos

    Decay D0
      1.0   K-      pi+        PHSP;
    Enddecay
    """
    p = DecFileParser.from_string(s)
    p.parse()

    # The following call issues the warning
    # DecFileWarning: PHOTOS flag re-set! Using flag set in last ...
    with pytest.warns(
        DecFileWarning, match="PHOTOS flag re-set! Using flag set in last ..."
    ) as record:
        assert p.global_photos_flag() == PhotosEnum.yes
    assert len(record) == 1


def test_duplicated_global_photos_flag_take_last() -> None:
    s = """
    # Turn on PHOTOS for all decays
    noPhotos
    yesPhotos

    Decay D0
      1.0   K-      pi+        PHSP;
    Enddecay
    """
    p = DecFileParser.from_string(s)
    p.parse()
    # The following call issues the warning
    # DecFileWarning: PHOTOS flag re-set! Using flag set in last ...
    with pytest.warns(
        DecFileWarning, match="PHOTOS flag re-set! Using flag set in last ..."
    ) as record:
        assert p.global_photos_flag() == PhotosEnum.yes
    assert len(record) == 1


def test_list_charge_conjugate_decays() -> None:
    p = DecFileParser(DIR / "../data/test_Bd2DmTauNu_Dm23PiPi0_Tau2MuNu.dec")
    p.parse()

    assert p.list_charge_conjugate_decays() == [
        "MyD+",
        "MyTau+",
        "Mya_1-",
        "anti-B0sig",
    ]


def test_simple_dec() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.list_decay_mother_names() == ["D*+", "D*-", "D0", "D+", "pi0"]

    assert p.list_decay_modes("D0") == [["K-", "pi+"]]


def test_with_missing_info() -> None:
    """
    This decay file misses a ChargeConj statement relating the particle aliases
    Xi_cc+sig and anti-Xi_cc-sig. As a consequence, only 3 decays are parsed
    and the following warning is issued:
    ``
    Corresponding 'Decay' statement for 'CDecay' statement(s) of following particle(s) not found:
    anti-Xi_cc-sig.
    Skipping creation of these charge-conjugate decay trees.
      warnings.warn(msg)
    ``
    """
    p = DecFileParser(DIR / "../data/test_Xicc2XicPiPi.dec")

    with pytest.warns(MissingCDecaySourceWarning, match="anti-Xi_cc-sig") as record:
        p.parse()

    assert len(record) == 1

    # Decay of anti-Xi_cc-sig missing
    assert p.number_of_decays == 3
    assert "anti-Xi_cc-sig" not in p.list_decay_mother_names()

    # CDecay statements
    assert "anti-Xi_cc-sig" in p.list_charge_conjugate_decays()


def test_decay_mode_details() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    tree_Dp = p._find_decay_modes("D+")[0]
    output = {
        "bf": 1.0,
        "fs": ["K-", "pi+", "pi+", "pi0"],
        "model": "PHSP",
        "model_params": "",
    }
    assert p._decay_mode_details(tree_Dp, display_photos_keyword=False) == output


def test_decay_model_parsing() -> None:
    """
    This module tests building blocks rather than the API,
    hence the "strange" way to access parsed Lark Tree instances.
    """
    p = DecFileParser(DIR / "../data/test_Bd2DstDst.dec")
    p.parse()

    # Simple decay model without model parameters
    dl = p._parsed_decays[2].children[1]  # 'MySecondD*+' Tree
    assert get_model_name(dl) == "VSS"
    assert get_model_parameters(dl) == ""

    # Decay model with a set of floating-point model parameters
    dl = p._parsed_decays[0].children[1]  # 'B0sig' Tree
    assert get_model_name(dl) == "SVV_HELAMP"
    assert get_model_parameters(dl) == [0.0, 0.0, 0.0, 0.0, 1.0, 0.0]

    # Decay model where model parameter is a string,
    # which matches an XML file for EvtGen
    dl = p._parsed_decays[4].children[1]  # 'MyD0' Tree
    assert get_model_name(dl) == "LbAmpGen"
    assert get_model_parameters(dl) == ["DtoKpipipi_v1"]


def test_decay_model_parsing_with_model_name_substring() -> None:
    """
    This module tests if a model name can be a substring of another
    model name (without respecting the order in the Lark grammar).
    """
    p = DecFileParser(DIR / "../data/test_Upsilon2S2UpsilonPiPi.dec")
    p.parse()

    dl = p._parsed_decays[0].children[1]  # First decay mode
    assert get_model_name(dl) == "YMSTOYNSPIPICLEOBOOST"
    assert get_model_parameters(dl) == [-0.753, 0.0]

    dl = p._parsed_decays[0].children[2]  # First decay mode
    assert get_model_name(dl) == "YMSTOYNSPIPICLEO"
    assert get_model_parameters(dl) == [-0.753, 0.0]


def test_decay_model_parsing_with_variable_defs() -> None:
    """
    In this example the decay model details are "VSS_BMIX dm",
    where dm stands for a variable name whose value is defined via the statement
    'Define dm 0.507e12'. The parser should recognise this and return
    [0.507e12] rather than ['dm'] as model parameters.
    """
    p = DecFileParser(DIR / "../data/test_Upsilon4S2B0B0bar.dec")
    p.parse()

    assert p.dict_definitions() == {"dm": 507000000000.0}

    dl = p._parsed_decays[0].children[1]
    assert get_model_name(dl) == "VSS_BMIX"
    assert get_model_parameters(dl) == [0.507e12]


def test_decay_model_parsing_with_model_alias() -> None:
    """
    In this example the decay model details are "SLBKPOLE_DtoKlnu",
    where SLBKPOLE_DtoKlnu stands for an alias whose value is defined via the statement
    "ModelAlias SLBKPOLE_DtoKlnu SLBKPOLE 1.0 param1;" (semicolon matters here).
    "param1" is here defined via the statement "Define param1 -0.303".
    The parser should recognise this and return SLBKPOLE as the model name and [1.0, -0.303] as the model parameters.
    """
    p = DecFileParser(DIR / "../data/test_DtoKlnu.dec")
    p.parse()
    assert p._dict_raw_model_aliases() == {
        "SLBKPOLE_DtoKlnu": [
            Token("MODEL_NAME", "SLBKPOLE"),
            Tree(
                "model_options",
                [
                    Tree("value", [Token("SIGNED_NUMBER", "1.0")]),
                    Token("LABEL", "param1"),
                ],
            ),
        ]
    }

    assert p.dict_model_aliases() == {"SLBKPOLE_DtoKlnu": ["SLBKPOLE", "1.0", "param1"]}

    dl = p._parsed_decays[0].children[1]
    assert get_model_name(dl) == "SLBKPOLE"
    assert get_model_parameters(dl) == [1.0, -0.303]


def test_multiline_model() -> None:
    p = DecFileParser(DIR / "../data/test_multiline_model.dec")
    p.parse()

    dl = p._parsed_decays[0].children[1]
    assert get_model_name(dl) == "PTO3P"
    assert len(get_model_parameters(dl)) == 96


def test_custom_model_name() -> None:
    p = DecFileParser(DIR / "../data/test_custom_decay_model.dec")
    p.load_additional_decay_models("CUSTOM_MODEL1", "CUSTOM_MODEL2")

    assert p.grammar() is not None
    assert p.grammar_loaded

    p.parse()

    # Simple decay model without model parameters
    dl = p._parsed_decays[0].children[1]  # 'D*+' Tree
    assert get_model_name(dl) == "CUSTOM_MODEL1"
    assert get_model_parameters(dl) == ""

    # Simple decay model with model parameters
    dl = p._parsed_decays[0].children[2]  # 'D*+' Tree
    assert get_model_name(dl) == "CUSTOM_MODEL2"
    assert get_model_parameters(dl) == [1.0, 2.0, 3.0, 4.0]


@pytest.mark.parametrize("model_name", ["UNKNOWN_MODEL", "UndefinedAlias"])
def test_unknown_model_error(model_name: str) -> None:
    p = DecFileParser.from_string(
        f"Decay pi0\n1.0 gamma gamma {model_name};\nEnddecay\nEnd\n"
    )

    with pytest.raises(UnknownDecayModelError) as caught:
        p.parse()

    error = caught.value
    assert isinstance(error, ValueError)
    assert error.model_name == model_name
    assert (error.line, error.column) == (2, 17)
    message = str(error)
    assert f"Unknown decay model or undefined ModelAlias '{model_name}'" in message
    assert f"load_additional_decay_models('{model_name}')" in message
    assert f"--additional-decay-model={model_name}" in message
    assert "known_decay_models" in message
    assert (
        "https://github.com/scikit-hep/decaylanguage/blob/main/src/decaylanguage/dec/enums.py"
        in message
    )


def test_unrelated_transformer_error_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_replacement(_self: DecayModelAliasReplacement, _token: Token) -> Token:
        raise RuntimeError("unexpected transformer failure")

    monkeypatch.setattr(DecayModelAliasReplacement, "_replacement", fail_replacement)
    p = DecFileParser.from_string(
        "ModelAlias MyModel PHSP;\nDecay pi0\n1.0 gamma gamma MyModel;\nEnddecay\nEnd\n"
    )

    with pytest.raises(VisitError) as caught:
        p.parse()

    assert isinstance(caught.value.orig_exc, RuntimeError)
    assert str(caught.value.orig_exc) == "unexpected transformer failure"


@pytest.mark.parametrize("parameters", ["1 2", "0.746 1.046", "-1 2", "OPTION"])
def test_unknown_model_with_parameters_is_ambiguous(parameters: str) -> None:
    parser = DecFileParser.from_string(
        f"Decay pi0\n1.0 gamma gamma XYZ {parameters};\nEnddecay\n"
    )
    with pytest.raises(AmbiguousDecayModelError) as caught:
        parser.parse()
    assert caught.value.model_name is None
    assert (caught.value.line, caught.value.column) == (2, 17)
    assert "--additional-decay-model=NAME" in str(caught.value)

    parser = DecFileParser.from_string(
        f"Decay pi0\n1.0 gamma gamma XYZ {parameters};\nEnddecay\n"
    )
    parser.load_additional_decay_models("XYZ")
    parser.parse()
    mode = parser._find_decay_modes("pi0")[0]
    assert get_model_name(mode) == "XYZ"
    assert get_final_state_particle_names(mode) == ["gamma", "gamma"]


def test_missing_model_is_not_reported_as_unknown_particle_model() -> None:
    parser = DecFileParser.from_string("Decay pi0\n1.0 gamma gamma;\nEnddecay\n")
    with pytest.raises(AmbiguousDecayModelError, match="model may be missing"):
        parser.parse()


@pytest.mark.parametrize(
    "definition",
    ["Alias CustomParticle gamma\n", "Particle CustomParticle 1.0 0.0\n"],
)
def test_declared_particle_names_do_not_make_model_ambiguous(definition: str) -> None:
    parser = DecFileParser.from_string(
        definition + "Decay pi0\n1.0 CustomParticle gamma XYZ;\nEnddecay\n"
    )
    with pytest.raises(UnknownDecayModelError) as caught:
        parser.parse()
    assert caught.value.model_name == "XYZ"


def test_registered_model_preserves_experiment_specific_daughters() -> None:
    parser = DecFileParser.from_string(
        "Decay pi0\n1.0 CustomParticle gamma PHSP;\nEnddecay\n"
    )
    parser.parse()
    mode = parser._find_decay_modes("pi0")[0]
    assert get_final_state_particle_names(mode) == ["CustomParticle", "gamma"]


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("parameters", ["", " 1 2", " OPTION"])
def test_unknown_model_in_alias_definition(used: bool, parameters: str) -> None:
    content = f"ModelAlias A XYZ{parameters};\n"
    if used:
        content += "Decay pi0\n1.0 gamma gamma A;\nEnddecay\n"
    parser = DecFileParser.from_string(content)
    with pytest.raises(UnknownDecayModelError) as caught:
        parser.parse()
    assert caught.value.model_name == "XYZ"
    assert (caught.value.line, caught.value.column) == (1, 14)


@pytest.mark.parametrize(
    ("rule", "replacement", "extra_rule"),
    [
        ("?line :", "line :", ""),
        ("decayline*", "mode_wrapper*", "mode_wrapper: decayline\n"),
        (
            "photos? model _NEWLINE+",
            "photos? model_wrapper _NEWLINE+",
            "model_wrapper: model\n",
        ),
    ],
    ids=["statement-wrapper", "decay-line-wrapper", "model-wrapper"],
)
def test_custom_grammar_wrappers(rule: str, replacement: str, extra_rule: str) -> None:
    parser = DecFileParser.from_string(
        "Define dm 0.5\nModelAlias A VSS_BMIX dm;\nDecay B0\n1.0 pi+ pi- A;\nEnddecay\n"
    )
    parser._grammar = parser.grammar().replace(rule, replacement) + extra_rule
    parser.parse()

    assert parser.list_decay_mother_names() == ["B0"]
    assert parser.dict_definitions() == {"dm": 0.5}
    assert parser.list_decay_modes("B0") == [["pi+", "pi-"]]
    (mode,) = parser._find_decay_modes("B0")
    assert get_model_name(mode) == "VSS_BMIX"
    assert get_model_parameters(mode) == [0.5]


def test_model_alias_chain_resolves_parameters_independently() -> None:
    parser = DecFileParser.from_string(
        "Define dm 0.507e12\nModelAlias A B;\nModelAlias B VSS_BMIX dm;\n"
        "Decay B0\n1.0 pi+ pi- A;\nEnddecay\n"
        "Decay anti-B0\n1.0 pi+ pi- B;\nEnddecay\n"
    )
    parser.parse()
    for mother in ("B0", "anti-B0"):
        mode = parser._find_decay_modes(mother)[0]
        assert get_model_name(mode) == "VSS_BMIX"
        assert get_model_parameters(mode) == [0.507e12]


@pytest.mark.parametrize(
    "content", ["ModelAlias A A;\n", "ModelAlias A B;\nModelAlias B A;\n"]
)
def test_model_alias_cycles(content: str) -> None:
    parser = DecFileParser.from_string(content)
    with pytest.raises(InvalidModelAliasError, match="Cyclic ModelAlias"):
        parser.parse()


def test_alias_cannot_add_parameters_to_another_alias() -> None:
    parser = DecFileParser.from_string("ModelAlias A B 1;\nModelAlias B PHSP;\n")
    with pytest.raises(InvalidModelAliasError, match="adds parameters"):
        parser.parse()


@pytest.mark.parametrize(
    "content",
    [
        "Decay pi0\n1.0 gamma gamma XYZ;\nEnddecay\n",
        "Decay pi0\n1.0 gamma gamma XYZ 1 2;\nEnddecay\n",
        "ModelAlias A A;\n",
    ],
)
def test_model_errors_can_be_pickled(content: str) -> None:
    parser = DecFileParser.from_string(content)
    with pytest.raises(DecayModelError) as caught:
        parser.parse()
    original = caught.value
    restored = pickle.loads(pickle.dumps(original))
    assert type(restored) is type(original)
    assert str(restored) == str(original)
    assert restored.__dict__ == original.__dict__


@pytest.mark.parametrize("trailing_newline", ["", "\n"])
def test_model_error_location_in_multiple_files(
    tmp_path: Path, trailing_newline: str
) -> None:
    first = tmp_path / "first.dec"
    second = tmp_path / "second.dec"
    first.write_text("Decay D0\n1.0 K- pi+ PHSP;\nEnddecay\nEnd" + trailing_newline)
    second.write_text("End\nDecay pi0\n1.0 gamma gamma XYZ;\nEnddecay\nEnd\n")
    parser = DecFileParser(first, second)
    with pytest.raises(UnknownDecayModelError) as caught:
        parser.parse()
    assert caught.value.path == str(second)
    assert (caught.value.line, caught.value.column) == (3, 17)
    restored = pickle.loads(pickle.dumps(caught.value))
    assert restored.path == str(second)
    assert restored.line == 3


def test_syntax_error_location_in_multiple_files(tmp_path: Path) -> None:
    first = tmp_path / "first.dec"
    second = tmp_path / "second.dec"
    first.write_text("End\n", encoding="utf_8")
    second.write_text(
        "End\nDecay pi0\n1.0 gamma gamma PHSP;2\nEnddecay\n", encoding="utf_8"
    )
    with pytest.raises(UnexpectedToken) as caught:
        DecFileParser(first, second).parse()
    assert caught.value.path == str(second)
    assert caught.value.line == 3


def test_duplicate_decay_definitions() -> None:
    p = DecFileParser(DIR / "../data/duplicate-decays.dec")

    with (
        pytest.warns(DuplicateDecayWarning, match="(1775)"),
        pytest.warns(DecayAndCDecayWarning) as w,
    ):
        p.parse()

    assert len(w) == 2

    assert p.number_of_decays == 2

    assert p.list_decay_mother_names() == ["Sigma(1775)0", "anti-Sigma(1775)0"]


def test_duplicate_decay_definitions_first_is_conjugated_and_copied(
    tmp_path: Path,
) -> None:
    """A user file can redefine a decay of the main file, which is parsed after it."""
    user = tmp_path / "user.dec"
    main = tmp_path / "main.dec"
    user.write_text(
        "Decay tau-\n1.0 pi- nu_tau PHSP;\nEnddecay\nEnd\n", encoding="utf_8"
    )
    main.write_text(
        """Alias Mytau- tau-
Decay tau-
1.0 e- anti-nu_e nu_tau PHSP;
Enddecay
CDecay tau+
CopyDecay Mytau- tau-
End
""",
        encoding="utf_8",
    )

    p = DecFileParser(user, main)
    with pytest.warns(DuplicateDecayWarning, match="tau-"):
        p.parse()

    assert p.list_decay_modes("tau-") == [["pi-", "nu_tau"]]
    assert p.list_decay_modes("tau+") == [["pi+", "anti-nu_tau"]]
    assert p.list_decay_modes("Mytau-") == [["pi-", "nu_tau"]]


def test_CDecay_minimalistic_and_incomplete() -> None:
    s = """CDecay   D-
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(
        MissingCDecaySourceWarning,
        match="Corresponding 'Decay' statement for 'CDecay' statement",
    ):
        p.parse()


def test_CDecay_minimalistic() -> None:
    s = """Alias        MyD_s*+        D_s*+
Alias        MyD_s*-        D_s*-
ChargeConj   MyD_s*-        MyD_s*+


Decay MyD_s*+
  1.0   D_s+   pi0   VSS;
Enddecay

CDecay MyD_s*-

End
"""
    p = DecFileParser.from_string(s)
    p.parse()


def test_CDecay_minimalistic_wrong_conjugate() -> None:
    s = """Alias        MyD_s*+        D_s*+
Alias        MyD_s*-        D_s*-
ChargeConj   MyD_s*-        MyD_s*+


Decay MyD_s*+
  1.0   D_s+   pi0   VSS;
Enddecay

CDecay MyD_s*+

End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(
        DecayAndCDecayWarning,
        match="The following particles are defined in the input .dec file with both 'Decay' and 'CDecay'",
    ):
        p.parse()

    assert p.number_of_decays == 1


def test_CDecay_self_conjugate() -> None:
    """
    The issue that the phi is in fact self-conjugate is not even checked
    because the 'CDecay' definition is ignored given the 'Decay' statement for the same particle.
    """
    s = """
Decay phi
 1.0   K+   K-   VSS;
Enddecay

CDecay phi
End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(
        DecayAndCDecayWarning,
        match="The following particles are defined in the input .dec file with both 'Decay' and 'CDecay'",
    ):
        p.parse()

    assert p.number_of_decays == 1


def test_CDecay_self_conjugate_with_Alias() -> None:
    s = """Alias My_phi phi
ChargeConj My_phi My_phi

Decay My_phi
 1.0   K+   K-   VSS;
Enddecay

CDecay My_phi

End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(
        DecayAndCDecayWarning,
        match="The following particles are defined in the input .dec file with both 'Decay' and 'CDecay'",
    ):
        p.parse()

    assert p.list_charge_conjugate_decays() == ["My_phi"]


def test_CDecay_self_conjugate_with_Aliases() -> None:
    """
    Similar to the test above but this decay file does not make sense overall,
    especially that 2 aliases are created to the same self-conjugate particle,
    hence it is not immediately obvious that 'Decay' and 'CDecay' in the end
    refer to the same self-conjugate particle.
    """
    s = """
Alias MyPi0 pi0
Alias Myanti-pi0 pi0

ChargeConj Myanti-pi0 MyPi0

Decay MyPi0
1.0   gamma   gamma   PHSP;
Enddecay

CDecay Myanti-pi0

End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(
        SelfConjugateCDecayWarning,
        match="Found 'CDecay' statement for self-conjugate particle",
    ):
        p.parse()

    assert p.number_of_decays == 1

    assert p.list_decay_mother_names() == ["MyPi0"]
    assert p.list_charge_conjugate_decays() == ["Myanti-pi0"]


def test_several_CDecay_self_conjugate_with_Aliases() -> None:
    """
    Test similar to the one above, but with several CDecay statements.
    """
    s = """
Alias MyK_S0 K_S0
Alias Myanti-K_S0 K_S0
ChargeConj MyK_S0 Myanti-K_S0

Alias MyPi0 pi0
Alias Myanti-pi0 pi0
ChargeConj MyPi0 Myanti-pi0

Alias MyD+ D+
Alias MyD- D-
ChargeConj MyD+ MyD-

Decay MyK_S0
1.0   pi+   pi-   PHSP;
Enddecay

Decay MyPi0
1.0   gamma   gamma   PHSP;
Enddecay

Decay MyD+
1.0   K-   pi+   pi+   PHSP;
Enddecay

CDecay Myanti-K_S0
CDecay Myanti-pi0
CDecay MyD-

End
"""
    p = DecFileParser.from_string(s)
    with pytest.warns(SelfConjugateCDecayWarning) as record:
        p.parse()

    assert len([w for w in record if w.category is SelfConjugateCDecayWarning]) == 2
    assert sorted(p.list_decay_mother_names()) == ["MyD+", "MyD-", "MyK_S0", "MyPi0"]
    assert p.list_charge_conjugate_decays() == ["MyD-", "Myanti-K_S0", "Myanti-pi0"]


def test_duplicate_CDecay_definitions_are_only_applied_once() -> None:
    p = DecFileParser.from_string(
        """Decay D0
1.0 K- pi+ PHSP;
Enddecay
CDecay anti-D0
CDecay anti-D0
End
"""
    )

    with pytest.warns(DuplicateCDecayWarning, match="CDecay") as caught:
        p.parse()

    assert len(caught) == 1
    assert p.list_decay_mother_names() == ["D0", "anti-D0"]


def test_list_decay_modes() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.list_decay_modes("D*-") == [
        ["anti-D0", "pi-"],
        ["D-", "pi0"],
        ["D-", "gamma"],
    ]
    assert p.list_decay_modes("D*(2010)-", is_pdg_name=True) == [
        ["anti-D0", "pi-"],
        ["D-", "pi0"],
        ["D-", "gamma"],
    ]


def test_list_decay_modes_on_the_fly() -> None:
    """
    Unlike in the example above the charge conjugate decay modes are created
    on the fly from the non-CC. decay.
    """
    p = DecFileParser(DIR / "../data/test_Xicc2XicPiPi.dec")
    with pytest.warns(MissingCDecaySourceWarning, match="anti-Xi_cc-sig") as record:
        p.parse()
    assert len(record) == 1

    # Parsed directly from the dec file
    assert p.list_decay_modes("MyXic+") == [["p+", "K-", "pi+"]]

    # Decay mode created on-the-fly from the above
    assert p.list_decay_modes("MyantiXic-") == [["anti-p-", "K+", "pi-"]]


def test_print_decay_modes_basics() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    with pytest.raises(DecayNotFound):
        p.print_decay_modes("D*(2010)-")

    p.print_decay_modes("D*(2010)-", is_pdg_name=True)


def list_complement(l_m: list[str], l_s: list[str]) -> list[str]:
    return [i for i in l_m if i not in l_s]


def test_print_decay_modes_full() -> None:
    p = DecFileParser(DIR / "../data/test_Bd2Dst0X_D02KPi.dec")
    p.parse()

    decays = list_complement(
        p.list_decay_mother_names(), p.list_charge_conjugate_decays()
    )

    for d in decays:
        print(f"Decay {d}")
        p.print_decay_modes(d, normalize=True)


def test_print_decay_modes_options() -> None:
    p1 = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p1.parse()

    p2 = DecFileParser(DIR / "../data/test_Bc2BsPi_Bs2KK.dec")
    p2.parse()

    # Temporarily direct prints of several calls below to a string
    old_stdout = sys.stdout
    tmp_stdout = io.StringIO()
    sys.stdout = tmp_stdout

    p1.print_decay_modes("D*+")
    out_default = tmp_stdout.getvalue()

    tmp_stdout = io.StringIO()
    sys.stdout = tmp_stdout
    p1.print_decay_modes("D*+", normalize=True)
    out_normalized = tmp_stdout.getvalue()

    with pytest.raises(RuntimeError):
        p1.print_decay_modes("D*+", normalize=True, scale=1)

    tmp_stdout = io.StringIO()
    sys.stdout = tmp_stdout
    p2.print_decay_modes("B_c+sig", display_photos_keyword=False)
    no_photos = tmp_stdout.getvalue()
    tmp_stdout.truncate(0)

    assert "PHOTOS" not in no_photos
    # This specific dec file happens to have been defined normalized
    assert out_default == out_normalized

    tmp_stdout = io.StringIO()
    sys.stdout = tmp_stdout
    p1.print_decay_modes("D*+", print_model=False)
    no_model = tmp_stdout.getvalue()
    s = """  0.677        D0 pi+;
  0.307        D+ pi0;
  0.016        D+ gamma;"""
    assert all(_ in no_model for _ in s.split(";\n"))
    tmp_stdout.truncate(0)

    tmp_stdout = io.StringIO()
    sys.stdout = tmp_stdout
    p2.print_decay_modes("B_c+sig")
    photos_included = tmp_stdout.getvalue()
    assert "PHOTOS " in photos_included
    tmp_stdout.truncate(0)

    # Do not forget to reset sys.stdout and clean up!
    sys.stdout = old_stdout
    del old_stdout, tmp_stdout


def _bf_column(output):
    """Extract the leading branching-fraction column from print_decay_modes output."""
    return [float(line.split()[0]) for line in output.strip().splitlines()]


def test_print_decay_modes_ascending(capsys):
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    p.print_decay_modes("D*+")
    descending = _bf_column(capsys.readouterr().out)

    p.print_decay_modes("D*+", ascending=True)
    ascending = _bf_column(capsys.readouterr().out)

    # Default is descending; ascending=True flips the order
    assert descending == sorted(descending, reverse=True)
    assert ascending == sorted(ascending)
    assert ascending == descending[::-1]


def test_print_decay_modes_scale_uses_largest_bf(capsys):
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    # Regardless of sort order, scaling sets the largest BF to `scale`.
    p.print_decay_modes("D*+", scale=0.5)
    desc = _bf_column(capsys.readouterr().out)

    p.print_decay_modes("D*+", scale=0.5, ascending=True)
    asc = _bf_column(capsys.readouterr().out)

    assert max(desc) == pytest.approx(0.5)
    assert max(asc) == pytest.approx(0.5)


def test_print_decay_modes_forbidden_scale() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    with pytest.raises(RuntimeError):
        p.print_decay_modes("D*+", scale=5.0)


def test_load_additional_decay_models_too_late() -> None:
    p = DecFileParser(DIR / "../data/test_custom_decay_model.dec")
    # Force the grammar to load.
    assert p.grammar() is not None
    assert p.grammar_loaded

    with pytest.warns(DecFileWarning, match="already been loaded"):
        p.load_additional_decay_models("CUSTOM_MODEL1")


def test_load_additional_decay_models_repeated_calls() -> None:
    # Regression test: the second call used to store a one-shot itertools.chain
    # iterator that was exhausted the first time the grammar callback consumed
    # it, so the grammar silently lost the additional models.
    p = DecFileParser(DIR / "../data/test_custom_decay_model.dec")
    p.load_additional_decay_models("CUSTOM_MODEL1")
    p.load_additional_decay_models("CUSTOM_MODEL2")

    assert p.grammar() is not None
    p.parse()

    assert get_model_name(p._parsed_decays[0].children[1]) == "CUSTOM_MODEL1"
    assert get_model_name(p._parsed_decays[0].children[2]) == "CUSTOM_MODEL2"


def test_build_decay_chains() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    output = {
        "D+": [
            {
                "bf": 1.0,
                "fs": ["K-", "pi+", "pi+", "pi0"],
                "model": "PHSP",
                "model_params": "",
            }
        ]
    }
    assert p.build_decay_chains("D+", stable_particles=["pi0"]) == output


def test_build_decay_chains_minimum_effective_bf_zero_is_no_filter() -> None:
    """minimum_effective_bf=0.0 is a no-op, equivalent to not filtering at all."""
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()
    assert p.build_decay_chains(
        "D*+", minimum_effective_bf=0.0
    ) == p.build_decay_chains("D*+")


def test_build_decay_chains_minimum_effective_bf_none_is_no_filter() -> None:
    """minimum_effective_bf=None (the default) applies no filtering at all."""
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains(
        "D*+", minimum_effective_bf=None
    ) == p.build_decay_chains("D*+")


@pytest.mark.parametrize("threshold", [None, 0.0, 0.5])
def test_build_decay_chains_empty_daughter_is_stable(
    threshold: float | None,
) -> None:
    p = DecFileParser.from_string(
        """Decay D+
1.0 K_S0 pi+ PHSP;
Enddecay
Decay K_S0
Enddecay
"""
    )
    p.parse()

    assert p.build_decay_chains("D+", minimum_effective_bf=threshold) == {
        "D+": [{"bf": 1.0, "fs": ["K_S0", "pi+"], "model": "PHSP", "model_params": ""}]
    }


def test_build_decay_chains_minimum_effective_bf_no_output() -> None:
    """Too stringent a threshold - no chain survives."""
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.8) == {"D*+": []}


def test_build_decay_chains_minimum_effective_bf_unit_threshold() -> None:
    """minimum_effective_bf=1.0 filters every mode with BF < 1.0.

    Also tests the boundary condition: a mode with BF exactly 1.0 must survive
    (1.0 is not strictly less than 1.0).
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    # All D*+ modes have BF < 1.0, so nothing survives.
    assert p.build_decay_chains("D*+", minimum_effective_bf=1.0) == {"D*+": []}

    # D0 has a single mode with BF = 1.0 exactly — boundary passes.
    assert p.build_decay_chains("D0", minimum_effective_bf=1.0) == {
        "D0": [{"bf": 1, "fs": ["K-", "pi+"], "model": "PHSP", "model_params": ""}]
    }


def test_build_decay_chains_minimum_effective_bf_cache_cleared_between_calls() -> None:
    """Results are independent across successive calls with different thresholds.

    The internal LRU cache is cleared at the start of each build_decay_chains call.
    Without that clearing, a strict first call would poison the cache and cause a
    subsequent looser call to return an erroneously empty result.
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.8) == {"D*+": []}

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.6) == {
        "D*+": [
            {
                "bf": 0.677,
                "fs": [
                    {
                        "D0": [
                            {
                                "bf": 1,
                                "fs": ["K-", "pi+"],
                                "model": "PHSP",
                                "model_params": "",
                            }
                        ]
                    },
                    "pi+",
                ],
                "model": "VSS",
                "model_params": "",
            },
        ]
    }


def test_build_decay_chains_minimum_effective_bf_single_chain() -> None:
    """At min_bf=0.6, only the D0 pi+ chain (BF 0.677) passes; D+ pi0 (0.307) is filtered.
    Setting D0 as stable just simplifies to a leaf"""
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.6) == {
        "D*+": [
            {
                "bf": 0.677,
                "fs": [
                    {
                        "D0": [
                            {
                                "bf": 1,
                                "fs": ["K-", "pi+"],
                                "model": "PHSP",
                                "model_params": "",
                            }
                        ]
                    },
                    "pi+",
                ],
                "model": "VSS",
                "model_params": "",
            },
        ]
    }
    assert p.build_decay_chains(
        "D*+", minimum_effective_bf=0.6, stable_particles=["D0"]
    ) == {
        "D*+": [
            {
                "bf": 0.677,
                "fs": [
                    "D0",
                    "pi+",
                ],
                "model": "VSS",
                "model_params": "",
            },
        ]
    }


def test_build_decay_chains_minimum_effective_bf_exact_boundary() -> None:
    """BF product exactly equal to minimum_effective_bf (not strictly less) should pass.

    The filter condition is ``effective_bf < minimum_effective_bf``, so equality must pass.
    At min_bf = 0.677 the D*+ → D0 pi+ mode (BF = 0.677) sits exactly on the boundary
    and should survive; all other modes (BF < 0.677) are filtered.
    A threshold of 0.678 — just above — must filter the D0 chain too.
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.677) == {
        "D*+": [
            {
                "bf": 0.677,
                "fs": [
                    {
                        "D0": [
                            {
                                "bf": 1,
                                "fs": ["K-", "pi+"],
                                "model": "PHSP",
                                "model_params": "",
                            }
                        ]
                    },
                    "pi+",
                ],
                "model": "VSS",
                "model_params": "",
            }
        ]
    }

    assert p.build_decay_chains("D*+", minimum_effective_bf=0.678) == {"D*+": []}


def test_build_decay_chains_minimum_effective_bf_partial_pi0_and_stable_comparison() -> (
    None
):
    """Partial filtering of pi0 modes and effect of treating pi0 as stable.

    At min_bf=0.3 with D0 and D+ stable:
    - pi0 gamma-gamma passes   (effective BF 0.307 * 0.988... = 0.303 >= 0.3)
    - pi0 e+e-gamma is filtered (effective BF 0.307 * 0.01174... = 0.00360 < 0.3)
    With pi0 also stable the chain structure simplifies to a leaf.
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains(
        "D*+", stable_particles=["D0", "D+"], minimum_effective_bf=0.3
    ) == {
        "D*+": [
            {"bf": 0.677, "fs": ["D0", "pi+"], "model": "VSS", "model_params": ""},
            {
                "bf": 0.307,
                "fs": [
                    "D+",
                    {
                        "pi0": [
                            {
                                "bf": 0.988228297,
                                "fs": ["gamma", "gamma"],
                                "model": "PHSP",
                                "model_params": "",
                            }
                        ]
                    },
                ],
                "model": "VSS",
                "model_params": "",
            },
        ]
    }
    assert p.build_decay_chains(
        "D*+", stable_particles=["D0", "D+", "pi0"], minimum_effective_bf=0.3
    ) == {
        "D*+": [
            {"bf": 0.677, "fs": ["D0", "pi+"], "model": "VSS", "model_params": ""},
            {"bf": 0.307, "fs": ["D+", "pi0"], "model": "VSS", "model_params": ""},
        ]
    }


def test_build_decay_chains_minimum_effective_bf_stable_pi0_rescues_chain() -> None:
    """Treating pi0 as stable rescues the D+ pi0 chain that would otherwise be cut.

    At min_bf=0.304 the pi0 gamma-gamma effective BF (0.307 * 0.988... = 0.303) falls just
    below the threshold, so all pi0 modes are filtered and the chain is skipped entirely.
    With pi0 stable its effective BF is 0.307 * 1.0 = 0.307 >= 0.304, so the chain is kept.
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.build_decay_chains(
        "D*+", stable_particles=["D0", "D+"], minimum_effective_bf=0.306
    ) == {
        "D*+": [{"bf": 0.677, "fs": ["D0", "pi+"], "model": "VSS", "model_params": ""}]
    }
    assert p.build_decay_chains(
        "D*+", stable_particles=["D0", "D+", "pi0"], minimum_effective_bf=0.306
    ) == {
        "D*+": [
            {"bf": 0.677, "fs": ["D0", "pi+"], "model": "VSS", "model_params": ""},
            {"bf": 0.307, "fs": ["D+", "pi0"], "model": "VSS", "model_params": ""},
        ]
    }


def test_build_decay_chains_minimum_effective_bf_first_daughter_filtered() -> None:
    """Chain is skipped when the first daughter's sub-decays are all filtered.

    In D*+ → D+ Mypi0, D+ is the first daughter (index 0).

    With stable=["Mypi0"] at min_bf=0.304: D+ is expanded and finds pi0 inside its own
    decay filtered (effective ≈ 0.303 < 0.304), so D+ returns {} and the break fires
    at i=0 in the D*+ loop.

    With stable=[D+"] at the same threshold: D+ is a stable leaf (skipped via
    ``continue``), and Mypi0 — the second daughter (i=1) — has all its modes filtered,
    so the break fires at i=1 instead.

    Both paths skip the D*+ → D+ pi0 chain, leaving only the D0 chain.
    """
    input_s = """
    Decay D*+
    0.677             D0 pi+       VSS;
    0.307             D+ Mypi0       VSS;
    Enddecay

    Decay D+
    1.0   K-   pi+   pi+   pi0    PHSP;
    Enddecay

    Decay pi0
    0.988228297   gamma   gamma                   PHSP;
    Enddecay

    Decay Mypi0
    0.988228297   gamma   gamma                   PHSP;
    Enddecay
    """
    p = DecFileParser.from_string(input_s)
    p.parse()

    expected = {
        "D*+": [{"bf": 0.677, "fs": ["D0", "pi+"], "model": "VSS", "model_params": ""}]
    }

    # break at i=0: D+ (first daughter) recurses and returns {}
    assert (
        p.build_decay_chains(
            "D*+", stable_particles=["Mypi0"], minimum_effective_bf=0.304
        )
        == expected
    )

    # break at i=1: Mypi0 (second daughter, after the stable D+) returns {}
    assert (
        p.build_decay_chains("D*+", stable_particles=["D+"], minimum_effective_bf=0.304)
        == expected
    )


def test_expand_decay_modes() -> None:
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    output = {
        "D*+": [
            "D*+ -> (D0 -> K- pi+) pi+",
            "D*+ -> (D+ -> (pi0 -> gamma gamma) K- pi+ pi+) (pi0 -> gamma gamma)",
            "D*+ -> (D+ -> (pi0 -> gamma gamma) K- pi+ pi+) (pi0 -> e+ e- gamma)",
            "D*+ -> (D+ -> (pi0 -> gamma gamma) K- pi+ pi+) (pi0 -> e+ e+ e- e-)",
            "D*+ -> (D+ -> (pi0 -> gamma gamma) K- pi+ pi+) (pi0 -> e+ e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e- gamma) K- pi+ pi+) (pi0 -> gamma gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e- gamma) K- pi+ pi+) (pi0 -> e+ e- gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e- gamma) K- pi+ pi+) (pi0 -> e+ e+ e- e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e- gamma) K- pi+ pi+) (pi0 -> e+ e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e+ e- e-) K- pi+ pi+) (pi0 -> gamma gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e+ e- e-) K- pi+ pi+) (pi0 -> e+ e- gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e+ e- e-) K- pi+ pi+) (pi0 -> e+ e+ e- e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e+ e- e-) K- pi+ pi+) (pi0 -> e+ e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e-) K- pi+ pi+) (pi0 -> gamma gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e-) K- pi+ pi+) (pi0 -> e+ e- gamma)",
            "D*+ -> (D+ -> (pi0 -> e+ e-) K- pi+ pi+) (pi0 -> e+ e+ e- e-)",
            "D*+ -> (D+ -> (pi0 -> e+ e-) K- pi+ pi+) (pi0 -> e+ e-)",
            "D*+ -> (D+ -> (pi0 -> gamma gamma) K- pi+ pi+) gamma",
            "D*+ -> (D+ -> (pi0 -> e+ e- gamma) K- pi+ pi+) gamma",
            "D*+ -> (D+ -> (pi0 -> e+ e+ e- e-) K- pi+ pi+) gamma",
            "D*+ -> (D+ -> (pi0 -> e+ e-) K- pi+ pi+) gamma",
        ],
        "D*-": [  # NB: decays of anti-D0 and D- are not defined in this DecFile
            "D*- -> anti-D0 pi-",
            "D*- -> (pi0 -> gamma gamma) D-",
            "D*- -> (pi0 -> e+ e- gamma) D-",
            "D*- -> (pi0 -> e+ e+ e- e-) D-",
            "D*- -> (pi0 -> e+ e-) D-",
            "D*- -> D- gamma",
        ],
    }
    for particle, descriptors in output.items():
        all_decays = p.expand_decay_modes(particle)
        assert set(all_decays) == set(descriptors)


def test_expand_decay_modes_sym() -> None:
    s = """
ChargeConj X+ X-
Decay B0
0.5   X0   Y0   PHSP;
0.5   X+   X-  PHSP;
Enddecay

Decay X0
0.3 pi+   pi-   PHSP;
0.2 pi0   pi0   PHSP;
0.3 K+    K-    PHSP;
0.2 phi   phi   PHSP;
Enddecay

Decay Y0
1.0   C   D   PHSP;
Enddecay

Decay X+
1.0   pi+   pi0   PHSP;
Enddecay
CDecay X-

Decay pi0
0.5   gamma   gamma   PHSP;
0.5   e+      e-      PHSP;
Enddecay
"""

    dfp = DecFileParser.from_string(s)
    dfp.parse()

    assert dfp.expand_decay_modes("B0") == [
        "B0 -> (X0 -> pi+ pi-) (Y0 -> C D)",
        "B0 -> (X0 -> (pi0 -> gamma gamma) (pi0 -> gamma gamma)) (Y0 -> C D)",
        "B0 -> (X0 -> (pi0 -> e+ e-) (pi0 -> gamma gamma)) (Y0 -> C D)",
        "B0 -> (X0 -> (pi0 -> e+ e-) (pi0 -> e+ e-)) (Y0 -> C D)",
        "B0 -> (X0 -> K+ K-) (Y0 -> C D)",
        "B0 -> (X0 -> phi phi) (Y0 -> C D)",
        "B0 -> (X+ -> (pi0 -> gamma gamma) pi+) (X- -> (pi0 -> gamma gamma) pi-)",
        # Correct to have these 2 paths that give in the end the same final state.
        # For a symmetric chain such as B0 -> pi0 pi0 there would only be one indistinguishable
        # B0 -> (pi0 -> gamma gamma) (pi0 -> e+ e-).
        # A fully symmetric decay is somewhat different, see the test below,
        # since B0 -> (pi0 -> e+ e-) (pi0 -> gamma gamma) is effectively the same decay mode as
        # B0 -> (pi0 -> gamma gamma) (pi0 -> e+ e-).
        "B0 -> (X+ -> (pi0 -> gamma gamma) pi+) (X- -> (pi0 -> e+ e-) pi-)",
        "B0 -> (X+ -> (pi0 -> e+ e-) pi+) (X- -> (pi0 -> gamma gamma) pi-)",
        "B0 -> (X+ -> (pi0 -> e+ e-) pi+) (X- -> (pi0 -> e+ e-) pi-)",
    ]


def test_expand_decay_modes_fully_sym() -> None:
    s = """
Decay B0
1.0   pi0   pi0   PHSP;
Enddecay

Decay pi0
0.988228297   gamma   gamma                   PHSP;
0.011738247   e+      e-      gamma           PI0_DALITZ;
0.000033392   e+      e+      e-      e-      PHSP;
0.000000065   e+      e-                      PHSP;
Enddecay
"""

    dfp = DecFileParser.from_string(s)
    dfp.parse()

    assert dfp.expand_decay_modes("B0") == [
        "B0 -> (pi0 -> gamma gamma) (pi0 -> gamma gamma)",
        "B0 -> (pi0 -> e+ e- gamma) (pi0 -> gamma gamma)",
        "B0 -> (pi0 -> e+ e+ e- e-) (pi0 -> gamma gamma)",
        "B0 -> (pi0 -> e+ e-) (pi0 -> gamma gamma)",
        "B0 -> (pi0 -> e+ e- gamma) (pi0 -> e+ e- gamma)",
        "B0 -> (pi0 -> e+ e+ e- e-) (pi0 -> e+ e- gamma)",
        "B0 -> (pi0 -> e+ e- gamma) (pi0 -> e+ e-)",
        "B0 -> (pi0 -> e+ e+ e- e-) (pi0 -> e+ e+ e- e-)",
        "B0 -> (pi0 -> e+ e+ e- e-) (pi0 -> e+ e-)",
        "B0 -> (pi0 -> e+ e-) (pi0 -> e+ e-)",
    ]


def test_Lark_DecayModelAliasReplacement_Transformer() -> None:
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "D+")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.000")]),
                    Tree("particle", [Token("LABEL", "anti-K0")]),
                    Tree("particle", [Token("LABEL", "e+")]),
                    Tree("particle", [Token("LABEL", "nu_e")]),
                    Tree(
                        "model",
                        [Tree("model_label", [Token("LABEL", "SLBKPOLE_DtoKlnu")])],
                    ),
                ],
            ),
        ],
    )
    dict_model_aliases = {
        "SLBKPOLE_DtoKlnu": [
            Token("MODEL_NAME", "SLBKPOLE"),
            Tree(
                "model_options",
                [
                    Tree("value", [Token("SIGNED_NUMBER", "1.0")]),
                    Tree("value", [Token("SIGNED_NUMBER", "0.303")]),
                    Tree("value", [Token("SIGNED_NUMBER", "1.0")]),
                    Tree("value", [Token("SIGNED_NUMBER", "2.112")]),
                ],
            ),
        ]
    }

    unaliased_tree = DecayModelAliasReplacement(
        model_alias_defs=dict_model_aliases
    ).transform(t)

    tree_decayline = next(iter(unaliased_tree.find_data("decayline")))
    assert get_model_name(tree_decayline) == "SLBKPOLE"
    assert get_model_parameters(tree_decayline) == ["1.0", "0.303", "1.0", "2.112"]


def test_Lark_DecayModelParamValueReplacement_Visitor_no_params() -> None:
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "D0")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.0")]),
                    Tree("particle", [Token("LABEL", "K-")]),
                    Tree("particle", [Token("LABEL", "pi+")]),
                    Tree("model", [Token("MODEL_NAME", "PHSP")]),
                ],
            ),
        ],
    )

    DecayModelParamValueReplacement().visit(t)

    # The visitor should do nothing in this case
    tree_decayline = next(iter(t.find_data("decayline")))
    assert get_model_name(tree_decayline) == "PHSP"
    assert get_model_parameters(tree_decayline) == ""


def test_Lark_DecayModelParamValueReplacement_Visitor_single_value() -> None:
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "Upsilon(4S)")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.0")]),
                    Tree("particle", [Token("LABEL", "B0")]),
                    Tree("particle", [Token("LABEL", "anti-B0")]),
                    Tree(
                        "model",
                        [
                            Token("MODEL_NAME", "VSS_BMIX"),
                            Tree("model_options", [Token("LABEL", "dm")]),
                        ],
                    ),
                ],
            ),
        ],
    )

    DecayModelParamValueReplacement().visit(t)

    # Nothing done since model parameter name has no corresponding
    # 'Define' statement from which the actual value can be inferred
    tree_decayline = next(iter(t.find_data("decayline")))
    assert get_model_name(tree_decayline) == "VSS_BMIX"
    assert get_model_parameters(tree_decayline) == ["dm"]

    dict_define_defs = {"dm": 0.507e12}

    DecayModelParamValueReplacement(define_defs=dict_define_defs).visit(t)

    # The model parameter 'dm' should now be replaced by its value
    assert get_model_name(tree_decayline) == "VSS_BMIX"
    assert get_model_parameters(tree_decayline) == [507000000000.0]


def test_Lark_DecayModelParamValueReplacement_Visitor_list() -> None:
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "B0sig")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.000")]),
                    Tree("particle", [Token("LABEL", "MyFirstD*-")]),
                    Tree("particle", [Token("LABEL", "MySecondD*+")]),
                    Tree(
                        "model",
                        [
                            Token("MODEL_NAME", "SVV_HELAMP"),
                            Tree(
                                "model_options",
                                [
                                    Tree("value", [Token("SIGNED_NUMBER", "0.0")]),
                                    Tree("value", [Token("SIGNED_NUMBER", "0.0")]),
                                    Tree("value", [Token("SIGNED_NUMBER", "0.0")]),
                                    Tree("value", [Token("SIGNED_NUMBER", "0.0")]),
                                    Tree("value", [Token("SIGNED_NUMBER", "1.0")]),
                                    Tree("value", [Token("SIGNED_NUMBER", "0.0")]),
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )

    DecayModelParamValueReplacement().visit(t)

    # The visitor should do nothing in this case
    tree_decayline = next(iter(t.find_data("decayline")))
    assert get_model_name(tree_decayline) == "SVV_HELAMP"
    assert get_model_parameters(tree_decayline) == [0.0, 0.0, 0.0, 0.0, 1.0, 0.0]


def test_Lark_ChargeConjugateReplacement_Visitor() -> None:
    """
    A simple example usage of the ChargeConjugateReplacement implementation
    of a Lark's Visitor, here replacing all particles in a 'decay' Tree
    by their antiparticles.
    """
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "D0")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.0")]),
                    Tree("particle", [Token("LABEL", "K-")]),
                    Tree("particle", [Token("LABEL", "pi+")]),
                    Tree("model", [Token("MODEL_NAME", "PHSP")]),
                ],
            ),
        ],
    )

    ChargeConjugateReplacement().visit(t)

    assert get_decay_mother_name(t) == "anti-D0"
    assert get_final_state_particle_names(t.children[1]) == ["K+", "pi-"]


def test_Lark_ChargeConjugateReplacement_Visitor_with_aliases() -> None:
    """
    Example with a D0 decay specified via an alias (MyD0).
    As such, it is necessary to state what the particle-antiparticle match is,
    which in decay files would mean the following lines:
       Alias       MyD0        D0
       Alias       MyAnti-D0   anti-D0
       ChargeConj  MyD0        MyAnti-D0
    A dictionary of matches should be passed to the Lark Visitor instance.
    """
    t = Tree(
        "decay",
        [
            Tree("particle", [Token("LABEL", "MyD0")]),
            Tree(
                "decayline",
                [
                    Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.0")]),
                    Tree("particle", [Token("LABEL", "K-")]),
                    Tree("particle", [Token("LABEL", "pi+")]),
                    Tree("model", [Token("MODEL_NAME", "PHSP")]),
                ],
            ),
        ],
    )

    dict_ChargeConj_defs = {"MyD0": "MyAnti-D0"}

    ChargeConjugateReplacement(charge_conj_defs=dict_ChargeConj_defs).visit(t)

    assert get_decay_mother_name(t) == "MyAnti-D0"
    assert get_final_state_particle_names(t.children[1]) == ["K+", "pi-"]


def test_creation_charge_conjugate_decays_in_decfile_with_aliases() -> None:
    """
    Decay file contains 5 particle decays defined via a 'Decay' statement
    and the 5 charge-conjugate decays defined via a 'CDecay' statement.
    The decay modes for the latter 5 should be created on the fly,
    hence providing in total 10 sets of particle decays parsed.
    """
    p = DecFileParser(DIR / "../data/test_Bd2DstDst.dec")
    p.parse()

    assert p.number_of_decays == 10


def test_creation_charge_conjugate_decays_in_decfile_without_CDecay_defs() -> None:
    """
    Decay file contains 5 particle decays defined via a 'Decay' statement,
    but no related charge-conjugate (CC) decays defined via a 'CDecay' statement
    since the CC particle decays are also defined via a 'Decay' statement
    for all cases except self-conjugate (mother) particles, obviously ;-).
    This being said, this decay file is in fact incomplete by itself,
    as there are no instructions on how to decay the anti-D0 and the D-!
    In short, there should only be 5 sets of decay modes parsed.
    """
    p = DecFileParser(DIR / "../data/test_example_Dst.dec")
    p.parse()

    assert p.number_of_decays == 5


def test_main_DECAYdotDEC_file() -> None:
    p = DecFileParser(DIR / "../../src/decaylanguage/data/DECAY_LHCB.DEC")
    # This warning is issued because the file contains aliases
    # to heavy particles such as B_c(2S)+ for which no PDG ID is yet available
    # in the Particle package.
    # To be fixed soon ...
    with pytest.warns(MisconfiguredAliasWarning) as _record:
        p.parse()

    assert p.number_of_decays == 512


def test_BELLE2_decfile(belle2_dec_file: DecFileParser) -> None:
    assert belle2_dec_file.number_of_decays == 363


def test_get_decay_mother_name_wrong_Tree() -> None:
    bad = Tree(
        "decayline", [Tree("branching_fraction", [Token("NON_NEGATIVE_NUMBER", "1.0")])]
    )
    with pytest.raises(RuntimeError):
        get_decay_mother_name(bad)


def test_get_branching_fraction_wrong_Tree() -> None:
    bad = Tree("particle", [Token("LABEL", "B0sig")])
    with pytest.raises(RuntimeError):
        get_branching_fraction(bad)


def test_get_final_state_particles_wrong_Treem() -> None:
    bad = Tree("particle", [Token("LABEL", "B0sig")])
    with pytest.raises(RuntimeError):
        get_final_state_particles(bad)


def test_get_final_state_particle_names_wrong_Tree() -> None:
    bad = Tree("particle", [Token("LABEL", "B0sig")])
    with pytest.raises(RuntimeError):
        get_final_state_particle_names(bad)


def test_get_model_name_wrong_Tree() -> None:
    bad = Tree("particle", [Token("LABEL", "B0sig")])
    with pytest.raises(RuntimeError):
        get_model_name(bad)


def test_get_model_parameters_wrong_Tree() -> None:
    bad = Tree("particle", [Token("LABEL", "B0sig")])
    with pytest.raises(RuntimeError):
        get_model_parameters(bad)


def test_align_items_simple() -> None:
    to_align = ["a", "quick", "brown", "fox"]
    aligned = DecFileParser._align_items(to_align)

    assert aligned == ["a    ", "quick", "brown", "fox  "]


def test_align_items_simple_right_align() -> None:
    to_align = ["a", "quick", "brown", "fox"]
    aligned = DecFileParser._align_items(to_align, align_mode="right")

    assert aligned == ["    a", "quick", "brown", "  fox"]


def test_align_items_complex() -> None:
    to_align = [
        ("alpha", "beta", "gamma"),
        ("a", "b", "c"),
        ("01", "02", "03"),
    ]

    aligned = DecFileParser._align_items(to_align)

    assert aligned == ["alpha beta gamma", "a     b    c    ", "01    02   03   "]


def test_align_items_complex_right_align() -> None:
    to_align = [
        ("alpha", "beta", "gamma"),
        ("a", "b", "c"),
        ("01", "02", "03"),
    ]

    aligned = DecFileParser._align_items(to_align, align_mode="right")

    assert aligned == ["alpha beta gamma", "    a    b     c", "   01   02    03"]


def test_align_items_simple_wrong_align_mode() -> None:
    to_align = ["a", "quick", "brown", "fox"]

    with pytest.raises(ValueError, match="Unknown align mode"):
        _ = DecFileParser._align_items(to_align, align_mode="nonexistent")


def test_align_items_complex_wrong_align_mode() -> None:
    to_align = [
        ("alpha", "beta", "gamma"),
        ("a", "b", "c"),
        ("01", "02", "03"),
    ]

    with pytest.raises(ValueError, match="Unknown align mode"):
        _ = DecFileParser._align_items(to_align, align_mode="nonexistent")


def test_model_name_case_insensitive_matches_longest():
    grammar = "start: MODEL_NAME\nMODEL_NAME: /MODEL_NAME_PLACEHOLDER/i\n"
    parser = _build_lark_parser(grammar, "lalr", "auto", ("A", "aA"))
    assert parser.parse("Aa").children == [Token("MODEL_NAME", "Aa")]
