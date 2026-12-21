"""Criterios de aceptación de datos_homologar.md (sin Mongo / HTTP)."""

from homologate import (
    build_standard,
    build_tk_payload,
    classify_frame,
    date_key,
    hour_key,
    normalize_ident,
    parse_tk_rx,
    poll_minutes_for,
    split_json_objects,
)

SAMPLE_CONCAT = (
    '{"i":"POLLO_BEBE","d01":"1B0204000082A700F600FE7FEB00FB00F200EA00FF7FEF00EF00F000F000F0004300'
    "FE7FFE7FFE7FC8013C00560055005600FE7FFE7F000064002003760F0000E2020000DEAF0C00FE7FFE7FF600EB00"
    "FE7F000034022000FE7FFF7FFE7FFE7FA9D51B04\",\"d02\":\"1B0204000082A701010098082D000304016302"
    "FE7FFE7FFE7F7D000807030000FFFFFFFFA07F1B04\",\"d03\":\"1B0204000082A70200000000000000000101"
    "0000000000000000000000000001010093CE1B04\",\"d04\":\"1B0204000082A7034C4F535531393638313030"
    'ABF51B04","d05":"1B0204000082A70601003900FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFB3BB1B04"}'
    '{"i":"POLLO_BEBE","rs":"MP5000_GET_INFO"}'
)

FORMA_B = (
    '{"i":"POLLO_BEBE","d01":"1B0204000082A7060000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF1D241B04'
    "FE7FFE7FFE7FC6013C00010000000100FE7FFE7F0000000030033B0D0000A7000000781C0600FE7FFE7FDA00DB00"
    "FE7F000005000F00FE7FFF7FFE7FFE7FB5AB1B04\",\"d02\":\"1B0204000082A701000092099CFF030400FE00"
    "FE7FFE7FFE7FFE7F0807030000FFFFFFFF47FF1B04\",\"d03\":\"1B0204000082A70200000000000000000000"
    '01000000000000000000000000000000DF381B04","d04":"1B0204000082A7034C4F535531393638313030ABF51B04"}'
)


def test_split_concat_does_not_post_rs():
    objs = split_json_objects(SAMPLE_CONCAT)
    assert len(objs) == 2
    assert "d01" in objs[0]
    assert objs[1].get("rs") == "MP5000_GET_INFO"


def test_forma_a_standard_payload():
    classified = classify_frame(
        {"direction": "rx", "value_type": "hex", "text": SAMPLE_CONCAT}
    )
    assert classified["status"] == "ready"
    p = classified["payload"]
    assert p["i"] == "POLLO_BEBE"
    assert p["d01"] == "UNIT111"
    assert "82A700" in p["d02"]
    assert "82A701" in p["d03"]
    assert "82A706" in p["d08"]
    assert "82A702" not in p.get("d02", "")
    assert list(p.keys()) == ["i", "d01", "d02", "d03", "d08"]


def test_rs_and_header_skipped():
    rs = classify_frame(
        {
            "direction": "rx",
            "value_type": "hex",
            "text": '{"i":"POLLO_BEBE","rs":"MP5000_GET_DATA"}',
        }
    )
    assert rs["status"] == "skip"
    assert rs["reason"] == "status_rs"

    hdr = classify_frame(
        {
            "direction": "rx",
            "value_type": "tcp_header",
            "text": "CONNECT 1.2.3.4:1 → 9915",
        }
    )
    assert hdr["status"] == "skip"
    assert hdr["reason"] == "tcp_header"


def test_forma_b_does_not_map_alarm_to_d02():
    objs = split_json_objects(FORMA_B)
    payload = build_standard(objs[0])
    assert payload is None  # falta 82A700
    classified = classify_frame({"direction": "rx", "value_type": "hex", "text": FORMA_B})
    assert classified["status"] == "incomplete"
    assert "82A706" in classified["opcodes"]
    assert "82A700" not in classified["opcodes"]


RX_D02 = (
    "383639333837303635323735353438ffffffff"
    "1b0204000082a700f4fefe7f0eff07ff0b01d501ff7ff000fe7ffe7ffe7ffe7ffe7ffe7ffe7ffe7f"
    "b2013c00010001000000fe7ffe7f000000009c01feb1100048010000ef530100fe7ffe7ff4fe0eff"
    "470c000004008800fe7fff7fb54b1b04ffff"
)
RX_D03 = (
    "383639333837303635323735353438ffffffff"
    "1b0204000082a70100003cf63000030100fe00fe7ffe7ffe7ffe7f0807060000ffffffff1d981b04ffff"
)


