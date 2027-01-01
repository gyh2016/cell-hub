"""3GPP TS 23.040 / TS 23.038 SMS PDU encoder & decoder (GSM-7, UCS2, UDH concat)."""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# 3GPP TS 23.038 default 7-bit alphabet (128 entries)
_GSM7_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅå"
    "Δ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ"
    " !\"#¤%&'()*+,-./"
    "0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNO"
    "PQRSTUVWXYZÄÖÑÜ§"
    "¿abcdefghijklmno"
    "pqrstuvwxyzäöñüà"
)

_GSM7_EXT: dict[int, str] = {
    0x0A: "\f",
    0x14: "^",
    0x28: "{",
    0x29: "}",
    0x2F: "\\",
    0x3C: "[",
    0x3D: "~",
    0x3E: "]",
    0x40: "|",
    0x65: "€",
}

_CHAR_TO_GSM7_BASIC: dict[str, int] = {
    ch: idx for idx, ch in enumerate(_GSM7_BASIC) if idx != 0x1B
}
_CHAR_TO_GSM7_EXT: dict[str, int] = {ch: code for code, ch in _GSM7_EXT.items()}

_CONCAT_REF_COUNTER = itertools.cycle(range(1, 256))


@dataclass(frozen=True)
class EncodedPduSegment:
    pdu_hex: str
    tpdu_len: int
    encoding: str  # "gsm7" | "ucs2"
    seq_num: int
    total_parts: int
    ref_id: int | None = None


@dataclass(frozen=True)
class DecodedSms:
    smsc: str | None
    sender: str
    peer_number: str
    content: str
    encoding: str  # "gsm7" | "ucs2" | "8bit"
    timestamp: str | None
    pdu_hex: str
    concat_ref: int | None = None
    concat_total: int = 1
    concat_seq: int = 1


def normalize_peer_number(number: str) -> str:
    """Normalize phone numbers for conversation grouping while keeping short codes & alpha IDs."""
    cleaned = number.strip()
    if not cleaned:
        return "UNKNOWN"
    # Keep alphanumeric sender IDs (e.g. "GitHub", "Google") verbatim
    if any(ch.isalpha() for ch in cleaned):
        return cleaned
    compact = re.sub(r"[\s\-()]", "", cleaned)
    # Normalize Mainland China +861xxxxxxxxxx / 861xxxxxxxxxx -> 1xxxxxxxxxx so chats merge cleanly
    if compact.startswith("+86") and len(compact) == 14 and compact[3:].isdigit():
        return compact[3:]
    if compact.startswith("86") and len(compact) == 13 and compact.isdigit() and compact[2] == "1":
        return compact[2:]
    return compact


def _swap_semi_octets(hex_str: str) -> str:
    return "".join(hex_str[i + 1] + hex_str[i] for i in range(0, len(hex_str), 2))


def _encode_address(number: str) -> tuple[int, int, str]:
    """Return (digit_count, ton_npi, swapped_bcd_hex) for TP-DA."""
    compact = re.sub(r"[\s\-()]", "", number.strip())
    if not compact:
        raise ValueError("Recipient phone number must not be empty")
    if compact.startswith("+"):
        digits = compact[1:]
        ton_npi = 0x91  # International ISDN
    else:
        digits = compact
        ton_npi = 0x81  # Unknown/National ISDN (works for mobile numbers & short codes like 10000/10001)
    if not digits.isdigit():
        raise ValueError(f"Unsupported recipient number format: {number!r}")
    padded = digits + ("F" if len(digits) % 2 == 1 else "")
    return len(digits), ton_npi, _swap_semi_octets(padded)


def _text_to_gsm7_septets(text: str) -> list[int] | None:
    """Convert text to GSM-7 septet values, or return None if any char requires UCS2."""
    septets: list[int] = []
    for ch in text:
        if ch in _CHAR_TO_GSM7_BASIC:
            septets.append(_CHAR_TO_GSM7_BASIC[ch])
        elif ch in _CHAR_TO_GSM7_EXT:
            septets.append(0x1B)
            septets.append(_CHAR_TO_GSM7_EXT[ch])
        else:
            return None
    return septets


def _pack_gsm7_septets(septets: list[int], fill_bits: int = 0) -> bytes:
    """Pack 7-bit septets into octets with optional leading fill bits (for UDH alignment)."""
    bits = 0
    bit_count = fill_bits
    out = bytearray()
    for val in septets:
        bits |= (val & 0x7F) << bit_count
        bit_count += 7
        while bit_count >= 8:
            out.append(bits & 0xFF)
            bits >>= 8
            bit_count -= 8
    if bit_count > 0:
        out.append(bits & 0xFF)
    return bytes(out)


