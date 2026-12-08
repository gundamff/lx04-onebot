from scripts import device_wake_bridge as b


def test_device_reachable_service_origin_rewrites_loopback(monkeypatch):
    monkeypatch.setattr(b, "_host_lan_ipv4", lambda: "192.168.31.161")
    assert b._device_reachable_service_origin("http://127.0.0.1:8875") == "http://192.168.31.161:8875"
    assert b._device_reachable_service_origin("http://localhost:8875") == "http://192.168.31.161:8875"


def test_device_reachable_service_origin_keeps_lan():
    assert b._device_reachable_service_origin("http://192.168.31.10:8875") == "http://192.168.31.10:8875"


def test_device_reachable_service_origin_omits_when_no_lan(monkeypatch):
    monkeypatch.setattr(b, "_host_lan_ipv4", lambda: None)
    assert b._device_reachable_service_origin("http://127.0.0.1:8875") == ""
