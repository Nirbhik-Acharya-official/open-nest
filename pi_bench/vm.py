"""Run the official ARM64 Raspberry Pi OS image in the local QEMU lab."""
import argparse
import hashlib
import lzma
import os
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".pi-vm"
IMAGE_URL = (
    "https://downloads.raspberrypi.com/raspios_lite_arm64/images/"
    "raspios_lite_arm64-2026-12-22/2026-12-22-raspios-trixie-arm64-lite.img.xz"
)
IMAGE_SHA256 = "3b8aa46f9bbac4bbcf38aeda827e2856c610b293deb283e71a9ed07bcaf592dc"
PI5_SSH_PORT = 2225
GUEST = "pi-lab@127.0.0.1"
PI5_FORK = STATE / "rpi5-machine"
PI5_COMMIT = "7128b0247c898aaf70dd620419165af45b63d78a"
GUEST_STATUS = (
    '. /etc/os-release && printf "%s\\n" "$PRETTY_NAME"; '
    "cat /etc/rpi-issue; uname -rm; "
    'printf "Board: "; tr -d "\\000" </proc/device-tree/model; printf "\\n"; '
    "grep '^Revision' /proc/cpuinfo; printf 'Page size (bytes): '; getconf PAGESIZE; free -m"
)
PANEL_SERVICE = """[Unit]
Description=Pi 5 test panel

[Service]
User=pi-lab
WorkingDirectory=/home/pi-lab/pi-test-bench
RuntimeDirectory=pi5-test-panel
Environment=PI_BENCH_VM_GUEST=1
ExecStart=/home/pi-lab/pi-test-bench/.venv/bin/python -m pi_bench.bench --headless --chromium /usr/bin/chromium --profile /run/pi5-test-panel/chromium
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""


def run(*args):
    subprocess.run(args, check=True)


def boot_partition(image):
    with image.open("rb") as source:
        mbr = source.read(512)
    if len(mbr) != 512 or mbr[-2:] != b"\x55\xaa":
        raise SystemExit("The OS image does not contain the expected MBR boot partition.")
    boot_sector = struct.unpack_from("<I", mbr, 446 + 8)[0]
    if not boot_sector:
        raise SystemExit("The OS image has no boot partition.")
    return f"{image}@@{512 * boot_sector}"


def prepare():
    STATE.mkdir(mode=0o700, exist_ok=True)
    archive = STATE / "raspios.img.xz"
    image = STATE / "pi5.img"
    if image.exists():
        print(f"Pi 5 lab image already exists at {image}")
        return
    if not archive.exists():
        partial = archive.with_suffix(".xz.part")
        run("curl", "-fL", "--retry", "2", "-o", partial, IMAGE_URL)
        partial.replace(archive)
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != IMAGE_SHA256:
            raise SystemExit(f"Raspberry Pi OS checksum failed for {archive}")
    partial = image.with_suffix(".img.part")
    with lzma.open(archive, "rb") as source, partial.open("wb") as output:
        shutil.copyfileobj(source, output, length=1024 * 1024)
        output.truncate(16 * 1024**3)
    boot = boot_partition(partial)
    key = STATE / "id_ed25519"
    if not key.exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key)
    public_key = key.with_suffix(".pub").read_text().strip()
    user_data = STATE / "user-data"
    user_data.write_text(f"""#cloud-config
hostname: pi-os-lab
manage_etc_hosts: true
disable_root: true
ssh_pwauth: false
users:
  - name: pi-lab
    shell: /bin/bash
    groups: [sudo, audio, video]
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: true
    ssh_authorized_keys:
      - {public_key}
runcmd:
  # First boot can attach the swap file before udev creates its backing-file
  # link. Let the distro retain its swap policy and retry just this failure.
  - |
    if systemctl is-failed --quiet systemd-zram-setup@zram0.service; then
      udevadm trigger --action=change --settle --subsystem-match=block --sysname-match='loop*'
      systemctl restart dev-zram0.swap
    fi
  - [systemctl, enable, --now, ssh]
