# Working on OpenNest

Start with the [quick start](README.md#quick-start). A local checkout, uv and Chromium are enough for the core checks.

## Where to make changes

| Area | Entry points |
| --- | --- |
| Voice input, wake detection and interruption | [listen.py](opennest/opennest/listen.py), [runtime.py](opennest/opennest/runtime.py) |
| Direct commands, tools and speech | [browser.py](opennest/opennest/browser.py), [spotify.py](opennest/opennest/spotify.py), [speech.py](opennest/opennest/speech.py) |
| Panel server and agent interface | [bench.py](pi_bench/bench.py), [mcp_server.py](pi_bench/mcp_server.py) |
| Browser routing, frames and media | [browser_routes.py](pi_bench/browser_routes.py), [shared_browser.py](pi_bench/shared_browser.py), [browser_frames.py](pi_bench/browser_frames.py), [media.py](pi_bench/media.py) |
| Touch UI and companion | [web](pi_bench/web), [companion.py](pi_bench/companion.py) |
| Pi guest and boot tests | [vm.py](pi_bench/vm.py), [Pi guide](docs/raspberry-pi.md) |

## Verify a change

Run these checks from the repository root. Node is only needed for the JavaScript syntax check.

```sh
uv sync --locked
uv run --locked playwright install chromium
uv run --locked ruff check pi_bench opennest/opennest tests
uv run --locked pytest -q
for file in pi_bench/web/*.js
do
  node --check "$file" || exit 1
done
uv build
git diff --check
```

- Set `PI_BENCH_CHROMIUM` to an absolute Chromium path to use a system installation in the browser tests.
- Set `OPENNEST_TEST_CODEX_PET` to a local pet ZIP to include the optional import test. Keep personal packages outside the checkout.
- Use `uv sync --locked --all-extras` to check optional voice dependencies. A Vosk model is needed for actual audio recognition.
- If you maintain a local Graphify map, run `graphify update .` after code changes. Keep `graphify-out/` local.

## Before publishing

1. Build from a clean checkout and try the installed commands outside the source directory. Include a regression test for a fix.
2. Check the home screen, all five touch targets, and the muted tone. Test Web, YouTube, Spotify, named pause and resume, and **Close all**. Document any account or hardware limitations.
3. Review the staged files. Exclude browser profiles, API keys, microphone recordings, personal pet packages, downloaded models, guest credentials, machine images, and generated reports.
4. Check the README links and captions. Capture examples in an isolated profile without personal account data. Keep recorded media free of third-party soundtracks.
