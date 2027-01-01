"""Decoder for repeater telemetry broadcast packets.

Repeater firmware with telemetry broadcast support can send its own
telemetry history as ``RAW_CUSTOM`` (0x0F) packets along its ``data.tx`` route,
instead of every reading needing an admin login to the repeater. Each packet
starts with a 4-byte ASCII marker and carries plaintext samples, oldest first.

Layout (little endian), from the firmware's ``src/helpers/TelemetryHistory.h`` and
``docs/_javascript/telemetry_decoder.js``:

``TTB1`` / ``TVB1`` / ``N1B1`` / ``N2B1`` (19-byte header)::

    0   4  marker
    4   8  source ID (first 8 bytes of the repeater public key)
    12  4  epoch of the oldest sample
    16  2  sample interval in minutes
    18  1  sample count

``IVB1`` (20-byte header): same as above, then ``18 = I2C/LPP channel``,
``19 = sample count``.

Sample encodings:

- ``TTB1`` temperature, one byte: 0 missing, 1 below -50 C, 2 above 77 C,
  3..130 = code - 53 C.
- ``TVB1`` battery voltage, one byte: 0 missing, 1 below 1.88 V, 255 above
  4.40 V, otherwise 1880 + (code - 2) * 10 mV.
- ``IVB1`` external I2C voltage, 15-bit big-endian bit-packed codes:
  0 missing, otherwise code * 20 mV.
- ``N1B1`` / ``N2B1`` noise floor (main radio / radio2), 5-bit packed codes,
  15-minute interval: 0..2 = -120..-118 dBm, 3..29 = -118 + (code - 2) * 2 dBm,
  30 = above -64 dBm (MAX), 31 missing.

The packets are not signed, so a reading only tells you what *some* sender
claimed for that source ID.
"""

from __future__ import annotations

from dataclasses import dataclass, field

TEMPERATURE = "temperature"
BATTERY = "battery"
EXTERNAL_VOLTAGE = "external_voltage"
# ICB1 (inwmesh/meshcore-firmware): half-hour AVERAGE current, signed int16
# big-endian mA per sample, 0x8000 missing; same 20-byte header as IVB1.
EXTERNAL_CURRENT = "external_current"
NOISE = "noise"

_MARKERS: dict[bytes, tuple[str, int]] = {
    # marker -> (kind, radio profile / 0)
    b"TTB1": (TEMPERATURE, 0),
    b"TVB1": (BATTERY, 0),
    b"IVB1": (EXTERNAL_VOLTAGE, 0),
    b"ICB1": (EXTERNAL_CURRENT, 0),
    b"N1B1": (NOISE, 1),
    b"N2B1": (NOISE, 2),
}

_HEADER_SIZE = 19
_EXTERNAL_HEADER_SIZE = 20
_MAX_BYTE_SAMPLES = 165
_MAX_EXTERNAL_SAMPLES = 64
_MAX_NOISE_SAMPLES = 255
_EXTERNAL_BITS = 15
_NOISE_BITS = 5


@dataclass(frozen=True)
class TelemetrySample:
    epoch: int
    value: float | None  # volts, degrees C or dBm; None when missing/out of range
    status: str  # "value", "missing", "below", "above"


@dataclass(frozen=True)
class DecodedTelemetry:
    marker: str
    kind: str
    source_id: str  # 16 lowercase hex characters
    first_epoch: int
    interval_minutes: int
    # LPP channel for IVB1, radio profile (1 or 2) for noise, 0 otherwise.
    channel: int
    samples: list[TelemetrySample] = field(default_factory=list)

    @property
    def last_epoch(self) -> int:
        return self.first_epoch + (len(self.samples) - 1) * self.interval_minutes * 60


def is_telemetry_payload(payload: bytes) -> bool:
    """Cheap check used on every RAW_CUSTOM packet before a full decode."""
    return payload[:4] in _MARKERS


