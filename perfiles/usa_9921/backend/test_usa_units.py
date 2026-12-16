from usa_units import GROUPS, build_payload, extract_frames, plan_commands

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


def test_plan_probes_then_full_group():
    live = ["1.1.1.1:10", "1.1.1.1:20"]
    sends = plan_commands(live, {})
    assert [item[2] for item in sends] == [True, True]
    assert sends[0][1] == GROUPS[0][0]
    assert sends[1][1] == GROUPS[1][0]
    bound = {"1.1.1.1:10": 0}
    full = plan_commands(live, bound)
    units = [item[1] for item in full if item[0] == "1.1.1.1:10"]
    assert units == list(GROUPS[0])