""")
    run("mcopy", "-o", "-i", boot, user_data, "::user-data")
    config = STATE / "pi5-config.txt"
    settings = subprocess.check_output(["mtype", "-i", boot, "::config.txt"], text=True)
    config.write_text(settings + "\n[pi5]\ndtparam=pciex1\n")
    run("mcopy", "-o", "-i", boot, config, "::config.txt")
    partial.replace(image)


def build_pi5(*, check=False):
    STATE.mkdir(mode=0o700, exist_ok=True)
    if not PI5_FORK.exists():
        run("git", "clone", "https://github.com/swva-technologies/rpi5_machine", PI5_FORK)
    run("git", "-C", PI5_FORK, "checkout", "--detach", PI5_COMMIT)
    run("git", "-C", PI5_FORK, "config", "submodule.qemu.url", "https://github.com/qemu/qemu.git")
    environment = os.environ.copy()
    if sys.platform == "darwin":
        brew_prefix = subprocess.check_output(["brew", "--prefix"], text=True).strip()
        gnu_bin = Path(brew_prefix) / "opt/coreutils/libexec/gnubin"
        environment["PATH"] = f"{gnu_bin}:{brew_prefix}/bin:{environment['PATH']}"
        dtc = Path(brew_prefix) / "opt/dtc"
        for variable, directory in (("CPATH", dtc / "include"), ("LIBRARY_PATH", dtc / "lib")):
            environment[variable] = os.pathsep.join(filter(None, (str(directory), environment.get(variable))))
    subprocess.run(["make", "-C", PI5_FORK, "setup"], check=True, env=environment)
    if sys.platform == "darwin":
        patch = ROOT / "patches/qemu-darwin-headless-qtest.patch"
        apply = ["git", "-C", PI5_FORK / "qemu", "apply"]
        applied = subprocess.run(
            [*apply, "--reverse", "--check", patch], capture_output=True, check=False,
        )
        if applied.returncode:
            run(*apply, patch)
        if check:
            environment["PI_BENCH_QTEST_MAIN_THREAD"] = "1"
    flags = "--enable-slirp --disable-gtk --disable-sdl --disable-cocoa --disable-pvg --disable-werror"
    target = "check-qtest" if check else "build"
    subprocess.run(["make", "-C", PI5_FORK, target, f"EXTRA_CONFIGURE_FLAGS={flags}"],
                   check=True, env=environment)


def start(args):
    boot = PI5_FORK / "scripts/rpi5-boot"
    if not (PI5_FORK / "build/qemu-system-aarch64").exists():
        raise SystemExit("Run python -m pi_bench.vm build first.")
    if not args.image.is_file():
        raise SystemExit("Run python -m pi_bench.vm prepare or supply a raw SD card image.")
    log = STATE / "pi5-console.log"
    serial = STATE / "pi5-serial.sock"
    monitor = STATE / "pi5-monitor.sock"
    boot_args = f"console=ttyAMA10,115200 {args.append}"
    command = [
        sys.executable, str(boot), "--graphics", "--append", boot_args, str(args.image.resolve()), "--",
        "-m", "2G", "-smp", "4", "-display", "none",
        "-monitor", f"unix:{monitor},server=on,wait=off",
        "-serial", f"unix:{serial},server=on,wait=off,logfile={log},logappend=on",
        "-device", "x3130-upstream,id=up,bus=pcie1.0",
        "-device", "xio3130-downstream,id=down,bus=up,chassis=8,slot=0",
        "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{PI5_SSH_PORT}-:22",
        "-device", "igb,netdev=net0,bus=down",
    ]
    environment = os.environ.copy()
    if sys.platform == "darwin":
        dtc = subprocess.check_output(["brew", "--prefix", "dtc"], text=True).strip()
        environment["DYLD_LIBRARY_PATH"] = os.pathsep.join(
            filter(None, (str(Path(dtc) / "lib"), environment.get("DYLD_LIBRARY_PATH")))
        )
    if args.foreground:
        subprocess.run(command, check=True, env=environment)
        return
    with (STATE / "pi5-launch.log").open("ab") as output:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            start_new_session=True, env=environment,
        )
        try:
            code = process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise SystemExit(f"Pi 5 launcher exited ({code}). See {STATE / 'pi5-launch.log'}.")
    print(f"Booting the Pi 5 model. Follow {log} for the guest console.")


def ssh_args():
    return [
        "-i", str(STATE / "id_ed25519"), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={STATE / 'known_hosts'}",
        "-o", "ConnectTimeout=15",
    ]


def stop():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as monitor:
        monitor.settimeout(3)
        try:
            monitor.connect(str(STATE / "pi5-monitor.sock"))
        except (FileNotFoundError, ConnectionRefusedError):
            raise SystemExit("The Pi 5 lab is not running.") from None
        monitor.recv(4096)
        monitor.sendall(b"system_powerdown\n")
        monitor.recv(4096)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("build", help="Build the experimental Pi 5 QEMU model")
    commands.add_parser("test-emulator", help="Build and run the full Pi 5 device test suite")
    commands.add_parser("prepare", help="Download, verify, and provision the OS image")
    boot = commands.add_parser("start", help="Boot a raw SD image on the Pi 5 model")
    boot.add_argument("--image", type=Path, default=STATE / "pi5.img")
    boot.add_argument("--append", default="", help="Additional Linux kernel arguments")
    boot.add_argument("--foreground", action="store_true", help="Wait for the emulator to exit")
    commands.add_parser("status", help="Read OS, kernel, architecture and memory from inside the guest")
    commands.add_parser("stop", help="Shut down the guest")
    shell = commands.add_parser("ssh", help="Open a shell or run a command in the guest")
    shell.add_argument("command", nargs=argparse.REMAINDER)
    commands.add_parser("deploy", help="Copy test-bench source into the guest")
    commands.add_parser("enable-panel", help="Start the guest panel and enable it on future boots")
    args = parser.parse_args()
    port = str(PI5_SSH_PORT)
    if args.action == "prepare":
        prepare()
    elif args.action == "start":
        start(args)
    elif args.action == "build":
        build_pi5()
    elif args.action == "test-emulator":
        build_pi5(check=True)
    elif args.action == "stop":
        stop()
    elif args.action == "deploy":
        run("ssh", *ssh_args(), "-p", port, GUEST, "mkdir -p pi-test-bench")
        run("scp", *ssh_args(), "-P", port, "-r",
            ROOT / "pi_bench", ROOT / "opennest", ROOT / "tests", ROOT / "pyproject.toml",
            ROOT / "uv.lock", ROOT / "README.md",
            f"{GUEST}:pi-test-bench/")
    elif args.action == "enable-panel":
        subprocess.run(
            ["ssh", *ssh_args(), "-p", port, GUEST,
             ("test -x /home/pi-lab/pi-test-bench/.venv/bin/python && test -x /usr/bin/chromium && "
             "sudo tee /etc/systemd/system/pi5-test-panel.service >/dev/null && "
             "sudo systemctl daemon-reload && sudo systemctl enable pi5-test-panel.service && "
             "sudo systemctl restart pi5-test-panel.service")],
            input=PANEL_SERVICE, text=True, check=True,
        )
    else:
        command = {
            "status": [GUEST_STATUS],
            "ssh": getattr(args, "command", []),
        }[args.action]
        run("ssh", *ssh_args(), "-p", port, GUEST, *command)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from None
