const $ = (id) => document.getElementById(id);
const dialog = $("companion-dialog");
const message = $("companion-message");
const petButton = $("companion-pet");
const track = petButton.closest(".companion-track");
const stateLabel = $("companion-state");
const cornerSelect = $("companion-corner");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const maxImage = 8 * 1024 * 1024;
const oneShot = new Set(["jumping", "failed"]);
let rows, sample, pet, preview, demoTimer, movement, generationJob;
let corner = "right";
let demo = false;
let assistantEvent = { sequence: 0, state: "idle" };
let waitingTimer;
const voiceLabels = { waiting: "Listening", review: "Thinking", running: "Using a tool",
  waving: "Replying", jumping: "Done", failed: "Couldn’t finish" };

class Sprite {
  constructor(canvas) {
    this.context = canvas.getContext("2d");
  }

  play(pet, state, { once = false, finished } = {}) {
    clearTimeout(this.timer);
    const index = rows.findIndex(([name]) => name === state);
    const [, durations] = rows[index];
    const frames = pet.frames[index];
    let frame = 0;
    const tick = () => {
      const column = frames[frame];
      this.context.clearRect(0, 0, 192, 208);
      this.context.drawImage(pet.image, column * 192, index * 208, 192, 208, 0, 0, 192, 208);
      if (reducedMotion.matches && !once) return;
      this.timer = setTimeout(() => {
        frame++;
        if (frame === frames.length) {
          if (once) {
            finished?.();
            return;
          }
          frame = 0;
        }
        tick();
      }, durations[column]);
    };
    tick();
  }

  stop() {
    clearTimeout(this.timer);
  }
}

const mainSprite = new Sprite(petButton.querySelector("canvas"));
const previewSprite = new Sprite($("companion-preview").querySelector("canvas"));

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "Companion request failed.");
  return data;
}

async function withImage(data) {
  const image = new Image();
  image.src = "data:image/webp;base64," + data.sheet;
  await image.decode();
  return { ...data, image };
}

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("opennest-companion", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("settings");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function storedPet(value) {
  const db = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction("settings", value ? "readwrite" : "readonly");
      const store = transaction.objectStore("settings");
      const operation = value ? store.put(value, "selected") : store.get("selected");
      transaction.oncomplete = () => resolve(operation.result);
      transaction.onabort = () => reject(transaction.error);
    });
  } finally {
    db.close();
  }
}

function showState(state, finished) {
  if (!pet) return;
  stateLabel.textContent = demo ? state.replace("-", " ") : voiceLabels[state] ?? "";
  stateLabel.hidden = !stateLabel.textContent;
  petButton.dataset.state = state;
  mainSprite.play(pet, state, {
    once: oneShot.has(state),
    finished: finished ?? (() => showState("idle")),
  });
}

function showPreview(data) {
  preview = data;
  $("companion-preview").hidden = false;
  $("companion-name").textContent = data.manifest.displayName;
  $("companion-description").textContent = data.manifest.description;
  $("companion-corner-setting").hidden = data.manifest.id === "pumpy";
  previewSprite.play(data, $("companion-preview-state").value);
  if (dialog.open) $("companion-preview").scrollIntoView({ block: "nearest" });
}

function movePet(state) {
  movement?.cancel();
  if (reducedMotion.matches) return;
  // Every waypoint fits the 89 × 96 button inside the 168 px quarter circle.
  const path = ["translate(0, 0)", "translate(-15px, -19px)", "translate(-36px, -4px)"];
  if (state === "running-right") path.reverse();
  movement = petButton.animate(path.map(transform => ({ transform })), {
    duration: 1050, easing: "ease-in-out", fill: "forwards",
  });
}

function moveBetweenCorners(destination, from) {
  movement?.cancel();
  track.dataset.corner = destination;
  if (destination === from || reducedMotion.matches) return;
  const left = { left: "0%", transform: "none" };
  const right = { left: "100%", transform: "translateX(-100%)" };
  movement = petButton.animate(destination === "left" ? [right, left] : [left, right], {
    duration: 1050, easing: "linear",
  });
}

