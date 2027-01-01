"""Tests for the repeater telemetry broadcast decoder.

The analyzer vectors come from the firmware's scripts/test_telemetry_decoder.js;
the real packet was heard from the Mount Catherine repeater by N7JMV-RAVENS-RP on
2026-10-31 and stored by CoreScope (scope4).
"""

from app.telemetry_broadcast import (
    BATTERY,
    EXTERNAL_VOLTAGE,
    NOISE,
    TEMPERATURE,
    decode_telemetry_packet,
    decode_telemetry_payload,
    is_telemetry_payload,
)

TEMPERATURE_PACKET = "3E00545442311122334455667788800092651E0008000102354A4E5082"
VOLTAGE_PACKET = "3E00545642311122334455667788800092651E000800010264C8FEFFDC"
EXTERNAL_VOLTAGE_PACKET = (
    "3E00495642311122334455667788800092651E00020800000004019026927109C427107FFF"
)

MOUNT_CATHERINE_TTB1 = (
    "3E817773D054544231744F7C7F27327FDF78C3E06A1E00A5353637373737434343434342424242423636"
    "353535353535343434343434343434343434343434343434343434343434343334343434343535354141"
    "414141413535343534343434343434343333333333333333333333333333333332323333333233333334"
    "34343B414142424242424241363535353534353434343434343434333334343333343333333333333433"
    "333334343434364141424242424242424242373535"
)


def _noise_payload(codes: list[int], interval: int = 15) -> bytes:
    header = (
        b"N1B1"
        + bytes.fromhex("1122334455667788")
        + (1704067200).to_bytes(4, "little")
        + interval.to_bytes(2, "little")
        + bytes([len(codes)])
    )
    bits = "".join(f"{c:05b}" for c in codes)
    bits += "0" * (-len(bits) % 8)
    return header + int(bits, 2).to_bytes(len(bits) // 8, "big")


def test_temperature_packet_matches_reference_decoder():
    decoded = decode_telemetry_packet(bytes.fromhex(TEMPERATURE_PACKET))
    assert decoded is not None
    assert decoded.kind == TEMPERATURE
    assert decoded.marker == "TTB1"
    assert decoded.source_id == "1122334455667788"
    assert decoded.first_epoch == 1704067200
    assert decoded.interval_minutes == 30
    assert [(s.status, s.value) for s in decoded.samples] == [
        ("missing", None),
        ("below", None),
        ("above", None),
        ("value", 0.0),
        ("value", 21.0),
        ("value", 25.0),
        ("value", 27.0),
        ("value", 77.0),
    ]
    assert decoded.samples[1].epoch == 1704067200 + 1800
    assert decoded.last_epoch == 1704067200 + 7 * 1800


def test_voltage_packet_matches_reference_decoder():
    decoded = decode_telemetry_packet(bytes.fromhex(VOLTAGE_PACKET))
    assert decoded is not None
    assert decoded.kind == BATTERY
    values = [
        (s.status, None if s.value is None else round(s.value * 1000)) for s in decoded.samples
    ]
    assert values == [
        ("missing", None),
        ("below", None),
        ("value", 1880),
        ("value", 2860),
        ("value", 3860),
        ("value", 4400),
        ("above", None),
        ("value", 4060),
    ]


def test_external_voltage_packet():
    decoded = decode_telemetry_packet(bytes.fromhex(EXTERNAL_VOLTAGE_PACKET))
    assert decoded is not None
    assert decoded.kind == EXTERNAL_VOLTAGE
    assert decoded.channel == 2
    assert decoded.samples[0].status == "missing"
    assert all(s.value is None or s.value > 0 for s in decoded.samples)
    assert len(decoded.samples) == 8


def test_noise_payload_codes():
    decoded = decode_telemetry_payload(_noise_payload([0, 2, 3, 29, 30, 31]))
    assert decoded is not None
    assert decoded.kind == NOISE
    assert decoded.channel == 1
    assert [(s.status, s.value) for s in decoded.samples] == [
        ("value", -120.0),
        ("value", -118.0),
        ("value", -116.0),
        ("value", -64.0),
        ("above", None),
        ("missing", None),
    ]


def test_noise_requires_fifteen_minute_interval():
    assert decode_telemetry_payload(_noise_payload([5], interval=30)) is None


def test_real_mount_catherine_packet():
    decoded = decode_telemetry_packet(bytes.fromhex(MOUNT_CATHERINE_TTB1))
    assert decoded is not None
    assert decoded.kind == TEMPERATURE
    assert decoded.source_id == "744f7c7f27327fdf"
    assert decoded.interval_minutes == 30
    assert len(decoded.samples) == 165
    assert decoded.samples[-1].value == 0.0  # 0x35
    assert all(s.status == "value" for s in decoded.samples)
    assert (
        -10 <= min(s.value for s in decoded.samples) <= max(s.value for s in decoded.samples) <= 20
    )


def test_rejects_non_telemetry_and_truncated():
    assert decode_telemetry_payload(b"HELLO WORLD") is None
    assert not is_telemetry_payload(b"MGR2" + bytes(20))
    truncated = bytes.fromhex(TEMPERATURE_PACKET)[:-3]
    assert decode_telemetry_packet(truncated) is None
    # A group-text packet with the same payload is not RAW_CUSTOM.
    group = bytes([0x15]) + bytes.fromhex(TEMPERATURE_PACKET)[1:]
    assert decode_telemetry_packet(group) is None


def test_external_current_icb1_packet():
    """ICB1 from inwmesh/meshcore-firmware: signed int16 BE mA half-hour averages."""
    header = (
        b"ICB1"
        + bytes.fromhex("c8a2c824ed789c64")
        + (1795795200).to_bytes(4, "little")
        + (30).to_bytes(2, "little")
        + bytes([3, 4])  # channel 3, 4 samples
    )
    data = b"".join(v.to_bytes(2, "big", signed=True) for v in (10, -1500, -32768, 32767))
    decoded = decode_telemetry_payload(header + data)
    assert decoded is not None
    assert decoded.kind == "external_current"
    assert decoded.channel == 3
    assert [(s.status, s.value) for s in decoded.samples] == [
        ("value", 0.010),
        ("value", -1.5),
        ("missing", None),
        ("value", 32.767),
    ]
    assert decode_telemetry_payload(header + data[:-1]) is None
