"""Generate a version-one pet with a replaceable, local image and review backend."""
import json
import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from secrets import randbelow
from shutil import which
from statistics import median
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from typing import Protocol
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from PIL import Image, ImageChops, ImageDraw, ImageOps

from pi_bench.companion import (
    CELL,
    MAX_IMAGE,
    ROWS,
    decode_upload,
    encode_image,
    encoded,
    read_image,
    validate_pet,
)

KEY = (255, 0, 255)
KEY_NAME = "magenta (#ff00ff)"
ACTIONS = (
    "a subtle idle breathing loop", "running toward screen right", "running toward screen left",
    "waving hello", "jumping with delight", "reacting to a small mistake",
    "listening and waiting patiently", "running in place to show work in progress",
    "pausing to think and review",
)


class Models(Protocol):
    def image(self, prompt: str, refs: list[Image.Image], size: tuple[int, int]) -> Image.Image: ...
    def review(self, base: Image.Image, strip: Image.Image, state: str, count: int) -> str: ...


class LocalModels:
    def __init__(self, model_path: Path):
        self.model_path = model_path.resolve()

    def image(self, prompt, refs, size):
        executable = which("mflux-generate-flux2-edit" if refs else "mflux-generate-flux2")
        if not executable:
            raise ValueError("Install mflux on the Apple Silicon model host.")
        with TemporaryDirectory(prefix="opennest-companion-") as directory:
            workspace = Path(directory)
            output = workspace / "output.png"
            command = [executable, "--model", str(self.model_path), "--base-model", "flux2-klein-4b",
                       "--width", str(size[0]), "--height", str(size[1]), "--steps", "4",
                       "--seed", str(randbelow(2**32)), "--output", str(output)]
            if refs:
                paths = []
                for index, ref in enumerate(refs):
                    path = workspace / f"reference-{index}.png"
                    ref.convert("RGB").save(path)
                    paths.append(str(path))
                command.extend(["--image-paths", *paths])
            # Keep uploaded descriptions in one literal argv element.
            command.append("--prompt=" + prompt)
            try:
                subprocess.run(command, check=True, timeout=600, env={**os.environ, "HF_HUB_OFFLINE": "1"})
                return read_image(output.read_bytes(), ["PNG"], size=size).convert("RGB")
            except (OSError, subprocess.SubprocessError):
                raise ValueError("Local image generation failed. Check the mflux installation and model host log.") from None

    def review(self, base, strip, state, count):
        schema = {
            "type": "object",
            "properties": {"passed": {"type": "boolean"}, "feedback": {"type": "string"}},
            "required": ["passed", "feedback"],
        }
        images = [encoded(encode_image(image.convert("RGB"))) for image in (base, strip)]
        data = {
            "model": "qwen3.5:2b", "stream": False, "format": schema, "keep_alive": 0, "think": False,
            "options": {"temperature": 0},
            "messages": [{
                "role": "user",
                "content": (
                    f"Review image 2, a {count}-frame horizontal {state} animation, against the "
                    "canonical character in image 1. Fail if a frame drifts in identity, "
                    "has clipped character parts, multiple characters, or contains leftover magenta "
                    "or other background artifacts. The gray preview backdrop and thin gray slot "
                    "dividers are expected. Return JSON with passed and concise feedback."
                ),
                "images": images,
            }],
        }
        request = Request("http://127.0.0.1:11434/api/chat", json.dumps(data).encode(),
                          {"Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=180) as response:
                result = json.loads(response.read(128 * 1024))
            verdict = json.loads(result["message"]["content"])
            if type(verdict["passed"]) is not bool or not isinstance(verdict["feedback"], str):
                raise ValueError("Invalid review response.")
            return "" if verdict["passed"] else (verdict["feedback"].strip()[:300] or "Correct visual inconsistencies.")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError("Local vision review failed. Check that Ollama is running with qwen3.5:2b installed.") from error


def remove_key(image):
    image = image.convert("RGB")
    width, height = image.size
    pixels = image.load()
    border = [pixels[x, y] for x in range(0, width, max(1, width // 64)) for y in (0, height - 1)]
    observed = tuple(round(median(channel)) for channel in zip(*border))

    def distance(colour):
        delta = ImageChops.difference(image, Image.new("RGB", image.size, colour))
        red, green, blue = delta.split()
        return ImageChops.lighter(ImageChops.lighter(red, green), blue)

    alpha_distance = distance(KEY)
    red, green, blue = observed
    if min(red, blue) - green >= 35 and abs(red - blue) <= 100:
        alpha_distance = ImageChops.darker(alpha_distance, distance(observed))
    image.putalpha(alpha_distance.point(lambda value: max(0, min(255, (value - 50) * 8))))
    return image


def layout_guide(count, base):
    guide = Image.new("RGB", (count * 160, 256), KEY)
    template = remove_key(base)
    bounds = template.getbbox()
    if bounds and template.getchannel("A").getextrema()[0] == 0:
        template = template.crop(bounds)
        template.thumbnail((108, 174), Image.Resampling.LANCZOS)
    else:
        template = None
    draw = ImageDraw.Draw(guide)
    for slot in range(count):
        left = slot * 160
        if template:
            guide.paste(template, (left + (160 - template.width) // 2, 220 - template.height), template)
        else:
            draw.rectangle((left + 12, 20, left + 147, 226), outline="#e1d7e1", width=2)
    return guide


def pack_frames(strip, count, expected_size):
    if strip.size != expected_size:
        raise ValueError("The model returned the wrong strip dimensions.")
    strip = remove_key(strip)
    width = strip.width // count
    frames = []
    bounds = []
    for slot in range(count):
        crop = strip.crop((slot * width, 0, (slot + 1) * width, strip.height))
        box = crop.getbbox()
        if not box or box[0] == 0 or box[1] == 0 or box[2] == width or box[3] == strip.height:
            raise ValueError(f"Frame {slot + 1} is empty or touches a slot edge.")
        frames.append(crop)
        bounds.append(box)
    top = min(box[1] for box in bounds)
    bottom = max(box[3] for box in bounds)
    scale = min(176 / max(box[2] - box[0] for box in bounds), 184 / (bottom - top))
    output = []
    for frame, box in zip(frames, bounds):
        # Keep all slots on a common vertical scale, including airborne poses.
        crop = frame.crop((box[0], top, box[2], bottom))
        crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                           Image.Resampling.LANCZOS)
        cell = Image.new("RGBA", CELL)
        cell.paste(crop, ((CELL[0] - crop.width) // 2, CELL[1] - 12 - crop.height))
        output.append(cell)
    return output


def make_sheet(models, base, progress):
    atlas = Image.new("RGBA", (1536, 1872))
    for row, ((state, timing), action) in enumerate(zip(ROWS, ACTIONS)):
        count = len(timing)
        guide = layout_guide(count, base)
        instruction = (
            f"A horizontal strip of exactly {count} frames showing this exact character doing {action}. "
            "Keep the same face, markings, palette, proportions, props and style. "
            f"One full pose per equal-width slot, same scale and baseline, nothing crossing slot edges, "
            f"flat solid {KEY_NAME} background, no motion lines or effects. "
            "Edit the poses within the existing slots of the second reference. Preserve its spacing. "
            "Omit guide outlines."
        )
        feedback = ""
        for attempt in range(3):
            progress(f"Generating {state} ({attempt + 1}/3)…")
            strip = models.image(instruction + (" Fix: " + feedback if feedback else ""), [base, guide], guide.size)
            try:
                frames = pack_frames(strip, count, guide.size)
            except ValueError as error:
                feedback = str(error)
                continue
            progress(f"Reviewing {state}…")
            contact = Image.new("RGB", (count * 97 - 1, 104), "#606060")
            for col, frame in enumerate(frames):
                thumb = frame.resize((96, 104), Image.Resampling.LANCZOS)
                contact.paste(thumb, (col * 97, 0), thumb)
            feedback = models.review(base, contact, state, count)
            if not feedback:
                for col, frame in enumerate(frames):
                    atlas.paste(frame, (col * CELL[0], row * CELL[1]))
                break
        else:
            raise ValueError(f"{state} failed review after three attempts. {feedback}")
    return atlas


@dataclass
class Job:
    id: str
    name: str
    description: str
    report: dict
    candidates: list[Image.Image] | None = None


class Generation:
    """Run one model job at a time and retain only the current session."""
    def __init__(self, models: Models):
        self.models = models
        self.lock = Lock()
        self.job = None

    def get(self, job_id):
        with self.lock:
            return self.job.report.copy() if self.job and self.job.id == job_id else None

    def _update(self, job, status, message, **data):
        with self.lock:
            job.report = {"status": status, "message": message, **data}

    def _run(self, job, operation):
        try:
            operation()
        except Exception as error:
            logging.getLogger(__name__).exception("Companion generation failed")
            message = str(error) if isinstance(error, ValueError) else "Local generation failed. Check the model host log."
            self._update(job, "error", message)

    def start(self, body):
        description = body.get("description", "")
        style = body.get("style", "")
        picture = body.get("picture")
        if not isinstance(description, str) or len(description) > 600 or not isinstance(style, str) or len(style) > 100:
            raise ValueError("Description or style exceeds the allowed length.")
        description = description.strip()
        if not description and not picture:
            raise ValueError("Enter a description or choose a reference picture.")
        refs = []
        if picture is not None:
            reference = read_image(decode_upload(picture, MAX_IMAGE), ["PNG", "JPEG", "WEBP"])
            reference = ImageOps.exif_transpose(reference)
            reference.thumbnail((768, 768), Image.Resampling.LANCZOS)
            refs.append(reference)
        with self.lock:
            if self.job and self.job.report["status"] == "busy":
                raise ValueError("A companion is already generating.")
            job = Job(uuid4().hex, "Custom companion", description[:500], {"status": "busy", "message": "Preparing local model…"})
            self.job = job
        prompt = (
            f"Full-body mascot of {description or 'the character in the provided reference picture'}. "
            f"One character, front three-quarter view, centered, compact silhouette that reads at 96 px, "
            f"{style.strip() or 'clean cartoon'} style, clean edges, flat solid {KEY_NAME} background. "
            f"No text, shadow, glow or scenery. Do not use {KEY_NAME} on the character."
        )

        def candidates():
            images = []
            for index in range(4):
                self._update(job, "busy", f"Generating look {index + 1}/4…")
                images.append(self.models.image(prompt, refs, (512, 512)))
            with self.lock:
                job.candidates = images
            self._update(job, "candidates", "Choose a look to animate.",
                         candidates=[encoded(encode_image(image, "WEBP")) for image in images])

        Thread(target=self._run, args=(job, candidates), daemon=True).start()
        return job.id

    def finish(self, job_id, index):
        with self.lock:
            job = self.job
            if not job or job.id != job_id or job.report["status"] != "candidates":
                raise ValueError("Choose a look from the active generation session.")
            if type(index) is not int or not 0 <= index < 4:
                raise ValueError("Invalid candidate selection.")
            base = job.candidates[index]
            job.candidates = None
            job.report = {"status": "busy", "message": "Preparing animations…"}

        def assemble():
            atlas = make_sheet(self.models, base, lambda message: self._update(job, "busy", message))
            manifest = {"id": "companion-" + job.id, "displayName": job.name, "description": job.description,
                        "spritesheetPath": "spritesheet.webp"}
            pet = validate_pet(manifest, encode_image(atlas, "WEBP"))
            self._update(job, "ready", "All animations are ready to preview.", pet=pet)

        Thread(target=self._run, args=(job, assemble), daemon=True).start()
