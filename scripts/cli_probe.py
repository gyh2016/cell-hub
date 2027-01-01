#!/usr/bin/env python3
"""Standalone CLI probe to verify CellHub user-space libusb dual-port AT communication on macOS or Synology Docker.

Usage examples:
    python scripts/cli_probe.py                      # Full dual-port probe (AT, QENG, CMGL=4)
    python scripts/cli_probe.py --scan-only          # List USB descriptors without claiming interfaces
    python scripts/cli_probe.py --port aux           # Probe Interface 3 only
    python scripts/cli_probe.py --init --watch-urc 30 # Apply URC init & watch Interface 2 URCs for 30s
    python scripts/cli_probe.py --raw "AT+CSQ"       # Send one raw AT command
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

# Allow running directly from repository root without installing the package first.
_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from cellhub.modem.at_session import AtPortSession, AtTimeoutError, ModemDisconnectedError
from cellhub.modem.parsers import (
    parse_ati,
    parse_cmgl_pdu,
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
from cellhub.usb.channel import UsbBusyError, UsbChannelError, UsbDisconnectedError, UsbModemDevice
from cellhub.usb.scanner import scan_usb_devices


def _print_section(title: str) -> None:
    print(f"\n=== {title} ===", flush=True)


def _probe_aux_status(session: AtPortSession) -> dict[str, Any]:
    """Collect modem identity, radio, and cell metrics (intended for Interface 3)."""
    res: dict[str, Any] = {}

    r_at = session.execute("AT", timeout=3.0, retries=1)
    res["at_ok"] = r_at.ok
    res["at_ms"] = r_at.elapsed_ms

    ati = parse_ati(session.execute("ATI", timeout=3.0).lines)
    qgmr = parse_single_value(session.execute("AT+QGMR", timeout=3.0).lines)
    imei = parse_single_value(session.execute("AT+GSN", timeout=3.0).lines)
    iccid = parse_single_value(session.execute("AT+QCCID", timeout=3.0).lines, prefix="+QCCID:")
    imsi = parse_single_value(session.execute("AT+CIMI", timeout=3.0).lines)
    cpin = parse_cpin(session.execute("AT+CPIN?", timeout=3.0).lines)
    qtemp = parse_qtemp(session.execute("AT+QTEMP", timeout=3.0).lines)
    cops = parse_cops(session.execute("AT+COPS?", timeout=3.0).lines)
    csq = parse_csq(session.execute("AT+CSQ", timeout=3.0).lines)
    creg = parse_reg_status(session.execute("AT+CREG?", timeout=3.0).lines, prefix="+CREG:")
    cereg = parse_reg_status(session.execute("AT+CEREG?", timeout=3.0).lines, prefix="+CEREG:")
    ims = parse_ims_status(session.execute('AT+QCFG="ims"', timeout=3.0).lines)
    qeng_resp = session.execute('AT+QENG="servingcell"', timeout=4.0)
    serving_cell = parse_serving_cell(qeng_resp.lines)

    res.update(
        {
            "manufacturer": ati.get("manufacturer"),
            "model": ati.get("model"),
            "firmware": qgmr or ati.get("revision"),
            "imei": imei,
            "iccid": iccid,
            "imsi": imsi,
            "sim_status": cpin,
            "temp_c": qtemp.temp_c,
            "temp_sensors": qtemp.sensors,
            "operator": cops.get("operator"),
            "network_type": cops.get("network_type"),
            "csq": csq,
            "creg": creg,
            "cereg": cereg,
            "ims": ims,
            "serving_cell": serving_cell.to_dict() if serving_cell else None,
            "serving_cell_raw": qeng_resp.lines,
        }
    )
    return res


def _probe_main_sms(session: AtPortSession, apply_init: bool = False) -> dict[str, Any]:
    """Verify Interface 2 (main AT port): AT, urcport, CPMS, and non-destructive AT+CMGL=4."""
    res: dict[str, Any] = {}

    r_at = session.execute("AT", timeout=3.0, retries=1)
    res["at_ok"] = r_at.ok
    res["at_ms"] = r_at.elapsed_ms

    if apply_init:
        for init_cmd in (
            'AT+QURCCFG="urcport","usbat"',
            "AT+CMGF=0",
            "AT+CNMI=2,1,0,0,0",
            "AT+CLIP=1",
        ):
            r = session.execute(init_cmd, timeout=3.0, retries=1)
            res.setdefault("init_commands", {})[init_cmd] = r.status

    urcport_resp = session.execute('AT+QURCCFG="urcport"', timeout=3.0)
    res["urcport_raw"] = urcport_resp.lines

    cpms_resp = session.execute("AT+CPMS?", timeout=3.0)
    cpms = parse_cpms(cpms_resp.lines)
    res["cpms"] = (
        {
            "mem1": cpms.mem1,
            "used1": cpms.used1,
            "total1": cpms.total1,
            "mem2": cpms.mem2,
            "used2": cpms.used2,
            "total2": cpms.total2,
        }
        if cpms
        else None
    )

    # Ensure PDU mode before AT+CMGL=4 (non-destructive; never calls AT+CMGD)
    cmgf_resp = session.execute("AT+CMGF=0", timeout=3.0)
    res["cmgf0_ok"] = cmgf_resp.ok

    cmgl_resp = session.execute("AT+CMGL=4", timeout=8.0, retries=0)
    entries = parse_cmgl_pdu(cmgl_resp.lines)
    res["cmgl_ok"] = cmgl_resp.ok
    res["cmgl_count"] = len(entries)
    res["cmgl_entries"] = [
        {
            "index": e.index,
            "stat": e.stat,
            "length": e.length,
            "pdu_preview": e.pdu[:40] + ("..." if len(e.pdu) > 40 else ""),
            "pdu_len_chars": len(e.pdu),
        }
        for e in entries
    ]
    return res


def main() -> int:
    parser = argparse.ArgumentParser(description="CellHub EC20 user-space libusb dual-port CLI probe")
    parser.add_argument("--vid", type=lambda s: int(s, 0), default=0x2C7C, help="USB VID (default: 0x2C7C)")
    parser.add_argument("--pid", type=lambda s: int(s, 0), default=0x0125, help="USB PID (default: 0x0125)")
    parser.add_argument("--usb-path", default=None, help="Target USB physical path, e.g. 1:1.4.2")
    parser.add_argument("--main-intf", type=int, default=2, help="Main AT interface number (default: 2)")
    parser.add_argument("--aux-intf", type=int, default=3, help="Aux AT interface number (default: 3)")
    parser.add_argument(
        "--port",
        choices=("both", "main", "aux"),
        default="both",
        help="Which AT interface(s) to probe (default: both)",
    )
    parser.add_argument("--scan-only", action="store_true", help="Only scan USB bus and print descriptors")
    parser.add_argument(
        "--init",
        action="store_true",
        help='Apply CellHub init commands on main port (urcport="usbat", CMGF=0, CNMI, CLIP)',
    )
    parser.add_argument(
        "--watch-urc",
        type=float,
        default=0.0,
        help="Watch URCs on main port for N seconds while optionally polling CSQ on aux port",
    )
    parser.add_argument("--raw", default=None, help="Send one raw AT command instead of full probe")
    parser.add_argument("--json", action="store_true", help="Output probe report as JSON")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable DEBUG logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    devices = scan_usb_devices(vid=args.vid, pid=args.pid)
    if not devices:
        print(
            f"ERROR: 未检测到 EC20 USB 设备 (VID={args.vid:#06x}, PID={args.pid:#06x})。"
            "请检查 USB 线缆与 /dev/bus/usb 容器映射权限。",
            file=sys.stderr,
        )
        return 1

    if not args.json:
        _print_section(f"USB 总线扫描结果（发现 {len(devices)} 台设备）")
        for d in devices:
            print(
                f"  - usb_path={d.usb_path} VID={d.vid:#06x} PID={d.pid:#06x} "
                f"Bus={d.bus} Addr={d.address} Interfaces={d.num_interfaces}"
            )
            for i in d.interfaces:
                if i.alternate_setting == 0 or i.bulk_in_address is not None:
                    bi = f"{i.bulk_in_address:#04x}" if i.bulk_in_address is not None else "-"
                    bo = f"{i.bulk_out_address:#04x}" if i.bulk_out_address is not None else "-"
                    print(
                        f"      Intf {i.number} (alt={i.alternate_setting}, "
                        f"class={i.interface_class:#04x}/{i.interface_subclass:#04x}/{i.interface_protocol:#04x}) "
                        f"BULK IN={bi} OUT={bo}"
                    )
        sys.stdout.flush()

    if args.scan_only:
        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "usb_path": d.usb_path,
                            "bus": d.bus,
                            "address": d.address,
                            "num_interfaces": d.num_interfaces,
                        }
                        for d in devices
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0

    report: dict[str, Any] = {"usb_path": None, "ports": {}, "urcs": []}
    usb_dev: UsbModemDevice | None = None
    main_session: AtPortSession | None = None
    aux_session: AtPortSession | None = None

    def _on_urc(port_label: str, line: str) -> None:
        item = {"port": port_label, "line": line, "ts": round(time.time(), 3)}
        report["urcs"].append(item)
        if not args.json:
            print(f"  [URC/{port_label}] {line}", flush=True)

    try:
        usb_dev = UsbModemDevice.open_device(usb_path=args.usb_path, vid=args.vid, pid=args.pid)
        report["usb_path"] = usb_dev.info.usb_path

        want_main = args.port in ("both", "main")
        want_aux = args.port in ("both", "aux")

        if want_main:
            try:
                ch_main = usb_dev.open_channel(args.main_intf)
                main_session = AtPortSession(
                    ch_main,
                    name=f"main-if{args.main_intf}",
                    on_urc=lambda line: _on_urc("main", line),
                ).start()
            except UsbBusyError as exc:
                msg = f"Interface {args.main_intf} 被其他进程占用（如本地 screen/桥接脚本）：{exc}"
                report["ports"]["main_error"] = msg
                if not args.json:
                    print(f"WARN: {msg}", file=sys.stderr)
                if args.port == "main":
                    return 2

        if want_aux:
            try:
                ch_aux = usb_dev.open_channel(args.aux_intf)
                aux_session = AtPortSession(
                    ch_aux,
                    name=f"aux-if{args.aux_intf}",
                    on_urc=lambda line: _on_urc("aux", line),
                ).start()
            except UsbBusyError as exc:
                msg = f"Interface {args.aux_intf} 被其他进程占用：{exc}"
                report["ports"]["aux_error"] = msg
                if not args.json:
                    print(f"WARN: {msg}", file=sys.stderr)
                if args.port == "aux":
                    return 2

        if args.raw:
            target = aux_session if (args.port != "main" and aux_session is not None) else main_session
            if target is None:
                print("ERROR: 目标 AT 端口不可用", file=sys.stderr)
                return 2
            resp = target.execute(args.raw, timeout=8.0, retries=0)
            if args.json:
                print(
                    json.dumps(
                        {
                            "port": target.name,
                            "command": resp.command,
                            "ok": resp.ok,
                            "status": resp.status,
                            "elapsed_ms": resp.elapsed_ms,
                            "lines": resp.lines,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                _print_section(f"原始 AT 响应 ({target.name}, {resp.elapsed_ms}ms)")
                print(resp.raw_text)
            return 0 if resp.ok else 3

        # Run dual-port probe concurrently when both ports are open to prove zero crosstalk!
        if main_session is not None and aux_session is not None:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fut_main = pool.submit(_probe_main_sms, main_session, args.init)
                fut_aux = pool.submit(_probe_aux_status, aux_session)
                report["ports"]["main"] = fut_main.result()
                report["ports"]["aux"] = fut_aux.result()
        else:
            if main_session is not None:
                report["ports"]["main"] = _probe_main_sms(main_session, args.init)
            if aux_session is not None:
                report["ports"]["aux"] = _probe_aux_status(aux_session)

        if not args.json:
            if "aux" in report["ports"]:
                aux = report["ports"]["aux"]
                _print_section(f"Interface {args.aux_intf}（副 AT 口：状态与射频采集）")
                print(
                    f"  AT 握手     : {'OK' if aux['at_ok'] else 'FAIL'} ({aux['at_ms']}ms)\n"
                    f"  模组型号    : {aux['manufacturer']} {aux['model']} | 固件: {aux['firmware']}\n"
                    f"  IMEI / IMSI : {aux['imei']} / {aux['imsi']}\n"
                    f"  SIM / ICCID : {aux['sim_status']} / {aux['iccid']}\n"
                    f"  模组温度    : {aux['temp_c']} °C ({aux['temp_sensors']})\n"
                    f"  运营商/制式 : {aux['operator']} / {aux['network_type']} | VoLTE IMS: {aux['ims']['registered']}\n"
                    f"  注册/CSQ    : CREG={aux['creg']['status']} CEREG={aux['cereg']['status']} | "
                    f"CSQ={aux['csq']['rssi_raw']} ({aux['csq']['rssi_dbm']} dBm)\n"
                    f"  ServingCell : {aux['serving_cell']}"
                )

            if "main" in report["ports"]:
                main_r = report["ports"]["main"]
                _print_section(f"Interface {args.main_intf}（主 AT 口：URC 配置与短信存量）")
                print(
                    f"  AT 握手     : {'OK' if main_r['at_ok'] else 'FAIL'} ({main_r['at_ms']}ms)\n"
                    f"  URC 端口    : {main_r['urcport_raw']}\n"
                    f"  短信存储区  : {main_r['cpms']}\n"
                    f"  AT+CMGL=4   : {'OK' if main_r['cmgl_ok'] else 'FAIL'}，当前存量 {main_r['cmgl_count']} 条"
                )
                for item in main_r["cmgl_entries"]:
                    print(
                        f"      - index={item['index']} stat={item['stat']} "
                        f"len={item['length']} pdu={item['pdu_preview']}"
                    )

        if args.watch_urc > 0:
            if not args.json:
                _print_section(f"实时监听 URC ({args.watch_urc:.0f}s，同时副口周期性轮询 CSQ 验证并发)")
            end_ts = time.monotonic() + args.watch_urc
            next_poll = time.monotonic() + 5.0
            while time.monotonic() < end_ts:
                if aux_session is not None and time.monotonic() >= next_poll:
                    csq_r = parse_csq(aux_session.execute("AT+CSQ", timeout=3.0).lines)
                    if not args.json:
                        print(f"  [POLL/aux] CSQ={csq_r['rssi_raw']} ({csq_r['rssi_dbm']} dBm)", flush=True)
                    next_poll = time.monotonic() + 5.0
                time.sleep(0.2)

        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print("\n✅ 底座通信验证完成！", flush=True)
        return 0

    except (UsbDisconnectedError, ModemDisconnectedError) as exc:
        print(f"ERROR: USB 设备断开或无法访问: {exc}", file=sys.stderr)
        return 4
    except (UsbChannelError, AtTimeoutError) as exc:
        print(f"ERROR: 通信异常: {exc}", file=sys.stderr)
        return 5
    finally:
        if main_session is not None:
            main_session.stop()
        if aux_session is not None:
            aux_session.stop()
        if usb_dev is not None:
            usb_dev.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
