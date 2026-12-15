"""Windows OCR helper: renders small number crops and reads them back."""

import os
import subprocess
import tempfile

import cv2
import numpy as np

import vision

NO_WINDOW = 0x08000000


def parse_count(text):
    """Turn an OCR line into an integer count, tolerating common confusions."""
    cleaned = text.strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace(" ", "").replace(",", "").replace("，", "")
    cleaned = cleaned.replace("．", ".").replace("。", ".").replace("／", "/")
    if "/" in cleaned:
        cleaned = cleaned.split("/")[0]
    for src, dst in (("O", "0"), ("o", "0"), ("Q", "0"), ("D", "0"),
                     ("l", "1"), ("I", "1"), ("|", "1"), ("i", "1"),
                     ("S", "5"), ("s", "5"), ("B", "8"), ("c", "0")):
        cleaned = cleaned.replace(src, dst)
    if "万" in cleaned:
        head = cleaned.split("万")[0]
        number = "".join(ch for ch in head if ch.isdigit() or ch == ".")
        try:
            return int(round(float(number) * 10000))
        except ValueError:
            return None
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if not digits or len(digits) > 9:
        return None
    return int(digits)


class Ocr:
    def __init__(self, script_path, workdir=None):
        self.script_path = script_path
        self.workdir = workdir or os.path.join(tempfile.gettempdir(), "kibo_mill")
        os.makedirs(self.workdir, exist_ok=True)
        self._input = os.path.join(self.workdir, "ocr_input.png")

    def read(self, image):
        if image is None or image.size == 0:
            return []
        cv2.imwrite(self._input, image)
        try:
            completed = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", self.script_path, "-Path", self._input],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return []
        lines = []
        for raw in completed.stdout.splitlines():
            text, _, words = raw.partition("|")
            text = text.strip()
            if not text:
                continue
            boxes = []
            for token in words.split(" "):
                if "@" not in token:
                    continue
                try:
                    pos = token.split("@", 1)[1].split(",")
                    boxes.append((int(pos[0]), int(pos[1]), int(pos[2]), int(pos[3])))
                except (IndexError, ValueError):
                    continue
            if boxes:
                x0 = min(box[0] for box in boxes)
                y0 = min(box[1] for box in boxes)
                x1 = max(box[0] + box[2] for box in boxes)
                y1 = max(box[1] + box[3] for box in boxes)
                lines.append((text, x0, y0, x1 - x0, y1 - y0))
            else:
                lines.append((text, 0, 0, 0, 0))
        return lines

    def read_owned(self, screen, image):
        pad = 18
        crop = screen.crop(image, vision.OWNED_REGION)
        if crop.size == 0:
            return None
        crop = cv2.copyMakeBorder(crop, pad, pad, pad, pad,
                                  cv2.BORDER_CONSTANT, value=(255, 255, 255))
        crop = cv2.resize(crop, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC)
        for text, _, _, _, _ in self.read(crop):
            value = parse_count(text)
            if value is not None:
                return value
        return None

    def read_dialog_counts(self, screen, image):
        tiles = []
        for cx in vision.DIALOG_SLOT_X:
            box = (cx - 56, vision.DIALOG_BADGE_Y[0], cx + 56, vision.DIALOG_BADGE_Y[1])
            crop = screen.crop(image, box)
            if crop.size == 0:
                return None
            tiles.append(crop)
        height = min(tile.shape[0] for tile in tiles)
        width = min(tile.shape[1] for tile in tiles)
        pad = 10
        gap = 6
        tiles = [cv2.resize(tile, (width, height)) for tile in tiles]
        composite = np.full((len(tiles) * (height + pad * 2 + gap), width + pad * 2, 3),
                            255, np.uint8)
        for index, tile in enumerate(tiles):
            y0 = index * (height + pad * 2 + gap)
            padded = cv2.copyMakeBorder(tile, pad, pad, pad, pad,
                                        cv2.BORDER_CONSTANT, value=(255, 255, 255))
            composite[y0:y0 + padded.shape[0], :padded.shape[1]] = padded
        composite = cv2.resize(composite, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        lines = self.read(composite)
        pitch = (height + pad * 2 + gap) * 4
        result = [None] * len(tiles)
        for text, _, y, _, _ in lines:
            value = parse_count(text)
            if value is None:
                continue
            row = int((y - pad * 4) // max(1, pitch))
            if 0 <= row < len(result) and result[row] is None:
                result[row] = value
        return result