def _read_bits(data: bytes, bit_offset: int, width: int) -> int:
    value = 0
    for bit in range(bit_offset, bit_offset + width):
        value = (value << 1) | ((data[bit // 8] >> (7 - (bit % 8))) & 1)
    return value


def _temperature(code: int) -> tuple[float | None, str]:
    if code == 0:
        return None, "missing"
    if code == 1:
        return None, "below"
    if code == 2:
        return None, "above"
    if code <= 130:
        return float(code - 53), "value"
    return None, "missing"  # reserved code: treat as no reading


def _battery(code: int) -> tuple[float | None, str]:
    if code == 0:
        return None, "missing"
    if code == 1:
        return None, "below"
    if code == 255:
        return None, "above"
    return (1880 + (code - 2) * 10) / 1000.0, "value"


def _external_voltage(code: int) -> tuple[float | None, str]:
    if code == 0:
        return None, "missing"
    return code * 20 / 1000.0, "value"


def _noise(code: int) -> tuple[float | None, str]:
    if code == 31:
        return None, "missing"
    if code == 30:
        return None, "above"
    if code <= 2:
        return float(-120 + code), "value"
    return float(-118 + (code - 2) * 2), "value"


def decode_telemetry_payload(payload: bytes) -> DecodedTelemetry | None:
    """Decode a RAW_CUSTOM payload. Returns None if it isn't valid telemetry."""
    entry = _MARKERS.get(payload[:4])
    if entry is None:
        return None
    kind, profile = entry
    current = kind == EXTERNAL_CURRENT
    external = kind == EXTERNAL_VOLTAGE or current
    header_size = _EXTERNAL_HEADER_SIZE if external else _HEADER_SIZE
    if len(payload) < header_size:
        return None

    source_id = payload[4:12].hex()
    first_epoch = int.from_bytes(payload[12:16], "little")
    interval_minutes = int.from_bytes(payload[16:18], "little")
    if external:
        channel = payload[18]
        count = payload[19]
        max_samples = _MAX_EXTERNAL_SAMPLES
        if channel == 0:
            return None
    else:
        channel = profile
        count = payload[18]
        max_samples = _MAX_NOISE_SAMPLES if kind == NOISE else _MAX_BYTE_SAMPLES

    if count < 1 or count > max_samples or interval_minutes == 0:
        return None
    if kind == NOISE and interval_minutes != 15:
        return None

    data = payload[header_size:]
    if kind == NOISE:
        needed = (count * _NOISE_BITS + 7) // 8
    elif current:
        needed = count * 2
    elif external:
        needed = (count * _EXTERNAL_BITS + 7) // 8
    else:
        needed = count
    if len(data) < needed:
        return None

    step = interval_minutes * 60
    samples: list[TelemetrySample] = []
    for index in range(count):
        if kind == NOISE:
            value, status = _noise(_read_bits(data, index * _NOISE_BITS, _NOISE_BITS))
        elif current:
            code = int.from_bytes(data[2 * index : 2 * index + 2], "big", signed=True)
            value, status = (None, "missing") if code == -32768 else (code / 1000.0, "value")
        elif external:
            value, status = _external_voltage(
                _read_bits(data, index * _EXTERNAL_BITS, _EXTERNAL_BITS)
            )
        elif kind == TEMPERATURE:
            value, status = _temperature(data[index])
        else:
            value, status = _battery(data[index])
        samples.append(TelemetrySample(first_epoch + index * step, value, status))

    return DecodedTelemetry(
        marker=payload[:4].decode("ascii"),
        kind=kind,
        source_id=source_id,
        first_epoch=first_epoch,
        interval_minutes=interval_minutes,
        channel=channel,
        samples=samples,
    )


def decode_telemetry_packet(raw_packet: bytes) -> DecodedTelemetry | None:
    """Decode a complete MeshCore packet; only RAW_CUSTOM packets qualify."""
    from app.decoder import PayloadType, parse_packet

    info = parse_packet(raw_packet)
    if info is None or info.payload_type != PayloadType.RAW_CUSTOM:
        return None
    return decode_telemetry_payload(info.payload)


# ── Channel telemetry (inwmesh/meshcore-firmware) ───────────────────────────
# GRP_DATA datagrams on a channel (default #inwm-telemetry) with data type
# 0xFF54; the inner blob is an unchanged TTB1/TVB1/... block. Same AES-128-ECB
# + 2-byte HMAC as channel text. Matches CoreScope's decoder (e18063a6).

CHANNEL_TELEMETRY_DATA_TYPE = 0xFF54
DEFAULT_TELEMETRY_CHANNEL = "#inwm-telemetry"


def hashtag_channel_key(name: str) -> bytes:
    """Key of a #hashtag channel: first 16 bytes of SHA-256 of its name."""
    import hashlib

    return hashlib.sha256(name.encode("utf-8")).digest()[:16]


def channel_key_from_setting(value: str) -> bytes:
    """'#name' (hashtag channel) or a 32-hex-digit private channel secret."""
    value = value.strip()
    if value.startswith("#"):
        return hashtag_channel_key(value)
    return bytes.fromhex(value)


def channel_hash(key: bytes) -> int:
    import hashlib

    return hashlib.sha256(key).digest()[0]


def decrypt_group_data(payload: bytes, key: bytes) -> tuple[int, bytes] | None:
    """Decrypt a GRP_DATA payload. Returns (data_type, blob) or None."""
    import hashlib
    import hmac

    from Crypto.Cipher import AES

    if len(payload) < 3 + 16 or payload[0] != channel_hash(key):
        return None
    mac, ciphertext = payload[1:3], payload[3:]
    if len(ciphertext) % 16 != 0:
        return None
    if hmac.new(key + bytes(16), ciphertext, hashlib.sha256).digest()[:2] != mac:
        return None
    plain = AES.new(key, AES.MODE_ECB).decrypt(ciphertext)
    data_type = int.from_bytes(plain[0:2], "little")
    data_len = plain[2]
    if 3 + data_len > len(plain):
        return None
    return data_type, plain[3 : 3 + data_len]


def decode_channel_telemetry(payload: bytes, key: bytes) -> DecodedTelemetry | None:
    """Decode a GRP_DATA payload carrying channel telemetry, or None."""
    result = decrypt_group_data(payload, key)
    if result is None or result[0] != CHANNEL_TELEMETRY_DATA_TYPE:
        return None
    return decode_telemetry_payload(result[1])