function configurePetPlacement() {
  const bounded = pet.manifest.id === "pumpy";
  track.dataset.motion = bounded ? "bounded" : "corners";
  track.dataset.corner = bounded ? "right" : corner;
  $("companion-corner-setting").hidden = bounded;
  petButton.setAttribute("aria-label", "Greet " + pet.manifest.displayName);
}

function restoreAssistantState() {
  showState(oneShot.has(assistantEvent.state) ? "idle" : assistantEvent.state);
}

function stopDemo() {
  demo = false;
  clearTimeout(demoTimer);
  $("companion-demo").textContent = "Play demo";
  $("companion-demo").setAttribute("aria-pressed", "false");
  stateLabel.hidden = true;
  movement?.cancel();
  movement = null;
  configurePetPlacement();
  restoreAssistantState();
}

function playDemo() {
  demo = true;
  $("companion-demo").textContent = "Stop demo";
  $("companion-demo").setAttribute("aria-pressed", "true");
  stateLabel.hidden = false;
  let index = 0;
  const bounded = track.dataset.motion === "bounded";
  const states = rows.map(([state]) => state);
  if (track.dataset.corner === "right") [states[1], states[2]] = [states[2], states[1]];
  const next = () => {
    if (!demo) return;
    if (index === states.length) {
      stopDemo();
      return;
    }
    const state = states[index++];
    showState(state);
    if (state === "running-left" || state === "running-right") {
      if (bounded) movePet(state);
      else moveBetweenCorners(state.slice("running-".length), track.dataset.corner);
    }
    demoTimer = setTimeout(next, 1550);
  };
  next();
}

async function readFile(file, limit) {
  if (!file || file.size > limit) throw new Error("File exceeds the upload size limit or is missing.");
  return await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("Could not read the selected file."));
    reader.readAsDataURL(file);
  });
}

async function importSelection(input) {
  if (!input.files.length) return;
  preview = null;
  previewSprite.stop();
  $("companion-preview").hidden = true;
  message.textContent = "Checking pet package…";
  $("companion-folder").disabled = $("companion-zip").disabled = $("companion-sample").disabled = true;
  try {
    let body;
    if (input.id === "companion-zip") {
      body = { zip: await readFile(input.files[0], maxImage) };
    } else {
      const files = [...input.files];
      const allowed = new Set(["pet.json", "spritesheet.png", "spritesheet.webp"]);
      if (files.length !== 2 || files.some(file => !allowed.has(file.name) || file.webkitRelativePath.split("/").length !== 2)) {
        throw new Error("Select the pet folder containing pet.json and one spritesheet.");
      }
      body = { files: Object.fromEntries(await Promise.all(files.map(async file => [
        file.name, await readFile(file, file.name === "pet.json" ? 16384 : maxImage),
      ]))) };
    }
    showPreview(await withImage(await request("/companion/import", body)));
    message.textContent = "Package ready to preview.";
  } catch (error) {
    message.textContent = error.message;
  } finally {
    input.value = "";
    $("companion-folder").disabled = $("companion-zip").disabled = $("companion-sample").disabled = false;
  }
}

function waitForGeneration(id) {
  generationJob = id;
  const poll = async () => {
    try {
      const job = await request("/companion/generation/" + id);
      if (generationJob !== id) return;
      message.textContent = job.message;
      if (job.status === "busy") {
        setTimeout(poll, 1000);
      } else if (job.status === "candidates") {
        const list = $("generator-candidates");
        list.replaceChildren(...job.candidates.map((candidate, index) => {
          const button = document.createElement("button");
          button.className = "secondary";
          const image = new Image();
          image.src = "data:image/webp;base64," + candidate;
          image.alt = "";
          button.append(image, "Use look " + (index + 1));
          button.onclick = async () => {
            list.hidden = true;
            $("generator-submit").disabled = true;
            try {
              await request("/companion/generate/sheet", { id, index });
              waitForGeneration(id);
            } catch (error) {
              message.textContent = error.message;
              list.hidden = false;
              $("generator-submit").disabled = false;
            }
          };
          return button;
        }));
        list.hidden = false;
        if (dialog.open) list.scrollIntoView({ block: "nearest" });
        $("generator-submit").disabled = false;
      } else {
        if (job.pet) showPreview(await withImage(job.pet));
        $("generator-submit").disabled = false;
      }
    } catch (error) {
      message.textContent = error.message;
      $("generator-submit").disabled = false;
    }
  };
  poll();
}

