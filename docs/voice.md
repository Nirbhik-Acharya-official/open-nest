# Talk to OpenNest

[Home](../README.md) · [Panel controls](panel.md) · [Raspberry Pi](raspberry-pi.md)

OpenNest can control the three apps and speak replies without a language model or an API key. The microphone listener runs separately from the panel. Both run on the same computer.

## Start the panel

Complete the [quick start](../README.md#quick-start) first. Leave the panel running. Use a **second terminal** in the checkout for the rest of this guide. On macOS, allow microphone access for the terminal running the listener. On Raspberry Pi OS or Debian, install the audio tools first.

```sh
sudo apt install alsa-utils espeak-ng curl unzip
```

## Download the English recognizer

The small US English model comes from the [Vosk catalog](https://alphacephei.com/vosk/models). Download it once. Verify the ZIP before unpacking it.

```sh
curl -fLO https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
echo '30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498  vosk-model-small-en-us-0.15.zip' | shasum -a 256 -c - &&
  unzip -n vosk-model-small-en-us-0.15.zip
```

If your system has `sha256sum`, you can use `sha256sum -c -` in place of `shasum -a 256 -c -`. The `--model` option below takes the unpacked directory.

## Start listening

```sh
uv run --locked --extra voice opennest-listen \
  --model ./vosk-model-small-en-us-0.15 --browser-port 8765 --speak
```

1. Wait for **Mic active** on the panel. It means the listener is receiving microphone buffers. The app does not measure whether your voice is loud enough.
2. Say **“Open Nest”**. Look for Pumpy's listening pose. Finish your request within five seconds, or speak it in one phrase with the wake word.
3. Try **“Open Nest, search Wikipedia for Mars.”** You should see the page and hear a short reply. Say **“Hey Open Nest, scroll down.”**
4. Use **“Open Nest, pause YouTube”** for a player. **“Open Nest, stop”** interrupts an assistant turn. Press Ctrl+C in the listener terminal to turn off the microphone.

The small model uses a second decoder for the wake phrase. Commands are printed in the listener terminal so you can see what it understood. For a panel on a different port, change `--browser-port`. This also directs companion states to that panel. Use `--companion-port` to override the destination for states.

## Pick the reply voice

Add the relevant extra **before** `opennest-listen` and any voice options **after** it. Keep `--extra voice` and `--speak`.

| Voice | Extra | Listener options | Requirements |
| --- | --- | --- | --- |
| macOS system voice | None | `--tts say` | Built-in `say` and `afplay` |
| eSpeak NG | None | `--tts espeak` | `espeak-ng` and a WAV player |
| Piper | `--extra piper` | `--tts piper --voice /path/to/voice.onnx` | Local voice weights and matching `.onnx.json` next to them |
| Edge | `--extra edge` | `--tts edge --edge-voice en-US-AriaNeural` | Internet and `afplay`, `mpg123`, or `ffplay` |

The default `--tts auto` uses Piper when you supply a voice file. Otherwise it prefers Edge when installed with a compatible player, then the macOS system voice or eSpeak NG. **Edge sends reply text to an online service.** Choose a specific local voice to keep synthesis on the device. Omit `--speak` for text output.

For a local neural voice, download both `en_US-lessac-medium.onnx` and `en_US-lessac-medium.onnx.json` from the [Piper Lessac voice directory](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium) into a `models` folder in the checkout. Keep the filenames together. The first reply loads the voice. Subsequent turns reuse it, and fixed confirmations such as “Video paused” are cached in memory.

```sh
uv run --locked --extra voice --extra piper opennest-listen \
  --model ./vosk-model-small-en-us-0.15 --browser-port 8765 --speak \
  --tts piper --voice ./models/en_US-lessac-medium.onnx
```

## Optional conversation

The [built-in commands](../README.md#say-open-nest) take a direct path to the panel even when a language model is available. To handle other questions, add one of the following options to the listener.

- Use `--ollama qwen3.5:2b` with a running [Ollama](https://ollama.com/) server and a downloaded model. For example, run `ollama pull qwen3.5:2b` first. Choose a model that supports tools and fits your machine.
- Use `--openrouter` with `OPENROUTER_API_KEY` set in the listener's environment to use the [OpenRouter free route](https://openrouter.ai/openrouter/free). Keep the key out of commands, screenshots and Git. Provider availability and rate limits vary.

The model can request the local time, weather, and browser tools. Weather queries use Open-Meteo. OpenRouter can receive recognized command text and tool results, including page content. Only enable it with pages and data you are comfortable sharing.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| No microphone indicator | Match the panel's HTTP port. Check the listener terminal for a missing model, permission error, or disconnected device. The indicator expires after a few seconds without input buffers. |
| The wake phrase is missed | Say “Open Nest” close to the microphone in a quiet room. Use headphones during video playback. Check which input the OS selected. |
| Wrong microphone | On macOS, run `uv run --locked --extra voice python -m sounddevice` and pass `--device` with a device number or name. On Linux, use `arecord -l` and try `--device plughw:1,0`. |
| Replies are silent | Confirm `--speak` is present. Try a local voice. On Linux, `aplay -l` lists outputs for `--speaker-device`. The test tone's mute button only affects the tone. |
| Commands work in the panel but the listener just prints them | Include `--browser-port 8765` and use the port printed at startup. |

To check the recognizer with a recording, use a mono 16 kHz, signed 16-bit PCM WAV that includes the wake word. This example runs without the microphone, browser, or any external model.

```sh
uv run --locked --extra voice opennest-listen \
  --model ./vosk-model-small-en-us-0.15 --wav ./request.wav --realtime
```

## Privacy

Vosk processes microphone audio on the host. The panel receives state changes and an activity signal. These status messages contain no audio, device names, or transcripts. Browser actions carry their search terms or URLs to the selected websites. Spoken replies can include search terms. The terminal may retain recognized commands in its scrollback. For a local-only test, use the WAV example above or the [text fixture](raspberry-pi.md#try-the-text-demo).
