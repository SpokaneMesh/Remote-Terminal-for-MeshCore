"""CoreScope telemetry API source (MESHCORE_TELEMETRY_CORESCOPE_API_URLS)."""

from app.config import Settings
from app.services.telemetry_feed import api_series_to_decoded


def test_api_sources_parse_like_packet_sources():
    s = Settings(telemetry_corescope_api_urls="scope3=http://corescope-dev:3000/, plain:1")
    assert s.telemetry_corescope_api_sources == [
        ("scope3", "http://corescope-dev:3000"),
        ("corescope", "plain:1"),
    ]
    assert Settings().telemetry_corescope_api_sources == []


def test_series_conversion_keeps_sample_times_and_skips_derived_kinds():
    series = {
        "kind": "external_current",
        "channel": 2,
        "unit": "A",
        "samples": [
            {"t": 1795797000, "v": -0.5, "s": "value"},
            {"t": 1795795200, "v": 0.25, "s": "value"},
            {"t": 1795800600, "v": None, "s": "missing"},
        ],
    }
    d = api_series_to_decoded("c8a2c824ed789c64", series)
    assert d is not None
    assert (d.marker, d.kind, d.channel, d.interval_minutes) == ("ICB1", "external_current", 2, 30)
    assert [s.epoch for s in d.samples] == [1795795200, 1795797000, 1795800600]
    assert d.first_epoch == 1795795200
    assert d.samples[2].value is None and d.samples[2].status == "missing"
    assert api_series_to_decoded("x", {"kind": "external_power", "samples": [{"t": 1, "v": 1}]}) is None
    assert api_series_to_decoded("x", {"kind": "battery", "samples": []}) is None
    noise2 = api_series_to_decoded("x", {"kind": "noise", "channel": 2, "samples": [{"t": 1, "v": -100, "s": "value"}]})
    assert noise2.marker == "N2B1" and noise2.interval_minutes == 15
