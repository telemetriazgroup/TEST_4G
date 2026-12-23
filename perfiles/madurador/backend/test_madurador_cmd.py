"""Comandos RS485 del madurador: trama, rangos y confirmación."""

from madurador_cmd import (
    ack_matches,
    build,
    catalog,
    dir_from_text,
    is_server_get,
    names_collide,
    norm_imei,
    parse_pget,
    pause_event,
    pget_confirms,
    pget_rows,
)


PGET = (
    '{"i":"ASEPTIC003","rs":"PGet:18.0,17.2,17.8,0.0,0.0,0.0,0.0,90.0,88.0,5.0,4.8,'
    '140.0,150,40,2,1,48,0,1,2,3,10,1,4,90,30,3,1,40,90,15,5,2,5,1,25.0,8.0,30.0,'
    '10,1,1,0,0,0"}'
)


def test_set_uses_dir_not_mac():
    built = build("ASEPTIC003", "SET_PPM_SP", value=150)
    assert built["wire"] == "ASEPTIC003_SET_PPM_SP>150*"
    assert built["pget"] == 13
    try:
        build("d4ad20e01194 extra", "SET_PPM_SP", value=150)
        raise AssertionError("un dir inválido no debe armarse")
    except ValueError:
        pass


def test_reset_is_blocked():
    for cmd in ("RESET", "CONFIG?", "MAD001_RESET"):
        try:
            build("ASEPTIC003", cmd)
            raise AssertionError(cmd)
        except ValueError:
            pass


def test_tw_rules():
    built = build(
        "MAD001",
        "TW",
        writes=[
            {"idx": 0, "value": 18, "div": 100},
            {"idx": 9, "value": 2, "div": 1},
            {"idx": 3, "value": 5, "div": 100},
            {"idx": 8, "value": 1, "div": 1},
            {"idx": 4, "value": 90, "div": 100},
        ],
    )
    assert built["wire"] == "MAD001_TW(0,18,100),TW(9,2,1),TW(3,5,100),TW(8,1,1),TW(4,90,100),"
    try:
        build("MAD001", "TW", writes=[{"idx": 3, "value": 5, "div": 100}])
        raise AssertionError("CO2 sin AFAM+")
    except ValueError:
        pass
    try:
        build("MAD001", "TW", writes=[{"idx": 4, "value": 90, "div": 100}, {"idx": 0, "value": 18, "div": 100}])
        raise AssertionError("temperatura debe ir primero")
    except ValueError:
        pass


def test_pget_and_confirm():
    pget = parse_pget(PGET)
    assert pget["dir"] == "ASEPTIC003"
    assert pget["ppm_sp"] == 150
    assert pget["hum_sp"] == 90
    assert pget["fields"] == 44
    job = build("ASEPTIC003", "SET_PPM_SP", value=150)
    assert pget_confirms(job, pget)
    job_bad = build("ASEPTIC003", "SET_PPM_SP", value=120)
    assert not pget_confirms(job_bad, pget)


def test_operation_ack_and_window():
    job = build("ASEPTIC003", "RIPENER_RUN")
    assert job["wire"] == "ASEPTIC003_RIPENER_RUN"
    assert ack_matches(job, "ACTIVANDO RIPENER (RIPENER RUN)")
    rele = build("ASEPTIC003", "RELE", n=1, t=3)
    assert rele["wire"] == "ASEPTIC003_RELE(1,3)"
    assert ack_matches(rele, "SET_RELE 1 -> 3 OK")
    assert is_server_get("Server_Get\r\n")
    assert dir_from_text(PGET) == "ASEPTIC003"
    assert pause_event('{"i":"ASEPTIC003","rs":"PASOS EN PAUSA, COMANDOS AL REEFER"}') == "pause"
    assert pause_event('{"rs":"PASOS REANUDADOS"}') == "resume"
    assert names_collide("MAD1", "MAD10")
    assert not names_collide("ASEPTIC001", "ASEPTIC002")
    cat = catalog(parse_pget(PGET))
    assert cat["set"][0]["current"] == 150
    assert [mode["id"] for mode in cat["modes"]] == [
        "identificacion", "etileno", "humedad", "operacion", "rele", "reefer", "trama_write",
    ]
    assert cat["modes"][1]["format"] == "<DIR>_SET_PPM_…>entero*"
    assert cat["operating"]["ripener"] is True
    assert cat["arrival"]["wire"] == "ASEPTIC002_RELE(1,10)"
    assert cat["arrival"]["example"] == {"imei": "d4ad20dfdb0c", "cmd": "RELE", "n": 1, "t": 10}
    temp = next(row for row in cat["tw"]["indexes"] if row["idx"] == 0)
    assert temp["current"] == 18.0
    hum = next(row for row in cat["tw"]["indexes"] if row["idx"] == 8)
    assert hum["choices"][1]["label"] == "ON"
    assert norm_imei("D4:AD:20:DF:DB:0C") == "d4ad20dfdb0c"
    assert norm_imei("d4ad20dfdb0c") == "d4ad20dfdb0c"
    assert "RESET" in cat["blocked"]
    rows = pget_rows(parse_pget(PGET))
    assert len(rows) == 44
    assert rows[1]["name"] == "T_Suministro" and rows[1]["value"] == 17.2
    assert rows[2]["name"] == "T_Retorno" and rows[2]["value"] == 17.8
    assert rows[10]["name"] == "P_Co2" and rows[10]["value"] == 4.8
    assert rows[11]["name"] == "PPM_Now" and rows[11]["value"] == 140.0


if __name__ == "__main__":
    test_set_uses_dir_not_mac()
    test_reset_is_blocked()
    test_tw_rules()
    test_pget_and_confirm()
    test_operation_ack_and_window()
    print("ok")
