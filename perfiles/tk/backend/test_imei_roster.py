"""La ficha clasifica conectados y silencio de 2 h sin leer tramas."""

from imei_roster import _digits, build_view

NOW = "2026-12-16T20:00:00+00:00"


def test_roster_keeps_short_mac():
    assert _digits("d4ad20e010d") == "d4ad20e010d"
    assert _digits("d4ad20e010d8") == "d4ad20e010d"
    assert _digits("869387065333990") == "869387065333990"


def test_connected_and_silent():
    rows = [
        {
            "_id": "869387065333990",
            "imei": "869387065333990",
            "first_at": "2026-12-16T18:00:00+00:00",
            "last_info_at": "2026-12-16T19:55:00+00:00",
            "last_api_at": "2026-12-16T19:55:00+00:00",
            "last_api_status": "ok",
            "links": [
                {"addr": "190.187.158.20:9177", "ip": "190.187.158.20", "port": "9177", "live": True, "last_at": NOW},
                {"addr": "190.187.158.20:1000", "ip": "190.187.158.20", "port": "1000", "live": False, "last_at": "2026-12-16T12:00:00+00:00"},
            ],
        },
        {
            "_id": "869387066614737",
            "imei": "869387066614737",
            "first_at": "2026-12-16T10:00:00+00:00",
            "last_info_at": "2026-12-16T16:00:00+00:00",
            "last_api_at": "2026-12-16T16:00:00+00:00",
            "last_api_status": "ok",
            "links": [
                {"addr": "190.187.158.3:27844", "ip": "190.187.158.3", "port": "27844", "live": False, "last_at": "2026-12-16T16:00:00+00:00"},
            ],
        },
    ]
    view = build_view(rows, NOW)
    assert view["connected"] == 1
    assert view["live_sockets"] == 1
    assert view["silent_2h"] == 1
    by_imei = {item["imei"]: item for item in view["items"]}
    assert by_imei["869387065333990"]["live"] is True
    assert by_imei["869387065333990"]["connections"] == 1
    assert len(by_imei["869387065333990"]["links"]) == 2
    assert by_imei["869387066614737"]["silent_2h"] is True
    assert by_imei["869387066614737"]["links"][0]["port"] == "27844"


if __name__ == "__main__":
    test_roster_keeps_short_mac()
    test_connected_and_silent()
    print("ok")
