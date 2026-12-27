"""Validate and normalize Codex companion packages without extracting uploads."""
import io
import json
import re
from base64 import b64decode, b64encode
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from PIL import Image

CELL = (192, 208)
ROWS = (
    ("idle", (280, 110, 110, 140, 140, 320)),
    ("running-right", (120,) * 7 + (220,)),
    ("running-left", (120,) * 7 + (220,)),
    ("waving", (140,) * 3 + (280,)),
    ("jumping", (140,) * 4 + (280,)),
    ("failed", (140,) * 7 + (240,)),
    ("waiting", (150,) * 5 + (260,)),
    ("running", (120,) * 5 + (220,)),
    ("review", (150,) * 5 + (280,)),
)
MAX_IMAGE = 8 * 1024 * 1024
MAX_MANIFEST = 16 * 1024
MAX_BODY = 12 * 1024 * 1024


def encode_image(image, format="PNG"):
    out = io.BytesIO()
    image.save(out, format, **({"lossless": True} if format == "WEBP" else {}))
    return out.getvalue()


def encoded(data):
    return b64encode(data).decode("ascii")


def decode_upload(value, limit):
    if not isinstance(value, str) or len(value) > 4 * ((limit + 2) // 3):
        raise ValueError("Upload exceeds the file size limit.")
    data = b64decode(value, validate=True)
    if len(data) > limit:
        raise ValueError("Upload exceeds the file size limit.")
    return data


def read_image(data, formats, *, size=None, max_pixels=8_000_000):
    try:
        with Image.open(io.BytesIO(data), formats=formats) as image:
            if (size and image.size != size) or image.width * image.height > max_pixels:
                raise ValueError("Image dimensions are outside the allowed range.")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("Use a still image.")
            return image.convert("RGBA")
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid image.") from error


def validate_pet(manifest, sheet):
    if not isinstance(manifest, dict):
        raise TypeError("pet.json must be a JSON object.")
    fields = {}
    for name, limit in (("id", 128), ("displayName", 100), ("description", 500)):
        value = manifest.get(name)
        if not isinstance(value, str) or len(value) > limit or (name != "description" and not value.strip()):
            raise ValueError(f"Invalid pet.json field: {name}.")
        fields[name] = value
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", fields["id"]):
        raise ValueError("Invalid pet ID.")
    version = manifest.get("spriteVersionNumber", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Use sprite version 1 or 2.")
    path = manifest.get("spritesheetPath")
    if path not in ("spritesheet.png", "spritesheet.webp"):
        raise ValueError("Use spritesheet.png or spritesheet.webp.")
    fields.update(spritesheetPath="spritesheet.webp")
    if version == 2:
        fields["spriteVersionNumber"] = 2
    height = 9 if version == 1 else 11
    image = read_image(sheet, ["PNG"] if path.endswith(".png") else ["WEBP"], size=(1536, 208 * height))
    alpha = image.getchannel("A")
    if alpha.getextrema()[0] != 0:
        raise ValueError("The spritesheet needs a transparent background.")
    frames = []
    for row in range(height):
        slots = len(ROWS[row][1]) if row < len(ROWS) else 8
        occupied = []
        for col in range(8):
            box = (col * 192, row * 208, (col + 1) * 192, (row + 1) * 208)
            bounds = alpha.crop(box).getbbox()
            if not bounds:
                continue
            if col >= slots:
                raise ValueError(f"Unused cells in row {row} must be transparent.")
            if bounds == (0, 0, 192, 208) and alpha.crop(box).getextrema()[0] != 0:
                raise ValueError(f"Frame {col + 1} in row {row} has no transparent background.")
            occupied.append(col)
        if not occupied:
            raise ValueError(f"Row {row} has no visible frames.")
        frames.append(occupied)
    return {"manifest": fields, "frames": frames, "sheet": encoded(encode_image(image, "WEBP"))}


def import_pet(files):
    if set(files) not in ({"pet.json", "spritesheet.png"}, {"pet.json", "spritesheet.webp"}):
        raise ValueError("Select a folder containing pet.json and one spritesheet.")
    manifest = json.loads(files["pet.json"])
    if not isinstance(manifest, dict) or not isinstance(manifest.get("spritesheetPath"), str):
        raise TypeError("Invalid spritesheetPath in pet.json.")
    if manifest["spritesheetPath"] not in files.keys() - {"pet.json"}:
        raise ValueError("The spritesheet does not match pet.json.")
    return validate_pet(manifest, files[manifest["spritesheetPath"]])


def import_zip(data):
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if not 2 <= len(entries) <= 3 or sum(item.file_size for item in entries) > MAX_IMAGE + MAX_MANIFEST:
                raise ValueError("ZIP must contain just the pet package within the size limit.")
            files = {}
            parent = None
            directory = None
            for item in entries:
                name = item.orig_filename
                parts = name.rstrip("/").split("/")
                if ("\\" in name or ":" in name or "\x00" in name or
                        any(part in ("", ".", "..") for part in parts)):
                    raise ValueError("Unsafe path in ZIP.")
                kind = (item.external_attr >> 16) & 0o170000
                if item.is_dir():
                    if len(parts) != 1 or directory is not None or kind not in (0, 0o040000):
                        raise ValueError("ZIP may contain one enclosing folder.")
                    directory = parts[0]
                    continue
                path = PurePosixPath(name)
                if (kind not in (0, 0o100000) or len(parts) > 2 or path.name in files
                        or path.name not in ("pet.json", "spritesheet.png", "spritesheet.webp")
                        or (parent is not None and path.parent != parent)):
                    raise ValueError("ZIP must contain two regular files in the same folder.")
                limit = MAX_MANIFEST if path.name == "pet.json" else MAX_IMAGE
                if not 0 < item.file_size <= limit:
                    raise ValueError("ZIP member exceeds the size limit or is empty.")
                parent = path.parent
                with archive.open(item) as member:
                    files[path.name] = member.read(limit + 1)
                if len(files[path.name]) != item.file_size:
                    raise ValueError("Invalid ZIP member size.")
            if directory is not None and parent != PurePosixPath(directory):
                raise ValueError("ZIP folder does not contain the pet.")
            return import_pet(files)
    except (BadZipFile, RuntimeError, OSError, CompressionError) as error:
        raise ValueError("Invalid or unsupported ZIP.") from error