def _unpack_gsm7_septets(data: bytes, septet_count: int, skip_septets: int = 0) -> str:
    """Unpack 7-bit septets from octets and decode GSM-7 basic + extension tables."""
    total_needed = skip_septets + septet_count
    septets: list[int] = []
    bits = 0
    bit_count = 0

    for byte in data:
        bits |= byte << bit_count
        bit_count += 8
        while bit_count >= 7 and len(septets) < total_needed:
            septets.append(bits & 0x7F)
            bits >>= 7
            bit_count -= 7
        if len(septets) >= total_needed:
            break

    useful = septets[skip_septets : skip_septets + septet_count]
    chars: list[str] = []
    idx = 0
    while idx < len(useful):
        code = useful[idx]
        if code == 0x1B and idx + 1 < len(useful):
            ext = _GSM7_EXT.get(useful[idx + 1])
            chars.append(ext if ext is not None else " ")
            idx += 2
        else:
            chars.append(_GSM7_BASIC[code] if code < len(_GSM7_BASIC) else " ")
            idx += 1
    return "".join(chars)


def _split_gsm7_septets(text: str, max_septets: int = 153) -> list[list[int]]:
    """Split GSM-7 text into septet chunks without cutting a 2-septet ESC sequence in half."""
    chunks: list[list[int]] = []
    current: list[int] = []
    for ch in text:
        pair = (
            [_CHAR_TO_GSM7_BASIC[ch]]
            if ch in _CHAR_TO_GSM7_BASIC
            else [0x1B, _CHAR_TO_GSM7_EXT[ch]]
        )
        if len(current) + len(pair) > max_septets:
            chunks.append(current)
            current = list(pair)
        else:
            current.extend(pair)
    if current or not chunks:
        chunks.append(current)
    return chunks


def _split_ucs2_bytes(text: str, max_bytes: int = 134) -> list[bytes]:
    """Split text into UTF-16BE byte chunks without splitting surrogate pairs (e.g. Emoji)."""
    chunks: list[bytes] = []
    current = bytearray()
    for ch in text:
        encoded = ch.encode("utf-16-be")
        if len(current) + len(encoded) > max_bytes:
            chunks.append(bytes(current))
            current = bytearray(encoded)
        else:
            current.extend(encoded)
    if current or not chunks:
        chunks.append(bytes(current))
    return chunks


def inspect_sms_encoding(text: str) -> dict[str, int | str]:
    """Return encoding type, unit count, and segment count for UI preview or validation."""
    septets = _text_to_gsm7_septets(text)
    if septets is not None:
        if len(septets) <= 160:
            return {"encoding": "gsm7", "units": len(septets), "segments": 1, "max_per_segment": 160}
        parts = _split_gsm7_septets(text, max_septets=153)
        return {"encoding": "gsm7", "units": len(septets), "segments": len(parts), "max_per_segment": 153}

    raw = text.encode("utf-16-be")
    code_units = len(raw) // 2
    if len(raw) <= 140:
        return {"encoding": "ucs2", "units": code_units, "segments": 1, "max_per_segment": 70}
    parts = _split_ucs2_bytes(text, max_bytes=134)
    return {"encoding": "ucs2", "units": code_units, "segments": len(parts), "max_per_segment": 67}


