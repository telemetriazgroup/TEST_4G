"""Prueba de lecturas y decodificación inmediata. No publica el JSON."""

import asyncio

from datetime import datetime, timedelta, timezone

from homologate import TK_CMD_D02, TK_CMD_D03, first_wait_left, parse_poll_minutes, poll_minutes_for
from tk_analysis import BY_ID, build_frame, decode_pasted
from tk_probe import autosend_allowed, run_probe

ALARM = "1B0204000082A70601003900FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFB3BB1B04"
RX_SENSOR = (
    "383639333837303635323735353438ffffffff"
    "1b0204000082a700f4fefe7f0eff07ff0b01d501ff7ff000fe7ffe7ffe7ffe7ffe7ffe7ffe7ffe7f"
    "b2013c00010001000000fe7ffe7f000000009c01feb1100048010000ef530100fe7ffe7ff4fe0eff"
    "470c000004008800fe7fff7fb54b1b04"
)


def _value(decoded, name):
    for row in decoded["fields"]:
        if row["name"] == name:
            return row["value"]
    raise AssertionError(name)


def test_poll_minutes_general_and_per_imei():
    assert parse_poll_minutes(2) == 2
    assert parse_poll_minutes("4") == 4
    assert parse_poll_minutes(10) == 10
    for bad in (0, 1, 11, 61):
        try:
            parse_poll_minutes(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    own = {
        "869387065275625": 3,
        "869387065275548": 2,
        "869387065334482": 4,
    }
    assert poll_minutes_for(2, own, None) == 2
    assert poll_minutes_for(2, own, "869387065333990") == 2
    assert poll_minutes_for(1, own, "869387065275625") == 3
    assert poll_minutes_for(1, own, "869387065275548") == 2
    assert poll_minutes_for(1, own, "869387065334482") == 4


def test_first_connection_waits_three_minutes():
    now = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
    assert first_wait_left(None, now) == 1.0
    assert first_wait_left(now, now) == 180.0
    assert first_wait_left(now - timedelta(seconds=179), now) == 1.0
    assert first_wait_left(now - timedelta(seconds=180), now) == 0.0
    assert first_wait_left(now - timedelta(seconds=180), now, spread_s=20) == 20.0
    assert first_wait_left(now - timedelta(minutes=10), now, spread_s=20) == 0.0


def test_catalog_matches_cycle_commands():
    assert BY_ID["sensors"]["hex"] == TK_CMD_D02
    assert BY_ID["control"]["hex"] == TK_CMD_D03


def test_hold_stops_autosend():
    assert autosend_allowed(False) is True
    assert autosend_allowed(True) is False


def test_trip_clock_and_unit_mode():
    trip = build_frame("82A704" + "261016140500")
    decoded = decode_pasted(trip, "trip")
    assert decoded["crc_ok"] is True
    assert _value(decoded, "Inicio de viaje") == "2026-10-16 14:05:00"

    info = build_frame("82A707" + "010001000C01040203")
    decoded = decode_pasted(info)
    assert decoded["query"] == "info_a"
    assert _value(decoded, "Modo de la unidad") == "Congelado"
    assert "agua" in _value(decoded, "Frío limitado")
    assert "corriente" in _value(decoded, "Frío limitado")
    assert _value(decoded, "Módem") == "Online"
    assert _value(decoded, "Multi-temperatura") == "manteniendo"


def test_ext_clock_is_not_bcd():
    # 11 chars + 20 de serie + año 26 (binario) mes 10 día 16 + 14:05:00 + setpoint 12.3
    body = "4C4F535531323334353637" + ("41" * 20) + "1A0A10" + "0E0500" + "7B00" + "7B00" + "7B00"
    decoded = decode_pasted(build_frame("82A720" + body))
    assert _value(decoded, "Container ID") == "LOSU1234567"
    assert _value(decoded, "Reloj del controlador").startswith("2026-10-16")
    assert _value(decoded, "Setpoint") == "12.3 °C"


def test_pasted_mac_reply_uses_short_id():
    decoded = decode_pasted(
        "d4ad20e010d81b0204000082a70012fffe7f78ff61ff5f01ab02ff7ff900fe7ffe7ffe7ffe7f1d00"
        "fe7ffe7ffe7fa7013c005f0065006700fe7ffe7f1e00640023036b0100002b000000ed090000fe7ffe7f"
        "12ff78fffe7f00002e026502fe7fff7ffe7ffe7f022b1b04"
    )
    assert decoded["imei"] == "d4ad20e010d"
    assert decoded["opcode"] == "82A700"


def test_pasted_rx_splits_imei():
    decoded = decode_pasted(RX_SENSOR)
    assert decoded["imei"] == "869387065275548"
    assert decoded["opcode"] == "82A700"
    assert decoded["query"] == "sensors"
    assert decoded["crc_ok"] is True
    assert decoded["fields"]


D02 = "1B0204000082A700C2FEFE7FFFFEC4FE5801C802FF7F0601FE7FFE7FFE7FFE7FFE7FFE7FFE7FFE7FA9013C005D005E005C00FE7FFE7F1E0064009C0158B21000A2010000D4930100FE7FFE7FC2FEFFFE3D0D000023029200FE7FFF7F5FD21B04"
D03 = "1B0204000082A70100003CF66400030100FE00FE7FFE7FFE7FFE7F0807060000FFFFFFFF90AA1B04"


def test_live_sensor_and_control_match_signed_values():
    from tk_analysis import decode_document

    doc = decode_document(D02 + D03)
    assert len(doc["items"]) == 2
    sensor, control = doc["items"]
    assert _value(sensor, "Suministro 1") == "-31.8 °C"
    assert _value(sensor, "Suministro 2") == "E01"
    assert _value(sensor, "Retorno") == "-25.7 °C"
    assert _value(sensor, "Serpentín compresor 2") == "E00"
    assert _value(sensor, "Tensión de línea") == "425 V"
    assert _value(sensor, "Corriente fase 1") == "9.3 A"
    assert _value(sensor, "Consumo") == "5.47 kW"
    assert "C2 FE" in sensor["fields"][0]["detail"]
    assert _value(control, "Setpoint") == "-25.0 °C"
    assert _value(control, "Carga de capacidad") == "100 %"
    assert _value(control, "Setpoint de humedad") == "E98"
    assert _value(control, "Fin de deshielo") == "18.0 °C"
    assert control["fields"][0]["detail"]


def test_alarm_number():
    decoded = decode_pasted(ALARM, "alarms")
    assert decoded["crc_ok"] is True
    assert "número 57" in _value(decoded, "Alarma 1")
    assert "sin reconocer" in _value(decoded, "Alarma 1")


def test_probe_decodes_and_does_not_build_post():
    posted: list[dict] = []

    async def send(_hx: str) -> bool:
        return True

    async def wait(expect: str, _sent_at: float, _timeout: float):
        return {"payload": ALARM, "opcode": expect, "imei": "869387065275548"}

    rows = asyncio.run(run_probe(["alarms", "no-such"], send, wait))
    assert posted == []
    assert rows[0]["ok"] is True
    assert rows[0]["query"] == "alarms"
    assert "d01" not in rows[0] and "d02" not in rows[0]
    assert rows[1]["ok"] is False
    assert rows[1]["error"] == "comando desconocido"


if __name__ == "__main__":
    test_poll_minutes_general_and_per_imei()
    test_first_connection_waits_three_minutes()
    test_catalog_matches_cycle_commands()
    test_hold_stops_autosend()
    test_trip_clock_and_unit_mode()
    test_ext_clock_is_not_bcd()
    test_pasted_mac_reply_uses_short_id()
    test_pasted_rx_splits_imei()
    test_alarm_number()
    test_probe_decodes_and_does_not_build_post()
    print("ok")
