# Raspberry Pi

[Home](../README.md) · [Panel controls](panel.md) · [Voice setup](voice.md)

The target is a Raspberry Pi 5 with 2 GB of RAM and a 1024 × 600 touch display. The panel also runs on a laptop. The optional OS lab boots a separate 64-bit Pi guest under QEMU.

## Try the text demo

From a source checkout with Python 3.11 or newer, the following command exercises wake detection, a registered tool, and a reply using a text fixture. It needs only the Python standard library.

```sh
PYTHONPATH=opennest python3 -m opennest "Open Nest, bench status"
```

Expect **Open Nest is running on the test bench.** This fixture tests the assistant loop. Use the [MCP review](panel.md#connect-an-mcp-client) to check the actual panel.

## Run the physical panel

Start from a Raspberry Pi OS desktop with [uv](https://docs.astral.sh/uv/getting-started/installation/) installed. From the checkout, install the system browser and audio utilities, then start OpenNest in kiosk mode.

```sh
sudo apt update
sudo apt install chromium alsa-utils espeak-ng
uv sync --locked
uv run --locked python -m pi_bench.obscura
uv run --locked opennest-panel --native --chromium /usr/bin/chromium --show-companion
```

The Obscura installer is optional. On a machine without a desktop, use `--headless` in place of `--native`. You can then use MCP locally or view the loopback URL through a trusted SSH tunnel. Audio still plays on the Pi.

1. Confirm the display resolution and orientation in the desktop settings.
2. Tap the four corners and center. All five should register.
3. Unmute the test tone, play it, and check the physical speaker. Check media volume separately.
4. Follow [the listener guide](voice.md) in a second terminal. Test the wake phrase with the display idle and again with a video playing.

Run larger models on an appropriately sized machine. The basic browser commands and local eSpeak replies do not require Ollama.

## Optional Pi 5 emulator

The lab pins an experimental [BCM2712 machine](https://github.com/swva-technologies/rpi5_machine/tree/7128b0247c898aaf70dd620419165af45b63d78a) and checks the SHA-256 digest of a [Raspberry Pi OS Lite ARM64](https://www.raspberrypi.com/software/operating-systems/) archive before provisioning it. See [vm.py](../pi_bench/vm.py) for the build revision and image details. Allow room for the emulator build and a sparse 16 GiB disk. Run from a source checkout.

### Build and boot on macOS

Install the Xcode command line tools and Homebrew first.

```sh
brew install mtools bash coreutils ninja meson pkgconf dtc glib pixman libslirp
uv run --locked python -m pi_bench.vm build
uv run --locked python -m pi_bench.vm prepare
uv run --locked python -m pi_bench.vm start
```

The first boot can take several minutes. Watch `.pi-vm/pi5-console.log` for cloud-init and the SSH service. The guest uses four emulated cores and 2 GiB of RAM. SSH listens on the host at `127.0.0.1:2225`. If the first status check times out during boot, retry after SSH starts.

```sh
uv run --locked python -m pi_bench.vm status
uv run --locked python -m pi_bench.vm deploy
uv run --locked python -m pi_bench.vm ssh 'cd ~/pi-test-bench && PYTHONPATH=opennest python3 -m opennest "Open Nest, bench status"'
```

The guest’s `pi-lab` user has passwordless sudo. Keep the SSH key, disk, logs, and provisioning files in the ignored `.pi-vm/` directory private. The deploy command copies the application source, tests and project metadata. Run it again to update the guest after editing the code.

The pinned OS image can report a recoverable cloud-init warning about `cc_netplan_nm_patch`. Check `cloud-init status --long` and `systemctl --failed` in the guest if setup looks incomplete. In the tested image, SSH and networking worked with that warning. A first boot can also take longer while the guest provisions swap.

### Exercise the guest browser

Open a shell with `uv run --locked python -m pi_bench.vm ssh`. Inside the guest, install Chromium and uv. A small tools environment keeps uv separate from the project environment.

```sh
sudo apt update
sudo apt install --no-install-recommends chromium fonts-liberation python3-venv alsa-utils espeak-ng
python3 -m venv ~/uv-tools
~/uv-tools/bin/pip install uv
cd ~/pi-test-bench
~/uv-tools/bin/uv sync --locked --extra voice
export PI_BENCH_VM_GUEST=1
.venv/bin/opennest-panel --headless --chromium /usr/bin/chromium --show-companion
```

In each guest shell that runs a listener or MCP server, use `export PI_BENCH_VM_GUEST=1` as well. This allows extra time for the emulated browser. For an MCP review, run `cd ~/pi-test-bench` and start `.venv/bin/python -m pi_bench.mcp_server`. The guest has its own loopback interface.

To run the panel as a guest service instead, stop the foreground panel and use `uv run --locked python -m pi_bench.vm enable-panel` on the host. This enables a headless service on future guest boots. Disable it inside the guest with `sudo systemctl disable --now pi5-test-panel.service`.

### Shut down or check devices

Run the following on the host. Wait for **Power down** in the console log before copying or changing a disk image.

```sh
uv run --locked python -m pi_bench.vm stop
uv run --locked python -m pi_bench.vm test-emulator
```

The device suite checks the peripherals implemented by the emulator. The boot model substitutes for the Pi firmware and covers only part of the physical hardware. Check touch accuracy, GPIO, microphone pickup, audio quality, and playback performance on a real board.

For boot experiments, make a copy of the stopped disk, modify the copy and pass `start --image /path/to/test.img`. Use `--append` for temporary Linux kernel arguments. The launcher writes errors to `.pi-vm/pi5-launch.log`.
