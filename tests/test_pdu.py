"""Unit tests for 3GPP SMS PDU encoder & decoder (GSM-7, UCS2, UDH concat, alphanumeric OA)."""

from __future__ import annotations

from cellhub.sms.pdu import (
    decode_sms_deliver,
    encode_sms_submit,
    inspect_sms_encoding,
    normalize_peer_number,
)


def _submit_to_deliver(submit_pdu_hex: str, sender: str = "10001") -> str:
    """Convert an encoded SMS-SUBMIT PDU into an equivalent SMS-DELIVER PDU for round-trip tests."""
    b = bytes.fromhex(submit_pdu_hex)
    pos = 1 + b[0]  # skip SMSC
    first = b[pos]
    udhi = first & 0x40
    pos += 2  # first octet + MR
    da_len = b[pos]
    da_ton = b[pos + 1]
    da_bytes = (da_len + 1) // 2
    oa_block = b[pos : pos + 2 + da_bytes]
    pos += 2 + da_bytes
    pid = b[pos]
    dcs = b[pos + 1]
    pos += 3  # pid + dcs + relative VP
    udl_and_ud = b[pos:]
    # 2026-12-31 23:37:27 +08:00 -> 62 21 13 32 73 72 23
    scts = bytes.fromhex("62211332737223")
    deliver = bytes([0x00, 0x04 | udhi]) + oa_block + bytes([pid, dcs]) + scts + udl_and_ud
    return deliver.hex().upper()


def test_encode_short_gsm7_and_ucs2() -> None:
    segs_gsm = encode_sms_submit("10001", "108")
    assert len(segs_gsm) == 1
    assert segs_gsm[0].encoding == "gsm7"
    assert segs_gsm[0].tpdu_len == 14
    assert segs_gsm[0].pdu_hex == "00110005810100F10000A70331180E"

    segs_ucs = encode_sms_submit("10000", "查询流量")
    assert len(segs_ucs) == 1
    assert segs_ucs[0].encoding == "ucs2"
    assert segs_ucs[0].tpdu_len == 19
    assert segs_ucs[0].pdu_hex == "00110005810100F00008A70867E58BE26D4191CF"


def test_roundtrip_long_gsm7_with_extensions() -> None:
    msg = "Hello [CellHub] {4G} €100! " * 10  # > 160 septets with GSM-7 extension chars
    info = inspect_sms_encoding(msg)
    assert info["encoding"] == "gsm7"
    assert info["segments"] >= 2

    segs = encode_sms_submit("+8613800138000", msg, ref_id=0x2A)
    assert len(segs) == info["segments"]

    decoded_parts = {}
    for seg in segs:
        d = decode_sms_deliver(_submit_to_deliver(seg.pdu_hex))
        assert d.encoding == "gsm7"
        assert d.concat_ref == 0x2A
        assert d.concat_total == len(segs)
        assert d.sender == "+8613800138000"
        assert d.peer_number == "13800138000"
        assert d.timestamp == "2026-12-31T23:37:27+08:00"
        decoded_parts[d.concat_seq] = d.content

    reassembled = "".join(decoded_parts[i] for i in sorted(decoded_parts))
    assert reassembled == msg


def test_roundtrip_long_ucs2_with_emoji_boundary() -> None:
    # Mix Chinese + surrogate-pair emoji right around the 67 code-unit boundary
    msg = "移远EC20长短信测试" * 8 + "🚀🎉" + "收尾校验内容" * 5
    segs = encode_sms_submit("13800138000", msg, ref_id=0x55)
    assert len(segs) >= 2
    assert all(s.encoding == "ucs2" for s in segs)

    parts = {}
    for seg in segs:
        d = decode_sms_deliver(_submit_to_deliver(seg.pdu_hex))
        assert d.concat_ref == 0x55
        parts[d.concat_seq] = d.content
    assert "".join(parts[i] for i in sorted(parts)) == msg


def test_decode_alphanumeric_sender() -> None:
    # "GitHub" packed in GSM-7: G(0x47) i(0x69) t(0x74) H(0x48) u(0x75) b(0x62) -> C7341D591703
    # 6 chars * 7 bits = 42 bits -> 11 semi-octets (0x0B), TON/NPI=0xD0
    # Payload "Code: 123456" (UCS2)
    oa_hex = "C7341D591703"
    payload = "Code: 123456".encode("utf-16-be")
    pdu = f"00040BD0{oa_hex}000862211332737223{len(payload):02X}{payload.hex().upper()}"
    decoded = decode_sms_deliver(pdu)
    assert decoded.sender == "GitHub"
    assert decoded.peer_number == "GitHub"
    assert decoded.content == "Code: 123456"


def test_normalize_peer_number() -> None:
    assert normalize_peer_number("+8613800138000") == "13800138000"
    assert normalize_peer_number("8613800138000") == "13800138000"
    assert normalize_peer_number("10001") == "10001"
    assert normalize_peer_number("GitHub") == "GitHub"
    assert normalize_peer_number("+1-415-555-0100") == "+14155550100"
