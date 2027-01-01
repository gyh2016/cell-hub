"""Unit tests for Quectel EC20 AT response and URC parsers."""

from __future__ import annotations

from cellhub.modem.parsers import (
    parse_ati,
    parse_clip_urc,
    parse_cmgl_pdu,
    parse_cmti_urc,
    parse_cops,
    parse_cpin,
    parse_cpms,
    parse_csq,
    parse_ims_status,
    parse_qtemp,
    parse_reg_status,
    parse_serving_cell,
    parse_single_value,
)


def test_parse_identity_responses() -> None:
    ati = parse_ati(["Quectel", "EC20F", "Revision: EC20CEFAGR08A03M4G"])
    assert ati == {
        "manufacturer": "Quectel",
        "model": "EC20F",
        "revision": "EC20CEFAGR08A03M4G",
    }
    assert parse_single_value(["860000000000001"]) == "860000000000001"
    assert parse_single_value(["+QCCID: 89860300000000000001"], prefix="+QCCID:") == "89860300000000000001"
    assert parse_cpin(["+CPIN: READY"]) == "READY"


def test_parse_qtemp_comma_and_kv_formats() -> None:
    t1 = parse_qtemp(["+QTEMP: 50,51,49"])
    assert t1.temp_c == 51.0
    assert t1.sensors == {"xo_therm": 50.0, "pa_therm": 51.0, "pmic_therm": 49.0}

    t2 = parse_qtemp(['+QTEMP: "xo_therm","42"', '+QTEMP: "mdm_therm","45"'])
    assert t2.temp_c == 45.0
    assert t2.sensors == {"xo_therm": 42.0, "mdm_therm": 45.0}


def test_parse_radio_and_registration() -> None:
    cops = parse_cops(['+COPS: 0,0,"CHN-CT",7'])
    assert cops["operator"] == "CHN-CT"
    assert cops["network_type"] == "LTE"

    csq = parse_csq(["+CSQ: 16,99"])
    assert csq["rssi_raw"] == 16
    assert csq["rssi_dbm"] == -81
    assert csq["signal_percent"] == 52

    csq_none = parse_csq(["+CSQ: 99,99"])
    assert csq_none["rssi_dbm"] is None
    assert csq_none["signal_percent"] == 0

    cereg = parse_reg_status(["+CEREG: 0,1"], prefix="+CEREG:")
    assert cereg["registered"] is True
    assert cereg["status"] == "registered_home"

    ims = parse_ims_status(['+QCFG: "ims",0,1'])
    assert ims == {"mode": 0, "registered": True}


def test_parse_serving_cell_lte_and_search() -> None:
    cell = parse_serving_cell(
        ['+QENG: "servingcell","NOCONN","LTE","FDD",460,11,6A10A83,119,1650,3,5,5,1907,-113,-12,-81,5,6']
    )
    assert cell is not None
    assert cell.state == "NOCONN"
    assert cell.rat == "LTE"
    assert cell.duplex == "FDD"
    assert cell.band == "B3"
    assert cell.ul_bw_mhz == 20.0
    assert cell.dl_bw_mhz == 20.0
    assert cell.rsrp == -113
    assert cell.rsrq == -12
    assert cell.rssi == -81
    assert cell.sinr == 5

    searching = parse_serving_cell(['+QENG: "servingcell","SEARCH"'])
    assert searching is not None
    assert searching.state == "SEARCH"
    assert searching.rat is None


def test_parse_cpms_cmgl_and_urcs() -> None:
    cpms = parse_cpms(['+CPMS: "ME",2,255,"ME",2,255,"ME",2,255'])
    assert cpms is not None
    assert cpms.mem1 == "ME"
    assert cpms.used1 == 2
    assert cpms.total1 == 255

    entries = parse_cmgl_pdu(
        [
            "+CMGL: 0,0,,19",
            "00110005810100F00008A70867E58BE26D4191CF",
            "+CMGL: 1,1,,14",
            "00110005810100F10000A70331180E",
        ]
    )
    assert len(entries) == 2
    assert entries[0].index == 0
    assert entries[0].length == 19
    assert entries[1].index == 1
    assert entries[1].pdu == "00110005810100F10000A70331180E"

    assert parse_cmti_urc('+CMTI: "ME",4') == ("ME", 4)
    assert parse_clip_urc('+CLIP: "13800138000",129,"",0,"",0') == ("13800138000", 129)