def encode_sms_submit(
    recipient: str,
    text: str,
    *,
    ref_id: int | None = None,
) -> list[EncodedPduSegment]:
    """Encode a message into one or more 3GPP SMS-SUBMIT PDUs (auto GSM-7/UCS2 & UDH concat)."""
    digit_len, ton_npi, addr_bcd = _encode_address(recipient)
    da_hex = f"{digit_len:02X}{ton_npi:02X}{addr_bcd}"
    septets = _text_to_gsm7_septets(text)

    # Single-part GSM-7
    if septets is not None and len(septets) <= 160:
        packed = _pack_gsm7_septets(septets)
        # First octet 0x11: SMS-SUBMIT + relative VP (1 byte 0xA7 = 24h)
        tpdu = f"1100{da_hex}0000A7{len(septets):02X}{packed.hex().upper()}"
        return [
            EncodedPduSegment(
                pdu_hex="00" + tpdu,
                tpdu_len=len(tpdu) // 2,
                encoding="gsm7",
                seq_num=1,
                total_parts=1,
            )
        ]

    # Multi-part GSM-7 with 8-bit concat UDH
    if septets is not None:
        parts = _split_gsm7_septets(text, max_septets=153)
        if len(parts) > 255:
            raise ValueError("Message exceeds 255 SMS segments")
        concat_ref = (ref_id if ref_id is not None else next(_CONCAT_REF_COUNTER)) & 0xFF
        total = len(parts)
        segments: list[EncodedPduSegment] = []
        # UDH = 6 bytes (48 bits) -> 7 septets (49 bits) -> 1 fill bit
        udh_septets = 7
        fill_bits = 1
        for seq, part_septets in enumerate(parts, start=1):
            udh = bytes([0x05, 0x00, 0x03, concat_ref, total, seq])
            packed = _pack_gsm7_septets(part_septets, fill_bits=fill_bits)
            udl = udh_septets + len(part_septets)
            # First octet 0x51: SMS-SUBMIT (0x01) + relative VP (0x10) + UDHI (0x40)
            tpdu = f"5100{da_hex}0000A7{udl:02X}{(udh + packed).hex().upper()}"
            segments.append(
                EncodedPduSegment(
                    pdu_hex="00" + tpdu,
                    tpdu_len=len(tpdu) // 2,
                    encoding="gsm7",
                    seq_num=seq,
                    total_parts=total,
                    ref_id=concat_ref,
                )
            )
        return segments

    # Single-part UCS2
    raw_ucs2 = text.encode("utf-16-be")
    if len(raw_ucs2) <= 140:
        tpdu = f"1100{da_hex}0008A7{len(raw_ucs2):02X}{raw_ucs2.hex().upper()}"
        return [
            EncodedPduSegment(
                pdu_hex="00" + tpdu,
                tpdu_len=len(tpdu) // 2,
                encoding="ucs2",
                seq_num=1,
                total_parts=1,
            )
        ]

    # Multi-part UCS2 with 8-bit concat UDH
    parts_bytes = _split_ucs2_bytes(text, max_bytes=134)
    if len(parts_bytes) > 255:
        raise ValueError("Message exceeds 255 SMS segments")
    concat_ref = (ref_id if ref_id is not None else next(_CONCAT_REF_COUNTER)) & 0xFF
    total = len(parts_bytes)
    segments = []
    for seq, chunk in enumerate(parts_bytes, start=1):
        udh = bytes([0x05, 0x00, 0x03, concat_ref, total, seq])
        ud = udh + chunk
        tpdu = f"5100{da_hex}0008A7{len(ud):02X}{ud.hex().upper()}"
        segments.append(
            EncodedPduSegment(
                pdu_hex="00" + tpdu,
                tpdu_len=len(tpdu) // 2,
                encoding="ucs2",
                seq_num=seq,
                total_parts=total,
                ref_id=concat_ref,
            )
        )
    return segments


def _decode_scts(raw7: bytes) -> str | None:
    """Decode 7-byte TP-SCTS semi-octet timestamp into ISO-8601 string with timezone offset."""
    if len(raw7) != 7:
        return None
    try:
        vals = [int(_swap_semi_octets(raw7[i : i + 1].hex().upper())) for i in range(6)]
        year = 2000 + vals[0]
        month, day, hour, minute, second = vals[1], vals[2], vals[3], vals[4], vals[5]
        tz_swapped = ((raw7[6] & 0x0F) << 4) | ((raw7[6] & 0xF0) >> 4)
        negative = bool(tz_swapped & 0x80)
        tz_bcd = tz_swapped & 0x7F
        quarters = ((tz_bcd >> 4) * 10) + (tz_bcd & 0x0F)
        offset = timedelta(minutes=(-15 if negative else 15) * quarters)
        dt = datetime(year, month, day, hour, minute, second, tzinfo=timezone(offset))
        return dt.isoformat()
    except Exception:
        return None


def _detect_dcs_encoding(dcs: int) -> str:
    """Classify TP-DCS into 'gsm7', 'ucs2', or '8bit' per 3GPP TS 23.038."""
    high_nibble = (dcs >> 4) & 0x0F
    if high_nibble in (0x0, 0x1, 0x2, 0x3):
        alphabet = (dcs >> 2) & 0x03
        if alphabet == 0:
            return "gsm7"
        if alphabet == 1:
            return "8bit"
        if alphabet == 2:
            return "ucs2"
    if high_nibble == 0xF:
        return "8bit" if (dcs & 0x04) else "gsm7"
    if high_nibble == 0xE:
        return "ucs2"
    return "ucs2" if dcs == 0x08 else "gsm7"


