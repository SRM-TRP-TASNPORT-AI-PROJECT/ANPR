from app.plates import is_valid_plate, normalize_plate


def test_normalize_strips_and_uppercases():
    assert normalize_plate(" tn-09 ab 1234 ") == "TN09AB1234"
    assert normalize_plate("") == ""
    assert normalize_plate(None) == ""


def test_valid_indian_style_plates():
    assert is_valid_plate("TN09AB1234")
    assert is_valid_plate("DL01RT5678")
    assert is_valid_plate("MH12DE1432")


def test_rejects_garbage():
    assert not is_valid_plate("")
    assert not is_valid_plate("ABC")  # too short / no digit
    assert not is_valid_plate("123456")  # no letter
    assert not is_valid_plate("TOOLONGPLATE123")  # too long
