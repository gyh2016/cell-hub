"""Parsers for Quectel EC20 AT responses and URCs, validated against real EC20CEFAGR08A03M4G outputs."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from typing import Any

_ACT_MAP = {
    0: "GSM",
    1: "GSM Compact",
    2: "UTRAN (3G)",
    3: "GSM EGPRS",
    4: "UTRAN HSDPA",
    5: "UTRAN HSUPA",
    6: "UTRAN HSPA",
    7: "LTE",
    100: "CDMA",
}

_REG_STAT_MAP = {
    0: "not_registered",
    1: "registered_home",
    2: "searching",
    3: "registration_denied",
    4: "unknown",
    5: "registered_roaming",
}

_LTE_BW_MHZ = {
    0: 1.4,
    1: 3.0,
    2: 5.0,
    3: 10.0,
    4: 15.0,
    5: 20.0,
}


def _split_csv(text: str) -> list[str]:
    return next(csv.reader([text], skipinitialspace=True))


def _to_int(val: str | None) -> int | None:
    if val is None:
        return None
    s = val.strip().strip('"')
    if not s or s == "-":
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _to_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.strip().strip('"')
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


@dataclass(frozen=True)
class TempInfo:
    temp_c: float | None
    sensors: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ServingCellInfo:
    state: str
    rat: str | None = None
    duplex: str | None = None
    mcc: str | None = None
    mnc: str | None = None
    cell_id: str | None = None
    pcid: int | None = None
    earfcn: int | None = None
    band: str | None = None
    ul_bw_mhz: float | None = None
    dl_bw_mhz: float | None = None
    tac: str | None = None
    rsrp: int | None = None
    rsrq: int | None = None
    rssi: int | None = None
    sinr: int | None = None
    srxlev: int | None = None
    raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "rat": self.rat,
            "duplex": self.duplex,
            "mcc": self.mcc,
            "mnc": self.mnc,
            "cell_id": self.cell_id,
            "pcid": self.pcid,
            "earfcn": self.earfcn,
            "band": self.band,
            "ul_bw_mhz": self.ul_bw_mhz,
            "dl_bw_mhz": self.dl_bw_mhz,
            "tac": self.tac,
            "rsrp": self.rsrp,
            "rsrq": self.rsrq,
            "rssi": self.rssi,
            "sinr": self.sinr,
            "srxlev": self.srxlev,
        }


@dataclass(frozen=True)
class CpmsStatus:
    mem1: str
    used1: int
    total1: int
    mem2: str
    used2: int
    total2: int
    mem3: str
    used3: int
    total3: int


@dataclass(frozen=True)
class CmglPduEntry:
    index: int
    stat: int
    alpha: str
    length: int
    pdu: str


def parse_ati(lines: list[str]) -> dict[str, str]:
    """Parse ATI output, e.g. ['Quectel', 'EC20F', 'Revision: EC20CEFAGR08A03M4G']."""
    info: dict[str, str] = {}
    plain: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.lower().startswith("revision:"):
            info["revision"] = s.split(":", 1)[1].strip()
        else:
            plain.append(s)
    if len(plain) >= 1:
        info["manufacturer"] = plain[0]
    if len(plain) >= 2:
        info["model"] = plain[1]
    return info


def parse_single_value(lines: list[str], prefix: str | None = None) -> str | None:
    """Parse single-value outputs like AT+GSN, AT+QGMR, AT+CIMI, and AT+QCCID."""
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if prefix and s.upper().startswith(prefix.upper()):
            return s[len(prefix) :].strip().strip('"')
        if prefix is None:
            return s.strip('"')
    # Fallback when modem omits expected prefix
    for line in lines:
        s = line.strip()
        if s:
            return s.strip('"')
    return None


def parse_cpin(lines: list[str]) -> str | None:
    return parse_single_value(lines, prefix="+CPIN:")


def parse_cnum(lines: list[str]) -> str | None:
    """Parse AT+CNUM response, e.g. `+CNUM: \"MySIM\",\"+8613800138000\",145` -> '+8613800138000'."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+CNUM:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        if len(parts) >= 2:
            number = parts[1].strip().strip('"')
            if number:
                return number
    return None


def parse_qtemp(lines: list[str]) -> TempInfo:
    """Parse AT+QTEMP supporting both comma-list (`+QTEMP: 50,50,49`) and key/value formats."""
    sensors: dict[str, float] = {}
    numeric_values: list[float] = []

    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+QTEMP:"):
            continue
        body = s.split(":", 1)[1].strip()
        parts = _split_csv(body)
        if len(parts) == 2 and _to_float(parts[0]) is None and _to_float(parts[1]) is not None:
            key = parts[0].strip('"')
            val = float(parts[1].strip('"'))
            sensors[key] = val
            numeric_values.append(val)
        else:
            names = ("xo_therm", "pa_therm", "pmic_therm")
            for idx, item in enumerate(parts):
                val = _to_float(item)
                if val is not None:
                    label = names[idx] if idx < len(names) else f"sensor_{idx}"
                    sensors[label] = val
                    numeric_values.append(val)

    temp_c = max(numeric_values) if numeric_values else None
    return TempInfo(temp_c=temp_c, sensors=sensors)


