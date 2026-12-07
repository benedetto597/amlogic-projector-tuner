import json
from pathlib import Path

import pytest

from projector_tuner.adb import AdbClient, MdnsService, RunResult, parse_mdns_services
from projector_tuner.config import load_config, save_config
from projector_tuner import device
from projector_tuner.device import Projector, Status, parse_status


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses  # dict: tuple(args without adb path) -> RunResult
        self.calls = []

    def __call__(self, args, timeout):
        self.calls.append(args)
        key = tuple(args[1:])
        for k, v in self.responses.items():
            if key[: len(k)] == k:
                return v
        return RunResult(1, "", "unexpected")


MDNS = (
    "List of discovered mdns services\n"
    "adb-abc123-XyZ\t_adb-tls-connect._tcp\t192.168.1.50:37001\n"
    "adb-abc123-XyZ\t_adb-tls-pairing._tcp.\t192.168.1.50:37002\n"
    "garbage line\n\n"
)


def test_parse_mdns_services():
    s = parse_mdns_services(MDNS)
    assert s == [
        MdnsService("adb-abc123-XyZ", "_adb-tls-connect._tcp", "192.168.1.50", 37001),
        MdnsService("adb-abc123-XyZ", "_adb-tls-pairing._tcp", "192.168.1.50", 37002),
    ]
    assert s[0].address == "192.168.1.50:37001"


def test_client_discover_pair_connect_devices_shell():
    r = FakeRunner({
        ("mdns", "services"): RunResult(0, MDNS, ""),
        ("pair",): RunResult(0, "Successfully paired to 192.168.1.50:37002 [guid=x]", ""),
        ("connect",): RunResult(0, "connected to 192.168.1.50:37001", ""),
        ("devices",): RunResult(0, "List of devices attached\n192.168.1.50:37001\tdevice\nemulator-5554\toffline\n", ""),
        ("-s", "192.168.1.50:37001", "shell"): RunResult(0, "ok", ""),
    })
    c = AdbClient("adb", runner=r)
    tls = c.discover_tls()
    assert [x.address for x in tls] == ["192.168.1.50:37001"]
    assert c.pair("192.168.1.50:37002", "123456") is True
    assert c.connect("192.168.1.50:37001") is True
    assert c.devices() == ["192.168.1.50:37001"]
    assert c.shell("192.168.1.50:37001", "id").stdout == "ok"
    assert r.calls[-1] == ["adb", "-s", "192.168.1.50:37001", "shell", "id"]


def test_connect_failure_detected():
    r = FakeRunner({("connect",): RunResult(1, "cannot connect to 192.168.1.50:5555: refused", "")})
    assert AdbClient("adb", runner=r).connect("192.168.1.50:5555") is False


def test_pair_failure_detected():
    r = FakeRunner({("pair",): RunResult(1, "Failed: Wrong password or connection was dropped.", "")})
    assert AdbClient("adb", runner=r).pair("192.168.1.50:37002", "000000") is False


def test_parse_status_full():
    text = (
        "service=running\nsync_delay=0\ndnr=N\nnr2=0\nlow_latency=0\n"
        "hdmi=Hactive:1920;Vactive:1080;FrameRate:5998;\n"
    )
    assert parse_status(text) == Status(
        connected=True, service_running=True, sync_delay_ms=0, dnr=False, nr2=False,
        low_latency=False, hdmi="1920x1080@60",
    )


def test_parse_status_partial_and_garbage():
    st = parse_status("service=stopped\nsync_delay=abc\ndnr=Y\nnr2=1\nhdmi=Hactive:0;Vactive:0;FrameRate:0;\n")
    assert st.connected is True
    assert st.service_running is False
    assert st.sync_delay_ms is None
    assert st.dnr is True and st.nr2 is True
    assert st.low_latency is None
    assert st.hdmi is None


def test_scripts_contents():
    a = device.apply_tweaks_script()
    assert "hdmin_delay_duration" in a and "dnr_en" in a and "nr2_en" in a
    r = device.restore_defaults_script()
    assert "dnr_en" in r and "Y" in r
    assert "start gamemode" in device.service_script("start")
    assert "stop gamemode" in device.service_script("stop")
    with pytest.raises(ValueError):
        device.service_script("reboot")
    assert "PictureModeActivity" in device.open_picture_menu_script()
    for key in ("service=", "sync_delay=", "dnr=", "nr2=", "low_latency=", "hdmi="):
        assert key in device.STATUS_SCRIPT


def test_projector_status_and_offline():
    ok = FakeRunner({("-s", "S", "shell"): RunResult(0, "service=running\nsync_delay=73\n", "")})
    st = Projector(AdbClient("adb", runner=ok), "S").status()
    assert st.connected and st.service_running and st.sync_delay_ms == 73
    bad = FakeRunner({("-s", "S", "shell"): RunResult(1, "", "device offline")})
    assert Projector(AdbClient("adb", runner=bad), "S").status() == Status(connected=False)


def test_config_roundtrip(tmp_path: Path):
    p = tmp_path / "sub" / "config.json"
    assert load_config(p) == {}
    save_config({"last_address": "192.168.1.50:37001"}, p)
    assert json.loads(p.read_text(encoding="utf-8"))["last_address"] == "192.168.1.50:37001"
    assert load_config(p)["last_address"] == "192.168.1.50:37001"
    p.write_text("{not json", encoding="utf-8")
    assert load_config(p) == {}


def test_gui_importable_without_display():
    import projector_tuner.gui  # noqa: F401
    import projector_tuner.cli as cli
    assert callable(cli.main)