def test_tk_response_splits_imei_and_blocks():
    d02 = parse_tk_rx(RX_D02)
    d03 = parse_tk_rx(RX_D03)
    assert d02["imei"] == "869387065275548"
    assert d02["opcode"] == "82a700"
    assert d02["payload"].startswith("1b0204000082a700")
    assert d03["imei"] == "869387065275548"
    assert d03["opcode"] == "82a701"
    assert "ffffffff1d981b04ffff" in d03["payload"]
    payload = build_tk_payload(d02["imei"], d02["payload"], d03["payload"])
    assert payload == {
        "i": "869387065275548",
        "d01": "UNIT111",
        "d02": d02["payload"],
        "d03": d03["payload"],
        "d08": "",
    }


RX_SIN_SEPARADOR_D02 = (
    "383639333837303636363134373337"
    "1b0204000082a700ebfefe7f4dff16ff5501b202ff7f0301fe7ffe7ffe7ffe7f2500"
    "fe7ffe7ffe7f89013c00000000000000fe7ffe7f00000000270375050300ce090200"
    "3955fe00fe7ffe7febfe4dfffe7f000003002101fe7fff7fb0ef1b04"
)
RX_SIN_SEPARADOR_D03 = (
    "383639333837303636363134373337"
    "1b0204000082a7010100f8f86400030100fe00fe7ffe7ffe7ffe7f0807060000ffffffff22791b04"
)


def test_tk_response_without_separator():
    """869387066614737 pega la trama al IMEI. El ffffffff de 82A701 va dentro del dato."""
    d02 = parse_tk_rx(RX_SIN_SEPARADOR_D02)
    d03 = parse_tk_rx(RX_SIN_SEPARADOR_D03)
    assert d02["imei"] == "869387066614737"
    assert d02["opcode"] == "82a700"
    assert d02["payload"].startswith("1b0204000082a700")
    assert d02["payload"].endswith("1b04")
    assert d03["imei"] == "869387066614737"
    assert d03["opcode"] == "82a701"
    assert d03["payload"].startswith("1b0204000082a701")
    assert "ffffffff22791b04" in d03["payload"]
    payload = build_tk_payload(d02["imei"], d02["payload"], d03["payload"])
    assert payload["i"] == "869387066614737"
    assert payload["d02"] == d02["payload"]
    assert payload["d03"] == d03["payload"]


MAC_HB_DOS = "d40ad0200e00100d"
MAC_HB_UNO = "d40ad0200e000f04"
MAC_HB_FULL = "d4ad20e010d800"
MAC_RX_D02 = (
    "d4ad20e010d81b0204000082a70012fffe7f78ff61ff5f01ab02ff7ff900fe7ffe7ffe7ffe7f1d00"
    "fe7ffe7ffe7fa7013c005f0065006700fe7ffe7f1e00640023036b0100002b000000ed090000fe7ffe7f"
    "12ff78fffe7f00002e026502fe7fff7ffe7ffe7f022b1b04"
)
MAC_RX_D03 = (
    "d4ad20e010d81b0204000082a701000030f86400030100fe00fe7ffe7ffe7ffe7f0807060000ffffffffb2ba1b04"
)


def test_mac_device_uses_short_id():
    """El latido relleno y la respuesta identifican al equipo por la forma corta."""
    assert parse_tk_rx(MAC_HB_DOS) == {"imei": "d4ad20e010d", "payload": "", "opcode": None}
    assert parse_tk_rx(MAC_HB_UNO)["imei"] == "d4ad20e00f4"
    assert parse_tk_rx(MAC_HB_FULL)["imei"] == "d4ad20e010d"
    d02 = parse_tk_rx(MAC_RX_D02)
    d03 = parse_tk_rx(MAC_RX_D03)
    assert d02["imei"] == "d4ad20e010d"
    assert d02["opcode"] == "82a700"
    assert d02["payload"].startswith("1b0204000082a700")
    assert d03["imei"] == "d4ad20e010d"
    assert d03["opcode"] == "82a701"
    payload = build_tk_payload(d02["imei"], d02["payload"], d03["payload"])
    assert payload["i"] == "d4ad20e010d"
    assert payload["d08"] == ""
    assert normalize_ident("D4AD20E010D8") == "d4ad20e010d"
    assert normalize_ident("869387065275548") == "869387065275548"
    assert poll_minutes_for(2, {"d4ad20e010d": 4}, "d4ad20e010d") == 4
    assert poll_minutes_for(2, {"d4ad20e010d": 4}, "869387065275548") == 2


def test_hour_key_lima():
    assert hour_key("2026-09-09T15:26:41.752381Z") == "2026-09-09 10:00"
    assert date_key("2026-09-09T15:26:41.752381Z") == "2026-09-09"


if __name__ == "__main__":
    test_split_concat_does_not_post_rs()
    test_forma_a_standard_payload()
    test_rs_and_header_skipped()
    test_forma_b_does_not_map_alarm_to_d02()
    test_tk_response_splits_imei_and_blocks()
    test_tk_response_without_separator()
    test_mac_device_uses_short_id()
    test_hour_key_lima()
    print("ok")
