#!/usr/bin/env python3
"""mphone - สั่งงานมือถือ Android หลายเครื่องพร้อมกันด้วยคำสั่งเดียว (ผ่าน ADB)

ใช้สำหรับงานทดสอบแอป, ดูแลเครื่องในองค์กร/ห้องแล็บ, ติดตั้งแอปหรือตั้งค่าเครื่องจำนวนมาก

ตัวอย่าง:
    python3 mphone.py devices
    python3 mphone.py shell "getprop ro.product.model"
    python3 mphone.py install app-debug.apk
    python3 mphone.py screenshot --out shots/
    python3 mphone.py -s SERIAL1,SERIAL2 tap 540 1200
    python3 mphone.py --group lab1 reboot
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

ADB = os.environ.get("ADB", "adb")
GROUPS_FILE = Path(os.environ.get("MPHONE_GROUPS", Path(__file__).with_name("groups.json")))

GREEN, RED, CYAN, DIM, RESET = "\033[32m", "\033[31m", "\033[36m", "\033[2m", "\033[0m"
if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
    GREEN = RED = CYAN = DIM = RESET = ""


@dataclass
class Result:
    serial: str
    ok: bool
    output: str
    seconds: float


# --------------------------------------------------------------------------- adb helpers

def run_adb(args: list[str], serial: str | None = None, timeout: float = 60) -> subprocess.CompletedProcess:
    cmd = [ADB] + (["-s", serial] if serial else []) + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def list_devices() -> list[dict]:
    """คืนรายการเครื่องที่เชื่อมต่ออยู่ พร้อมสถานะและรุ่น"""
    proc = run_adb(["devices", "-l"])
    devices = []
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        info = {"serial": parts[0], "state": parts[1]}
        for p in parts[2:]:
            if ":" in p:
                k, v = p.split(":", 1)
                info[k] = v
        devices.append(info)
    return devices


def load_groups() -> dict[str, list[str]]:
    if GROUPS_FILE.exists():
        return json.loads(GROUPS_FILE.read_text(encoding="utf-8"))
    return {}


def resolve_targets(serials: str | None, group: str | None) -> list[str]:
    if serials:
        return [s.strip() for s in serials.split(",") if s.strip()]
    if group:
        groups = load_groups()
        if group not in groups:
            sys.exit(f"{RED}ไม่พบกลุ่ม '{group}' ใน {GROUPS_FILE}{RESET}")
        return groups[group]
    online = [d["serial"] for d in list_devices() if d["state"] == "device"]
    if not online:
        sys.exit(f"{RED}ไม่พบเครื่องที่พร้อมใช้งาน (ลอง 'adb devices' และเปิด USB debugging){RESET}")
    return online


def fan_out(targets: list[str], adb_args_for, workers: int, timeout: float) -> list[Result]:
    """รันคำสั่ง adb กับทุกเครื่องพร้อมกัน แล้วแสดงผลทีละเครื่องเมื่อเสร็จ"""

    def job(serial: str) -> Result:
        start = time.monotonic()
        try:
            args = adb_args_for(serial)
            proc = run_adb(args, serial=serial, timeout=timeout)
            out = (proc.stdout + proc.stderr).strip()
            ok = proc.returncode == 0 and "error" not in out.lower()[:200]
        except subprocess.TimeoutExpired:
            ok, out = False, f"หมดเวลา ({timeout:.0f}s)"
        except Exception as exc:  # noqa: BLE001
            ok, out = False, str(exc)
        return Result(serial, ok, out, time.monotonic() - start)

    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets)))) as pool:
        futures = {pool.submit(job, s): s for s in targets}
        for fut in as_completed(futures):
            r = fut.result()
            results.append(r)
            mark = f"{GREEN}✔{RESET}" if r.ok else f"{RED}✘{RESET}"
            print(f"{mark} {CYAN}{r.serial}{RESET} {DIM}({r.seconds:.1f}s){RESET}")
            if r.output:
                for line in r.output.splitlines():
                    print(f"    {line}")
    ok = sum(r.ok for r in results)
    color = GREEN if ok == len(results) else RED
    print(f"\n{color}สำเร็จ {ok}/{len(results)} เครื่อง{RESET}")
    return results


# --------------------------------------------------------------------------- commands

def cmd_devices(_args) -> int:
    devs = list_devices()
    if not devs:
        print("ไม่พบเครื่อง")
        return 1
    print(f"{'SERIAL':<24}{'STATE':<14}{'MODEL'}")
    for d in devs:
        print(f"{d['serial']:<24}{d['state']:<14}{d.get('model', '-')}")
    return 0


def cmd_groups(args) -> int:
    groups = load_groups()
    if args.action == "list":
        if not groups:
            print(f"ยังไม่มีกลุ่ม (ไฟล์: {GROUPS_FILE})")
        for name, members in groups.items():
            print(f"{CYAN}{name}{RESET}: {', '.join(members)}")
        return 0
    if args.action == "set":
        if not args.name or not args.members:
            sys.exit("ใช้: groups set <ชื่อกลุ่ม> SERIAL1,SERIAL2,...")
        groups[args.name] = [s.strip() for s in args.members.split(",") if s.strip()]
    elif args.action == "rm":
        groups.pop(args.name, None)
    GROUPS_FILE.write_text(json.dumps(groups, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"บันทึกแล้ว: {GROUPS_FILE}")
    return 0


def _all_ok(results: list[Result]) -> int:
    return 0 if all(r.ok for r in results) else 1


def cmd_shell(args, targets) -> int:
    command = " ".join(args.command)
    return _all_ok(fan_out(targets, lambda s: ["shell", command], args.workers, args.timeout))


def cmd_install(args, targets) -> int:
    apk = Path(args.apk)
    if not apk.is_file():
        sys.exit(f"{RED}ไม่พบไฟล์ {apk}{RESET}")
    flags = ["-r"] + (["-g"] if args.grant else [])
    return _all_ok(fan_out(targets, lambda s: ["install", *flags, str(apk)], args.workers, max(args.timeout, 300)))


def cmd_uninstall(args, targets) -> int:
    return _all_ok(fan_out(targets, lambda s: ["uninstall", args.package], args.workers, args.timeout))


def cmd_push(args, targets) -> int:
    return _all_ok(fan_out(targets, lambda s: ["push", args.local, args.remote], args.workers, max(args.timeout, 300)))


def cmd_pull(args, targets) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    def per_device(serial):
        dest = out / serial.replace(":", "_")
        dest.mkdir(exist_ok=True)
        return ["pull", args.remote, str(dest)]

    return _all_ok(fan_out(targets, per_device, args.workers, max(args.timeout, 300)))


def cmd_screenshot(args, targets) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    results = []

    def shot(serial):
        start = time.monotonic()
        try:
            proc = subprocess.run([ADB, "-s", serial, "exec-out", "screencap", "-p"],
                                  capture_output=True, timeout=args.timeout)
            ok = proc.returncode == 0 and proc.stdout.startswith(b"\x89PNG")
            if ok:
                path = out / f"{serial.replace(':', '_')}-{stamp}.png"
                path.write_bytes(proc.stdout)
                msg = str(path)
            else:
                msg = proc.stderr.decode(errors="replace").strip() or "จับภาพไม่สำเร็จ"
        except subprocess.TimeoutExpired:
            ok, msg = False, "หมดเวลา"
        return Result(serial, ok, msg, time.monotonic() - start)

    with ThreadPoolExecutor(max_workers=max(1, min(args.workers, len(targets)))) as pool:
        for r in pool.map(shot, targets):
            results.append(r)
            mark = f"{GREEN}✔{RESET}" if r.ok else f"{RED}✘{RESET}"
            print(f"{mark} {CYAN}{r.serial}{RESET} {r.output}")
    return _all_ok(results)


def _input(*parts):
    return lambda s: ["shell", "input", *map(str, parts)]


def cmd_tap(args, targets) -> int:
    return _all_ok(fan_out(targets, _input("tap", args.x, args.y), args.workers, args.timeout))


def cmd_swipe(args, targets) -> int:
    return _all_ok(fan_out(targets, _input("swipe", args.x1, args.y1, args.x2, args.y2, args.ms),
                           args.workers, args.timeout))


def cmd_text(args, targets) -> int:
    # input text ไม่รองรับช่องว่างโดยตรง ต้องแทนด้วย %s
    escaped = shlex.quote(args.text.replace(" ", "%s"))
    return _all_ok(fan_out(targets, lambda s: ["shell", f"input text {escaped}"], args.workers, args.timeout))


KEYS = {"home": 3, "back": 4, "power": 26, "menu": 82, "enter": 66,
        "volup": 24, "voldown": 25, "recent": 187, "wakeup": 224, "sleep": 223}


def cmd_key(args, targets) -> int:
    code = KEYS.get(args.key.lower(), args.key)
    return _all_ok(fan_out(targets, _input("keyevent", code), args.workers, args.timeout))


def cmd_launch(args, targets) -> int:
    return _all_ok(fan_out(
        targets,
        lambda s: ["shell", "monkey", "-p", args.package, "-c", "android.intent.category.LAUNCHER", "1"],
        args.workers, args.timeout))


def cmd_stop(args, targets) -> int:
    return _all_ok(fan_out(targets, lambda s: ["shell", "am", "force-stop", args.package], args.workers, args.timeout))


def cmd_reboot(args, targets) -> int:
    return _all_ok(fan_out(targets, lambda s: ["reboot"], args.workers, args.timeout))


def cmd_info(args, targets) -> int:
    script = ("echo model=$(getprop ro.product.model); "
              "echo android=$(getprop ro.build.version.release); "
              "dumpsys battery | grep -E 'level|status' | tr -s ' '; "
              "df -h /data | tail -1 | awk '{print \"storage_free=\"$4}'")
    return _all_ok(fan_out(targets, lambda s: ["shell", script], args.workers, args.timeout))


def cmd_script(args, targets) -> int:
    """รันไฟล์ที่มีคำสั่ง mphone ทีละบรรทัด (# = คอมเมนต์, 'sleep N' = รอ N วินาที)"""
    lines = Path(args.file).read_text(encoding="utf-8").splitlines()
    parser = build_parser()
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        print(f"\n{CYAN}[{n}] {line}{RESET}")
        if line.startswith("sleep "):
            time.sleep(float(line.split()[1]))
            continue
        sub = parser.parse_args(shlex.split(line))
        if sub.cmd in ("devices", "groups", "script"):
            print("ข้ามคำสั่งนี้ในสคริปต์")
            continue
        sub.workers, sub.timeout = args.workers, args.timeout
        if DEVICE_COMMANDS[sub.cmd](sub, targets) != 0 and args.stop_on_error:
            print(f"{RED}หยุดเพราะมีเครื่องที่ล้มเหลว{RESET}")
            return 1
    return 0


DEVICE_COMMANDS = {
    "shell": cmd_shell, "install": cmd_install, "uninstall": cmd_uninstall,
    "push": cmd_push, "pull": cmd_pull, "screenshot": cmd_screenshot,
    "tap": cmd_tap, "swipe": cmd_swipe, "text": cmd_text, "key": cmd_key,
    "launch": cmd_launch, "stop": cmd_stop, "reboot": cmd_reboot,
    "info": cmd_info, "script": cmd_script,
}


# --------------------------------------------------------------------------- cli

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mphone", description="สั่งงานมือถือ Android หลายเครื่องพร้อมกันผ่าน ADB")
    p.add_argument("-s", "--serials", help="ระบุเครื่อง คั่นด้วยจุลภาค (ค่าเริ่มต้น: ทุกเครื่องที่ออนไลน์)")
    p.add_argument("-g", "--group", help="ใช้กลุ่มเครื่องจาก groups.json")
    p.add_argument("-w", "--workers", type=int, default=16, help="จำนวนเครื่องที่สั่งพร้อมกันสูงสุด (16)")
    p.add_argument("-t", "--timeout", type=float, default=60, help="เวลารอต่อเครื่อง วินาที (60)")
    sp = p.add_subparsers(dest="cmd", required=True)

    sp.add_parser("devices", help="แสดงรายการเครื่อง")
    g = sp.add_parser("groups", help="จัดการกลุ่มเครื่อง")
    g.add_argument("action", choices=["list", "set", "rm"])
    g.add_argument("name", nargs="?")
    g.add_argument("members", nargs="?")

    s = sp.add_parser("shell", help="รันคำสั่ง shell บนทุกเครื่อง")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s = sp.add_parser("install", help="ติดตั้ง APK")
    s.add_argument("apk")
    s.add_argument("--grant", action="store_true", help="อนุญาต permission ทั้งหมดตอนติดตั้ง")
    sp.add_parser("uninstall", help="ถอนการติดตั้งแอป").add_argument("package")
    s = sp.add_parser("push", help="ส่งไฟล์ไปเครื่อง")
    s.add_argument("local")
    s.add_argument("remote")
    s = sp.add_parser("pull", help="ดึงไฟล์จากเครื่อง (แยกโฟลเดอร์ตาม serial)")
    s.add_argument("remote")
    s.add_argument("--out", default="pulled")
    sp.add_parser("screenshot", help="จับภาพหน้าจอ").add_argument("--out", default="screenshots")
    s = sp.add_parser("tap", help="แตะหน้าจอที่พิกัด x y")
    s.add_argument("x", type=int)
    s.add_argument("y", type=int)
    s = sp.add_parser("swipe", help="ปัดหน้าจอ")
    for a in ("x1", "y1", "x2", "y2"):
        s.add_argument(a, type=int)
    s.add_argument("ms", type=int, nargs="?", default=300)
    sp.add_parser("text", help="พิมพ์ข้อความ").add_argument("text")
    sp.add_parser("key", help=f"กดปุ่ม ({', '.join(KEYS)} หรือ keycode)").add_argument("key")
    sp.add_parser("launch", help="เปิดแอปตามชื่อแพ็กเกจ").add_argument("package")
    sp.add_parser("stop", help="ปิดแอป (force-stop)").add_argument("package")
    sp.add_parser("reboot", help="รีสตาร์ทเครื่อง")
    sp.add_parser("info", help="ดูรุ่น, เวอร์ชัน Android, แบตเตอรี่, พื้นที่ว่าง")
    s = sp.add_parser("script", help="รันชุดคำสั่งจากไฟล์บนทุกเครื่อง")
    s.add_argument("file")
    s.add_argument("--stop-on-error", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if shutil.which(ADB) is None:
        sys.exit(f"{RED}ไม่พบ adb — ติดตั้ง Android Platform Tools แล้วเพิ่มลง PATH หรือกำหนด ADB=/path/to/adb{RESET}")
    if args.cmd == "devices":
        return cmd_devices(args)
    if args.cmd == "groups":
        return cmd_groups(args)
    targets = resolve_targets(args.serials, args.group)
    print(f"{DIM}เป้าหมาย {len(targets)} เครื่อง: {', '.join(targets)}{RESET}\n")
    return DEVICE_COMMANDS[args.cmd](args, targets)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