async function start() {
  const config = await request("/companion/config");
  rows = config.rows;
  sample = await withImage(config.sample);
  pet = sample;
  try {
    const saved = await storedPet();
    if (config.startupPet || saved) pet = await withImage(config.startupPet || saved);
    corner = localStorage.getItem("opennest-companion-corner") === "left" ? "left" : "right";
  } catch {
    message.textContent = "Saved companion storage is unavailable.";
  }
  cornerSelect.value = corner;
  configurePetPlacement();
  showState("idle");
  const mic = $("mic-status");
  const hint = $("voice-hint");
  const commands = $("command-form");
  const hasBrowser = document.body.dataset.browser === "true";
  const hintText = () => mic.classList.contains("active")
    ? "Say the wake word followed by a command."
    : hasBrowser ? "Try a command below without a microphone." : "Start the listener to use voice commands.";
  let clearReply;
  function setMicrophone(active) {
    mic.classList.toggle("active", Boolean(active));
    const label = active ? "Mic active" : "Mic offline";
    if (mic.textContent !== label) mic.textContent = label;
    if (!clearReply && !commands.hasAttribute("aria-busy") && hint.textContent !== hintText()) {
      hint.textContent = hintText();
    }
  }
  commands.hidden = !hasBrowser;
  commands.onsubmit = async event => {
    event.preventDefault();
    if (commands.hasAttribute("aria-busy")) return;
    const field = $("command-text");
    if (!field.value.trim()) return;
    clearTimeout(clearReply);
    commands.setAttribute("aria-busy", "true");
    commands.querySelector("button").disabled = true;
    hint.textContent = "Running command…";
    try {
      const { reply } = await request("/companion/command", { text: field.value });
      hint.textContent = reply;
      field.value = "";
    } catch (error) {
      hint.textContent = error.message;
    } finally {
      commands.removeAttribute("aria-busy");
      commands.querySelector("button").disabled = false;
      clearReply = setTimeout(() => {
        clearReply = null;
        hint.textContent = hintText();
      }, 4500);
    }
  };
  for (const [state] of rows) $("companion-preview-state").add(new Option(state.replace("-", " "), state));
  $("companion-settings").onclick = () => {
    dialog.showModal();
    if (preview) showPreview(preview);
  };
  dialog.addEventListener("close", () => {
    previewSprite.stop();
    $("companion-corner-setting").hidden = pet?.manifest.id === "pumpy";
  });
  $("companion-preview-state").onchange = () => preview && showPreview(preview);
  $("companion-demo").onclick = () => demo ? stopDemo() : playDemo();
  petButton.onclick = () => {
    if (demo) stopDemo();
    const sequence = assistantEvent.sequence;
    showState("waving");
    setTimeout(() => {
      if (!demo && assistantEvent.sequence === sequence && petButton.dataset.state === "waving") restoreAssistantState();
    }, 900);
  };
  cornerSelect.onchange = () => {
    if (demo) stopDemo();
    const previous = corner;
    corner = cornerSelect.value;
    try {
      localStorage.setItem("opennest-companion-corner", corner);
    } catch {
      message.textContent = "The corner could not be saved.";
    }
    if (track.dataset.motion === "bounded") return;
    moveBetweenCorners(corner, previous);
    if (movement?.playState === "running") {
      showState("running-" + corner);
      movement.onfinish = restoreAssistantState;
    }
  };
  for (const id of ["companion-folder", "companion-zip"]) $(id).onchange = () => importSelection($(id));
  $("companion-sample").onclick = () => showPreview(sample);
  $("companion-use").onclick = async () => {
    const selected = preview;
    $("companion-use").disabled = true;
    try {
      const { image, ...data } = selected;
      await storedPet(data);
      if (demo) stopDemo();
      movement?.cancel();
      pet = selected;
      configurePetPlacement();
      restoreAssistantState();
      dialog.close();
    } catch {
      message.textContent = "Could not save this pet.";
    } finally {
      $("companion-use").disabled = false;
    }
  };
  $("companion-export").onclick = async () => {
    const selected = preview;
    try {
      const data = await request("/companion/export", { manifest: selected.manifest, sheet: selected.sheet });
      const link = document.createElement("a");
      link.href = "data:application/zip;base64," + data.zip;
      link.download = selected.manifest.id + ".zip";
      link.click();
    } catch (error) {
      message.textContent = error.message;
    }
  };
  $("generator-submit").disabled = !config.generation;
  $("generator-availability").textContent = config.generation ? "Runs on the local model host." : "Local generation is unavailable on this panel.";
  $("generator-form").onsubmit = async (event) => {
    event.preventDefault();
    const description = $("generator-description").value.trim();
    const picture = $("generator-picture").files[0];
    if (!description && !picture) {
      message.textContent = "Enter a description or choose a reference picture.";
      return;
    }
    $("generator-submit").disabled = true;
    $("generator-candidates").hidden = true;
    try {
      const data = await request("/companion/generate/candidates", {
        description, style: $("generator-style").value,
        picture: picture ? await readFile(picture, maxImage) : null,
      });
      waitForGeneration(data.id);
    } catch (error) {
      message.textContent = error.message;
      $("generator-submit").disabled = false;
    }
  };
  let browserMotion;
  track.addEventListener("browser-agent-action", () => {
    if (demo || document.body.dataset.showCompanion !== "true") return;
    clearTimeout(browserMotion);
    const bounded = track.dataset.motion === "bounded";
    const destination = bounded || track.dataset.corner === "right" ? "left" : "right";
    const state = "running-" + destination;
    showState(state);
    if (bounded) movePet(state);
    else moveBetweenCorners(destination, track.dataset.corner);
    browserMotion = setTimeout(() => {
      if (demo) return;
      movement?.cancel();
      showState("jumping");
    }, 1050);
  });
  const pollAssistant = async () => {
    try {
      if (demo) return;
      const response = await request("/companion/event?after=" + assistantEvent.sequence);
      setMicrophone(response.microphoneActive);
      const events = response.sequence < assistantEvent.sequence || !response.events
        ? [response] : response.events;
      for (const event of events) {
        if (demo) break;
        presentAssistantEvent(event);
        const hold = { waiting: 450, review: 400, running: 550, waving: 650, jumping: 650, failed: 900 };
        if (hold[event.state]) await new Promise(resolve => setTimeout(resolve, hold[event.state]));
      }
    } catch {
      // The panel can reconnect after a local bench restart.
      setMicrophone(false);
    } finally {
      setTimeout(pollAssistant, 350);
    }
  };

  function presentAssistantEvent(event) {
    if (event.sequence === assistantEvent.sequence) return;
    assistantEvent = event;
    clearTimeout(waitingTimer);
    clearTimeout(browserMotion);
    movement?.cancel();
    showState(event.state);
    if (event.state === "running" && track.dataset.motion === "bounded") movePet("running-left");
    if (event.state === "waiting") {
      waitingTimer = setTimeout(() => {
        assistantEvent = { ...assistantEvent, state: "idle" };
        if (!demo) showState("idle");
      }, 5500);
    }
  }
  const latestEvent = await request("/companion/event");
  setMicrophone(latestEvent.microphoneActive);
  if (latestEvent.state === "waiting") presentAssistantEvent(latestEvent);
  else {
    assistantEvent = latestEvent;
    restoreAssistantState();
  }
  pollAssistant();
}

start().catch(error => {
  $("companion-settings").onclick = () => dialog.showModal();
  message.textContent = error.message;
});