def parse_cops(lines: list[str]) -> dict[str, Any]:
    """Parse AT+COPS?, e.g. `+COPS: 0,0,\"CHN-CT\",7`."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+COPS:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        mode = _to_int(parts[0]) if len(parts) > 0 else None
        fmt = _to_int(parts[1]) if len(parts) > 1 else None
        operator = parts[2].strip('"') if len(parts) > 2 else None
        act = _to_int(parts[3]) if len(parts) > 3 else None
        return {
            "mode": mode,
            "format": fmt,
            "operator": operator or None,
            "act": act,
            "network_type": _ACT_MAP.get(act) if act is not None else None,
        }
    return {"mode": None, "format": None, "operator": None, "act": None, "network_type": None}


def parse_csq(lines: list[str]) -> dict[str, int | None]:
    """Parse AT+CSQ, e.g. `+CSQ: 16,99`."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+CSQ:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        rssi_raw = _to_int(parts[0]) if len(parts) > 0 else None
        ber = _to_int(parts[1]) if len(parts) > 1 else None
        if rssi_raw is None or rssi_raw == 99 or not (0 <= rssi_raw <= 31):
            return {"rssi_raw": rssi_raw, "ber": ber, "rssi_dbm": None, "signal_percent": 0}
        rssi_dbm = -113 + 2 * rssi_raw
        signal_percent = round(rssi_raw * 100 / 31)
        return {
            "rssi_raw": rssi_raw,
            "ber": ber,
            "rssi_dbm": rssi_dbm,
            "signal_percent": signal_percent,
        }
    return {"rssi_raw": None, "ber": None, "rssi_dbm": None, "signal_percent": None}


def parse_reg_status(lines: list[str], prefix: str = "+CEREG:") -> dict[str, Any]:
    """Parse AT+CREG? / AT+CEREG?, e.g. `+CEREG: 0,1`."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith(prefix.upper()):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        n = _to_int(parts[0]) if len(parts) > 0 else None
        stat = _to_int(parts[1]) if len(parts) > 1 else None
        return {
            "n": n,
            "stat": stat,
            "status": _REG_STAT_MAP.get(stat, "unknown") if stat is not None else "unknown",
            "registered": stat in (1, 5),
        }
    return {"n": None, "stat": None, "status": "unknown", "registered": False}


def parse_ims_status(lines: list[str]) -> dict[str, Any]:
    """Parse AT+QCFG=\"ims\", e.g. `+QCFG: \"ims\",0,1`."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+QCFG:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        if len(parts) >= 3 and parts[0].strip('"').lower() == "ims":
            mode = _to_int(parts[1])
            reg = _to_int(parts[2])
            return {"mode": mode, "registered": reg == 1}
    return {"mode": None, "registered": False}


