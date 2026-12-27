# Panel and agent controls

[Home](../README.md) · [Voice setup](voice.md) · [Raspberry Pi](raspberry-pi.md)

OpenNest shows the same browsing session to the touch user, the voice assistant, and an MCP client. A tap on the panel changes the page the agent sees. The most recent click is marked on screen.

## Browser setup

Run these from the checkout. Chromium is required for the panel. Obscura is optional for general browsing.

```sh
uv sync --locked
uv run --locked playwright install chromium
uv run --locked python -m pi_bench.obscura
uv run --locked opennest-panel --show-companion
```

On a supported Linux desktop that needs system libraries, use `uv run --locked playwright install --with-deps chromium`. If you already have Chromium, you can skip its download and pass `--chromium /usr/bin/chromium` when starting the panel. See [Pi setup](raspberry-pi.md) for kiosk mode.

The optional installer checks the SHA-256 digest of the [Obscura v0.2.9](https://github.com/h4ckf0r0day/obscura/releases/tag/v0.2.9) render build for macOS or Linux on ARM64 or x86-64. It installs the browser and worker together in `~/.local/share/opennest/obscura/`. Use `--archive /path/to/obscura.tar.gz` on the installer for an offline install. Restart the panel after installing it.

The panel checks the install directory and then your `PATH`. Use `--obscura /path/to/obscura` to select a build or `--no-obscura` to force Chromium. If Obscura is missing or navigation fails, Web can fall back to Chromium. For an incomplete page, tap the **Obscura** label to reopen its address in Chromium. This reload discards unsaved edits on that page.

## Move between apps

| Action | Result |
| --- | --- |
| Choose **Web**, **YouTube**, or **Spotify** | Open that app or return to its previous page. |
| Enter an address or topic in the top bar | Open the URL or search in the selected app. Web search uses Google. |
| Tap the current tab again | Focus the address field. |
| Tap the page, swipe vertically, or use a wheel | Click or scroll on the remote page. |
| Select the back arrow | Web reloads an earlier address from a history of up to 32 entries. Media apps use Chromium history. |
| Select **Close all** | Stop playback, close all three sessions and return to the test panel. |

Switch to Web to read while audio continues. Switching to the other media app pauses the prior player. Type **Pause YouTube** under **Voice controls** to pause without leaving your article. **Resume YouTube** brings the player forward. Typed commands use the built-in commands and show their reply on screen. Start the [voice listener](voice.md) for spoken interaction.

YouTube and Spotify handle access, advertisements, sign-in and availability. Spotify uses its embedded player for track requests. Some results are previews. Searches can lead to a consent or verification screen. Use the site's controls or try **Search Wikipedia for Mars** to check Web independently.

## Display, touch and sound

| Option | Size or behavior |
| --- | --- |
| `--panel original` | 1024 × 600, the default |
| `--panel display-2` | 1280 × 720 |
| `--panel portrait` | 720 × 1280 |
| `--native` | Kiosk window on a desktop session |
| `--headless` | Background panel with a loopback URL for viewing |
| `--port` and `--debug-port` | HTTP and Chromium control ports, defaulting to 8765 and 9223 |

Tap the four corners and the center. The counter should reach **5 / 5**. If a software review reports the wrong size, give the window enough space for the selected resolution and the surrounding controls.

The test tone starts muted. Use **Unmute speaker** and **Play test tone** for an audible check. Browser completion confirms that the audio finished playing in software. Listen at the device to check the speaker itself. Media audio follows the player and host volume. When viewing the panel from a second window, audio still comes from the machine running OpenNest.

## Companion

Use `--show-companion` for Pumpy (the bundled Codex pet). Tap the pet to wave, or choose **Play demo** to cycle through nine states. A voice turn can show **Listening**, **Thinking**, **Using a tool**, **Replying**, **Done**, or **Couldn’t finish**. Direct commands can pass through some of these very quickly.

Open **Companion settings** to preview and import a compatible pet. Start with a particular ZIP by running the following command.

```sh
uv run --locked opennest-panel --companion-package /path/to/pet.zip
```

The package needs a `pet.json` manifest and one transparent `spritesheet.webp` or `spritesheet.png`. See [Pumpy's manifest](../pi_bench/web/assets/sample-pet/pet.json). Each cell is 192 × 208 pixels. Version 1 uses eight columns and nine rows. Version 2 uses eleven rows and `"spriteVersionNumber": 2`. Keep unused cells transparent and the ZIP under 8 MiB. Imported pets are saved in the panel browser’s local storage. A startup ZIP takes priority.

<details>
<summary>Optional local pet generation on Apple silicon</summary>

Generation needs a separate model host with enough memory for the image and review models. Generate on a Mac and transfer the exported ZIP to the Pi. With [Ollama](https://ollama.com/) running, install the tools and download the [image weights](https://huggingface.co/Runpod/FLUX.2-klein-4B-mflux-4bit) outside the checkout.

```sh
uv tool install --python 3.12 'mflux==0.25.0'
ollama pull qwen3.5:2b
uvx --from 'huggingface-hub[hf-xet]' hf download Runpod/FLUX.2-klein-4B-mflux-4bit --local-dir "$HOME/pet-model"
uv run --locked opennest-panel --show-companion --companion-model "$HOME/pet-model"
```

Choose **Generate a pet**, describe it or supply a reference you can use, and choose a look to build the sheet. This optional workflow is independent of browsing, voice and ZIP import.

</details>

## Connect an MCP client

Start the panel first. Replace the two absolute paths in this stdio configuration. Use `command -v uv` to find the first path and `pwd` at the root of the checkout for the second.

```json
{
  "mcpServers": {
    "opennest": {
      "command": "/absolute/path/to/uv",
      "args": ["--directory", "/absolute/path/to/OpenNest", "run", "--locked", "python", "-m", "pi_bench.mcp_server"],
      "env": {"PI_BENCH_PORT": "8765", "PI_BENCH_DEBUG_PORT": "9223"}
    }
  }
}
```

Match both ports to the panel. Ask the agent to **run the bench review and show the touchscreen** while the home screen is visible.

| Tool | Purpose |
| --- | --- |
| `bench_status` | Read display geometry, touch counts, audio state, and the host hardware report. |
| `run_review` | Check the selected resolution, simulate five touches, and check tone completion. |
| `view_screen`, `tap_screen` | Capture the panel or tap at CSS pixel coordinates. The mute control stays local. |
| `play_speaker_test`, `listen_to_test_tone` | Play with the current mute setting or get the source WAV. |
| `shared_browser` | Operate the same web and media sessions as the touchscreen. |
| `pi5_vm_status`, `pi5_boot_log` | Read the optional lab guest's status and recent serial log. |

For a browser task, use `search` with an `app` and `query`, or `open` with a URL. Use `inspect` for text and targets or `view` for a frame. Send `click` with the returned viewport coordinates. Other actions include `scroll`, `back`, `switch`, `reopen`, `play`, `pause`, `youtube_play`, `spotify_play`, and `close`.

## Local access

The panel and Chromium control ports bind to loopback. Keep them local. A process that can reach these interfaces can drive the panel. Use a dedicated panel profile, especially when sharing screenshots or connecting an agent. The default profile is `~/.local/state/pi-test-bench/chromium`. Use a separate `--profile` directory and a different pair of ports for a second instance.
