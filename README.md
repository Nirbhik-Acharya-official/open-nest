<div align="center">

# OpenNest

**A voice assistant with a touchscreen you can watch and control.**

Ask for a page, search for a video, or pause a player while you read.<br>
Pumpy, the Codex pet on the screen, shows when OpenNest is listening, thinking, or replying.

[Quick start](#quick-start) · [Voice setup](docs/voice.md) · [Panel & MCP](docs/panel.md) · [Raspberry Pi lab](docs/raspberry-pi.md)

[![OpenNest hears a request, opens Wikipedia, switches to YouTube and Spotify, then returns to the article.](docs/media/demo.gif)](docs/media/voice-walkthrough.mp4?raw=true)

[**Watch with sound · 43s**](docs/media/voice-walkthrough.mp4?raw=true) &nbsp; · &nbsp; [English captions](docs/media/voice-walkthrough.vtt) &nbsp; · &nbsp; [**Touchscreen and pet demo · 22s**](docs/media/touch-and-pet.mp4?raw=true)

</div>

The preview shows highlights from the virtual 1024 × 600 panel. The full walkthrough uses synthetic requests fed through Vosk, real searches, and OpenNest’s spoken replies. The second recording is silent and shows all five touch targets, the muted tone test, and the companion pet’s animations.

## Quick start

Use macOS or Linux with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11 or newer. You can try the panel without a microphone, a Raspberry Pi, or an API key.

```sh
git clone https://github.com/Nirbhik-Acharya-official/open-nest.git OpenNest
cd OpenNest
uv sync --locked
uv run --locked playwright install chromium
uv run --locked python -m pi_bench.obscura
uv run --locked opennest-panel --show-companion
```

In **Voice controls**, type `Search Wikipedia for Raspberry Pi` and choose **Run**. Select **YouTube**, enter a topic in the top bar, then select **Web** to go back to your article. **Close all** stops playback, clears the three sessions, and brings back the test controls.

The panel opens in a dedicated window and is also available at [127.0.0.1:8765](http://127.0.0.1:8765/). Close the window to stop it. On Linux, see the [browser setup notes](docs/panel.md#browser-setup) if Chromium needs system libraries.

## Three apps, one screen

| Web | YouTube | Spotify |
| --- | --- | --- |
| [![Raspberry Pi article in the Obscura web tab](docs/media/web.png)](docs/media/web.png) | [![YouTube results for Claude Code in Chromium](docs/media/youtube.png)](docs/media/youtube.png) | [![Spotify science podcast results in Chromium](docs/media/spotify.png)](docs/media/spotify.png) |
| Read, tap links, scroll, and go back. | Search, start the first regular video, pause, and resume. | Search tracks and podcasts. Try a track in Spotify’s embedded player. |

[Obscura](https://github.com/h4ckf0r0day/obscura/releases/tag/v0.2.9) handles ordinary web pages. Chromium hosts the panel and handles YouTube, Spotify, local sites, and native media. The installer checks the release archive before installing it. If you skip that optional step, Chromium handles all three apps.

Switching to Web keeps audio playing. Switching between players pauses the previous one. A named pause leaves the page you’re reading on screen. Resuming brings the player forward. Websites can ask for verification or sign-in. Spotify may offer a preview, and full tracks are not guaranteed.

## Say “Open Nest”

[Set up the listener](docs/voice.md) to use a microphone. You can also type any of these in **Voice controls**. The built-in commands run locally without waiting for a language model.

| Say or type | What happens |
| --- | --- |
| “Search Wikipedia for Saturn” | Open the article or search results. |
| “Scroll down” or “Go back” | Navigate the current page. |
| “Search YouTube for telescope setup” | Show video results. |
| “Play the first video” | Try the first regular video in the results. |
| “Play a video about solar eclipses on YouTube” | Search and start playback in one request. |
| “Search Spotify for science podcasts” | Open Spotify results. |
| “Play [song] by [artist] on Spotify” | Try the top matching track. |
| “Pause YouTube” or “Resume Spotify” | Control that player by name. |
| “Back to the web” | Restore your web page. |

## The test panel

[![OpenNest home screen with companion pet, five touch targets, voice controls, and the speaker test](docs/media/panel.png)](docs/media/panel.png)

Tap Pumpy to wave or choose **Play demo** to see all nine states. **Companion settings** imports a compatible pet ZIP. The speaker controls affect the test tone only. Media and voice use the host’s audio output.

## Build and verify

```sh
uv run --locked pytest -q
uv run --locked ruff check pi_bench opennest/opennest tests
uv build
```

The browser tests use local pages and silent media. A passing software review checks the display layout, simulated touch events, and audio completion. Physical microphone pickup, speaker output, and touchscreen accuracy still need a device check.

- [Voice and privacy](docs/voice.md) covers microphone input, local replies, Ollama, OpenRouter, and what leaves the machine.
- [Panel and MCP guide](docs/panel.md) covers the browser, pet packages, and agent tools.
- [Raspberry Pi guide](docs/raspberry-pi.md) covers native kiosk mode and the optional Pi 5 emulator.
- [Development and testing](CONTRIBUTING.md) covers the code layout, checks, and release hygiene.
