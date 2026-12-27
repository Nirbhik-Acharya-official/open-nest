const bench = document.querySelector("#bench");
const tone = document.querySelector("#tone");
const mute = document.querySelector("#mute");
const status = document.querySelector("#sound-status");
const speaker = document.querySelector(".speaker");
const targets = [...document.querySelectorAll(".target")];
const state = { hits: {}, input: null, audio: "idle", completed: 0 };
const panel = document.body.dataset.panel;
const mode = document.body.dataset.mode;

document.querySelector("#panel-label").textContent = mode === "virtual" ? "VIRTUAL PANEL" : "HARDWARE PANEL";
new ResizeObserver(() => {
  document.querySelector("#resolution").textContent = `${bench.clientWidth} × ${bench.clientHeight} CSS px`;
}).observe(bench);

for (const target of targets) {
  target.addEventListener("pointerdown", (event) => {
    if (event.isTrusted) state.input = { target: target.id, type: event.pointerType };
  });
  target.addEventListener("click", (event) => {
    if (!event.isTrusted) return;
    const input = event.detail && state.input?.target === target.id ? state.input.type : "keyboard";
    state.hits[target.id] = { count: (state.hits[target.id]?.count ?? 0) + 1, input };
    state.input = null;
    target.setAttribute("aria-pressed", "true");
    document.querySelector("#touch-count").textContent = `${Object.keys(state.hits).length} / 5`;
  });
}

document.querySelector("#reset").addEventListener("click", () => {
  state.hits = {};
  state.input = null;
  for (const target of targets) target.setAttribute("aria-pressed", "false");
  document.querySelector("#touch-count").textContent = "0 / 5";
});

function audioStatus(current) {
  state.audio = current;
  speaker.classList.toggle("playing", current === "playing");
  const label = { idle: "Ready", playing: "Playing test tone", ended: "Test tone completed", error: "Playback failed" };
  status.textContent = tone.muted
    ? current === "ended" ? "Tone completed · test muted" : current === "error" ? label.error : "Test tone muted"
    : label[current];
}

mute.addEventListener("click", () => {
  tone.muted = !tone.muted;
  mute.textContent = tone.muted ? "Unmute speaker" : "Mute speaker";
  mute.setAttribute("aria-pressed", String(tone.muted));
  audioStatus(state.audio);
});

document.querySelector("#play").addEventListener("click", async () => {
  try {
    tone.currentTime = 0;
    await tone.play();
  } catch {
    audioStatus("error");
  }
});
tone.addEventListener("playing", () => audioStatus("playing"));
tone.addEventListener("ended", () => {
  state.completed++;
  audioStatus("ended");
});
tone.addEventListener("error", () => audioStatus("error"));

window.piBench = {
  read: () => ({
    panel, mode, hits: state.hits, playback: state.audio, audioCompleted: state.completed,
    muted: tone.muted, width: bench.clientWidth, height: bench.clientHeight,
    screenWidth: screen.width, screenHeight: screen.height, pixelRatio: devicePixelRatio,
  }),
};