def _parse_concat_udh(udh: bytes) -> tuple[int | None, int, int]:
    """Extract (ref_id, total_parts, seq_num) from UDH IEs (supports 8-bit 0x00 and 16-bit 0x08)."""
    pos = 0
    while pos + 2 <= len(udh):
        iei = udh[pos]
        iedl = udh[pos + 1]
        data = udh[pos + 2 : pos + 2 + iedl]
        pos += 2 + iedl
        if iei == 0x00 and iedl == 3 and len(data) == 3:
            ref_id, total, seq = data[0], data[1], data[2]
            if total >= 1 and 1 <= seq <= total:
                return ref_id, total, seq
        elif iei == 0x08 and iedl == 4 and len(data) == 4:
            ref_id = (data[0] << 8) | data[1]
            total, seq = data[2], data[3]
            if total >= 1 and 1 <= seq <= total:
                return ref_id, total, seq
    return None, 1, 1


def decode_sms_deliver(pdu_hex: str) -> DecodedSms:
    """Decode an incoming 3GPP SMS-DELIVER PDU (GSM-7, UCS2, 8-bit, alphanumeric OA, UDH concat)."""
    clean_hex = pdu_hex.strip().upper()
    raw = bytes.fromhex(clean_hex)
    if len(raw) < 10:
        raise ValueError("PDU too short")

    smsc_len = raw[0]
    pos = 1 + smsc_len
    smsc: str | None = None
    if smsc_len > 1:
        smsc_ton = raw[1]
        smsc_digits = _swap_semi_octets(raw[2:pos].hex().upper()).rstrip("F")
        smsc = ("+" if smsc_ton == 0x91 else "") + smsc_digits

    first_octet = raw[pos]
    pos += 1
    has_udh = bool(first_octet & 0x40)

    oa_len = raw[pos]
    oa_ton = raw[pos + 1]
    pos += 2
    oa_byte_len = (oa_len + 1) // 2
    oa_bytes = raw[pos : pos + oa_byte_len]
    pos += oa_byte_len

    ton_bits = oa_ton & 0x70
    if ton_bits == 0x50:
        # Alphanumeric sender ID packed as GSM-7 septets
        septet_len = (oa_len * 4) // 7
        sender = _unpack_gsm7_septets(oa_bytes, septet_len)
    else:
        digits = _swap_semi_octets(oa_bytes.hex().upper()).rstrip("F")
        sender = ("+" if ton_bits == 0x10 else "") + digits

    _pid = raw[pos]
    dcs = raw[pos + 1]
    pos += 2
    encoding = _detect_dcs_encoding(dcs)

    timestamp = _decode_scts(raw[pos : pos + 7])
    pos += 7

    udl = raw[pos]
    pos += 1
    ud = raw[pos:]

    concat_ref: int | None = None
    concat_total = 1
    concat_seq = 1

    if encoding == "gsm7":
        if has_udh and len(ud) >= 1:
            udhl = ud[0]
            udh_bytes = ud[1 : 1 + udhl]
            concat_ref, concat_total, concat_seq = _parse_concat_udh(udh_bytes)
            udh_septets = math.ceil((1 + udhl) * 8 / 7)
            text_septets = max(0, udl - udh_septets)
            content = _unpack_gsm7_septets(ud, text_septets, skip_septets=udh_septets)
        else:
            content = _unpack_gsm7_septets(ud, udl, skip_septets=0)
    elif encoding == "ucs2":
        ud_slice = ud[:udl]
        if has_udh and len(ud_slice) >= 1:
            udhl = ud_slice[0]
            udh_bytes = ud_slice[1 : 1 + udhl]
            concat_ref, concat_total, concat_seq = _parse_concat_udh(udh_bytes)
            payload = ud_slice[1 + udhl :]
        else:
            payload = ud_slice
        if len(payload) % 2 == 1:
            payload = payload[:-1]
        content = payload.decode("utf-16-be", errors="replace")
    else:
        ud_slice = ud[:udl]
        if has_udh and len(ud_slice) >= 1:
            udhl = ud_slice[0]
            udh_bytes = ud_slice[1 : 1 + udhl]
            concat_ref, concat_total, concat_seq = _parse_concat_udh(udh_bytes)
            payload = ud_slice[1 + udhl :]
        else:
            payload = ud_slice
        content = payload.decode("utf-8", errors="replace")

    return DecodedSms(
        smsc=smsc,
        sender=sender or "UNKNOWN",
        peer_number=normalize_peer_number(sender),
        content=content,
        encoding=encoding,
        timestamp=timestamp,
        pdu_hex=clean_hex,
        concat_ref=concat_ref,
        concat_total=concat_total,
        concat_seq=concat_seq,
    )
