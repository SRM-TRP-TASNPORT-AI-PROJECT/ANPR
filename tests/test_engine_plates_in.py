import pytest

from app.engine.plates_in import format_plate, is_valid_indian_plate, parse_plate


@pytest.mark.parametrize("raw,expected", [
    ("TN09AB1234", "TN09AB1234"),
    ("tn 09 ab 1234", "TN09AB1234"),
    ("TN-09-AB-1234", "TN09AB1234"),
    ("KA01A1234", "KA01A1234"),
    ("DL1CAB1234", "DL1CAB1234"),
    ("MH12DE1433", "MH12DE1433"),
    ("22BH1234AA", "22BH1234AA"),
    ("22BH1234A", "22BH1234A"),
])
def test_valid_plates_pass_through(raw, expected):
    r = parse_plate(raw)
    assert r.valid and r.plate == expected and r.corrections == 0


@pytest.mark.parametrize("raw,expected", [
    ("TN09A81234", "TN09AB1234"),   # 8 in series slot -> B
    ("TN0SAB1234", "TN05AB1234"),   # S in district slot -> 5
    ("TNO9AB1234", "TN09AB1234"),   # O in district slot -> 0
    ("TN09ABI234", "TN09AB1234"),   # I in number slot -> 1
    ("TN09AB123Z", "TN09AB1232"),   # Z in number slot -> 2
    ("MH12D01433", "MH12DO1433"),   # 0 in series slot -> O
    ("T709AB1234", None),           # 7->T gives "TT", not a state code
])
def test_position_aware_correction(raw, expected):
    r = parse_plate(raw)
    if expected is None:
        assert not r.valid
    else:
        assert r.valid and r.plate == expected and r.corrections >= 1


def test_extra_glyphs_are_dropped():
    r = parse_plate("IND TN09AB1234 .")
    assert r.valid and r.plate == "TN09AB1234" and r.dropped == 3


@pytest.mark.parametrize("raw", ["", None, "HELLO", "1234", "ABCDEFGH", "XX99ZZ9999", "TN09AB12"])
def test_garbage_rejected(raw):
    assert not parse_plate(raw).valid


def test_strict_regex_and_format():
    assert is_valid_indian_plate("TN09AB1234") and is_valid_indian_plate("22BH1234AA")
    assert not is_valid_indian_plate("TN09AB123")
    assert format_plate("TN09AB1234") == "TN 09 AB 1234"
    assert format_plate("22BH1234AA") == "22 BH 1234 AA"


def test_repaired_reads_lose_confidence():
    clean, fixed = parse_plate("TN09AB1234"), parse_plate("TN09A81234")
    assert clean.confidence_factor == 1.0 and fixed.confidence_factor < 1.0
