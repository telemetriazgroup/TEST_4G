from usa_units import GROUPS, build_payload, extract_frames, followers, gap_s, leader

D01 = "1B0204000082A7001FFFFE7F13FF20FF9D009C00FF7F9E00FE7FFE7FFE7FFE7F2500FE7FFE7FFE7FEB013C00080008000900FE7FFE7F1E000000300300D10000D5D0000042526B00FE7FFE7F1FFF13FFFE7F000021001201FE7FFF7FFE7FFE7F31261B04"
D02 = "1B0204000082A7010000E6F63000030100FE00FE7FFE7FFE7FFE7F0807060000FFFFFFFF86761B04"
D05 = "1B0204000082A7060000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF1D241B04"


def test_extract_and_payload():
    text = "NATIONAL_USA_UNIT333_GET_DATA"
    unit, frames = extract_frames(text, D01 + D02 + D05)
    assert unit == "NATIONAL_USA_UNIT333"
    payload = build_payload(unit, frames)
    assert payload["i"] == "NATIONAL_USA_UNIT333"
    assert payload["d01"] == D01
    assert payload["d02"] == D02
    assert payload["d05"] == D05
    assert "d03" not in payload


def test_json_answer_counts_as_unit111():
    body = '{"i":"NATIONAL_USA_UNIT111","d01":"' + D01 + '","d02":"' + D02 + '","d05":"' + D05 + '"}'
    unit, frames = extract_frames(body, body.encode().hex())
    assert unit == "NATIONAL_USA_UNIT111"
    payload = build_payload(unit, frames)
    assert payload["i"] == "NATIONAL_USA_UNIT111"
    assert payload["d01"] == D01
    assert payload["d02"] == D02
    assert "d03" not in payload


def test_schedule():
    assert leader(0) == "NATIONAL_USA_UNIT111"
    assert followers(0) == ("NATIONAL_USA_UNIT222", "NATIONAL_USA_UNIT333")
    assert gap_s(0) == 15
    assert leader(1) == "NATIONAL_USA_UNIT444"
    assert followers(1) == ("NATIONAL_USA_UNIT555",)
    assert gap_s(1) == 20
    assert GROUPS[0][0] == "NATIONAL_USA_UNIT111"