def parse_serving_cell(lines: list[str]) -> ServingCellInfo | None:
    """Parse AT+QENG=\"servingcell\" across LTE, WCDMA, GSM, and SEARCH states."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+QENG:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        if len(parts) < 2 or parts[0].strip('"').lower() != "servingcell":
            continue

        state = parts[1].strip('"')
        if len(parts) == 2 or state.upper() == "SEARCH":
            return ServingCellInfo(state=state, raw=s)

        rat = parts[2].strip('"').upper() if len(parts) > 2 else None
        if rat == "LTE" and len(parts) >= 17:
            # +QENG: "servingcell",<state>,"LTE",<is_tdd>,<mcc>,<mnc>,<cellid>,<pcid>,
            #        <earfcn>,<freq_band_ind>,<ul_bw>,<dl_bw>,<tac>,<rsrp>,<rsrq>,<rssi>,<sinr>,<srxlev>
            duplex = parts[3].strip('"').upper()
            band_num = _to_int(parts[9])
            ul_code = _to_int(parts[10])
            dl_code = _to_int(parts[11])
            return ServingCellInfo(
                state=state,
                rat="LTE",
                duplex=duplex,
                mcc=parts[4].strip('"'),
                mnc=parts[5].strip('"'),
                cell_id=parts[6].strip('"'),
                pcid=_to_int(parts[7]),
                earfcn=_to_int(parts[8]),
                band=f"B{band_num}" if band_num is not None else None,
                ul_bw_mhz=_LTE_BW_MHZ.get(ul_code) if ul_code is not None else None,
                dl_bw_mhz=_LTE_BW_MHZ.get(dl_code) if dl_code is not None else None,
                tac=parts[12].strip('"'),
                rsrp=_to_int(parts[13]),
                rsrq=_to_int(parts[14]),
                rssi=_to_int(parts[15]),
                sinr=_to_int(parts[16]),
                srxlev=_to_int(parts[17]) if len(parts) > 17 else None,
                raw=s,
            )

        if rat == "WCDMA" and len(parts) >= 12:
            # +QENG: "servingcell",<state>,"WCDMA",<mcc>,<mnc>,<lac>,<cellid>,<uarfcn>,<psc>,<rac>,<rscp>,<ecio>,...
            return ServingCellInfo(
                state=state,
                rat="WCDMA",
                mcc=parts[3].strip('"'),
                mnc=parts[4].strip('"'),
                tac=parts[5].strip('"'),
                cell_id=parts[6].strip('"'),
                earfcn=_to_int(parts[7]),
                pcid=_to_int(parts[8]),
                rsrp=_to_int(parts[10]),
                rsrq=_to_int(parts[11]),
                raw=s,
            )

        if rat == "GSM" and len(parts) >= 11:
            return ServingCellInfo(
                state=state,
                rat="GSM",
                mcc=parts[3].strip('"'),
                mnc=parts[4].strip('"'),
                tac=parts[5].strip('"'),
                cell_id=parts[6].strip('"'),
                earfcn=_to_int(parts[8]),
                band=parts[9].strip('"') or None,
                rssi=_to_int(parts[10]),
                raw=s,
            )

        return ServingCellInfo(state=state, rat=rat, raw=s)

    return None


def parse_cpms(lines: list[str]) -> CpmsStatus | None:
    """Parse AT+CPMS?, e.g. `+CPMS: \"ME\",2,255,\"ME\",2,255,\"ME\",2,255`."""
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+CPMS:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        if len(parts) >= 9:
            return CpmsStatus(
                mem1=parts[0].strip('"'),
                used1=_to_int(parts[1]) or 0,
                total1=_to_int(parts[2]) or 0,
                mem2=parts[3].strip('"'),
                used2=_to_int(parts[4]) or 0,
                total2=_to_int(parts[5]) or 0,
                mem3=parts[6].strip('"'),
                used3=_to_int(parts[7]) or 0,
                total3=_to_int(parts[8]) or 0,
            )
    return None


def parse_cmgl_pdu(lines: list[str]) -> list[CmglPduEntry]:
    """Parse AT+CMGL=4 PDU-mode listing into structured entries."""
    entries: list[CmglPduEntry] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if line.upper().startswith("+CMGL:"):
            parts = _split_csv(line.split(":", 1)[1].strip())
            if len(parts) >= 4 and idx + 1 < len(lines):
                pdu_line = lines[idx + 1].strip()
                msg_index = _to_int(parts[0])
                msg_stat = _to_int(parts[1])
                msg_len = _to_int(parts[3])
                if msg_index is not None and msg_stat is not None and msg_len is not None:
                    entries.append(
                        CmglPduEntry(
                            index=msg_index,
                            stat=msg_stat,
                            alpha=parts[2].strip('"'),
                            length=msg_len,
                            pdu=pdu_line,
                        )
                    )
                    idx += 2
                    continue
        idx += 1
    return entries


_CMTI_RE = re.compile(r'^\+CMTI:\s*"([^"]+)"\s*,\s*(\d+)$', re.IGNORECASE)
_CLIP_RE = re.compile(r'^\+CLIP:\s*"([^"]*)"\s*,\s*(\d+)', re.IGNORECASE)


def parse_cmti_urc(line: str) -> tuple[str, int] | None:
    """Parse `+CMTI: \"ME\",0` -> ('ME', 0)."""
    m = _CMTI_RE.match(line.strip())
    if not m:
        return None
    return m.group(1), int(m.group(2))


def parse_clip_urc(line: str) -> tuple[str, int] | None:
    """Parse `+CLIP: \"13800138000\",129,...` -> ('13800138000', 129)."""
    m = _CLIP_RE.match(line.strip())
    if not m:
        return None
    return m.group(1), int(m.group(2))


_CLCC_STATE_MAP = {
    0: "active",
    1: "held",
    2: "dialing",
    3: "alerting",
    4: "ringing",
    5: "waiting",
}


@dataclass(frozen=True)
class ClccEntry:
    call_idx: int
    direction: str  # "out" (0) | "in" (1)
    stat: int
    state: str
    mode: int  # 0=voice, 1=data, 2=fax
    multiparty: bool
    number: str
    addr_type: int | None = None


def parse_clcc(lines: list[str], *, voice_only: bool = True) -> list[ClccEntry]:
    """Parse AT+CLCC rows, filtering out EC20's mode=1 ECM data bearers when voice_only=True."""
    entries: list[ClccEntry] = []
    for line in lines:
        s = line.strip()
        if not s.upper().startswith("+CLCC:"):
            continue
        parts = _split_csv(s.split(":", 1)[1].strip())
        if len(parts) < 5:
            continue
        call_idx = _to_int(parts[0])
        dir_code = _to_int(parts[1])
        stat = _to_int(parts[2])
        mode = _to_int(parts[3])
        mpty = _to_int(parts[4])
        if call_idx is None or dir_code is None or stat is None or mode is None:
            continue
        if voice_only and mode != 0:
            continue
        number = parts[5].strip('"') if len(parts) > 5 else ""
        addr_type = _to_int(parts[6]) if len(parts) > 6 else None
        entries.append(
            ClccEntry(
                call_idx=call_idx,
                direction="in" if dir_code == 1 else "out",
                stat=stat,
                state=_CLCC_STATE_MAP.get(stat, "unknown"),
                mode=mode,
                multiparty=bool(mpty),
                number=number,
                addr_type=addr_type,
            )
        )
    return entries
