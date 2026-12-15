"""Client capture, coordinate mapping and template matching for the mill UI."""

import os

import cv2
import mss
import numpy as np

from window import client_geometry

BASE_W = 1920
BASE_H = 1002
ORIGIN_X = 1
ORIGIN_Y = 31

MAIN_BUTTON = (600, 960)
HUB_BUILD = (205, 690)
HUB_BASKET = (354, 711)
COLLECT_CLOSE_FRAC = (0.966, 0.244)
GRID_CENTER = (900, 500)
GRID_REGION = (100, 100, 1640, 940)

QUEUE_X = 380
QUEUE_Y = (590, 682, 774, 866)

PRODUCTS = (
    ("salt", "盐", 689, 323),
    ("wheat", "金麦面粉", 1006, 323),
    ("potato", "新月薯泥", 689, 455),
    ("pepper", "椒盐粉", 1006, 455),
    ("tomato", "红茄酱", 689, 587),
    ("corn", "玉米粉", 1006, 587),
    ("pie", "派派粉", 689, 719),
)

MATERIAL_CIRCLE = (1278, 357)
OWNED_REGION = (1330, 250, 1430, 300)
DIALOG_SLOT_X = (683, 818, 954, 1091, 1228)
DIALOG_SLOT_Y = 420
DIALOG_BADGE_Y = (456, 502)
USE_BUTTON = (1353, 726)
DIALOG_CLOSE = (1538, 282)
MAX_BUTTON = (1611, 801)
START_BUTTON = (1432, 870)

STATE_REGIONS = {
    "nav_main": (540, 868, 670, 975),
    "nav_hub": (120, 650, 580, 770),
    "nav_building": (42, 53, 260, 97),
    "mill_title": (150, 178, 262, 232),
    "dialog_use": (1200, 695, 1500, 755),
}
STATE_ORDER = ("dialog_use", "mill_title", "nav_building", "nav_hub", "nav_main")
STATE_THRESHOLD = {
    "dialog_use": 0.75,
    "mill_title": 0.80,
    "nav_building": 0.80,
    "nav_hub": 0.85,
    "nav_main": 0.85,
}


class Screen:
    """Maps base-resolution UI coordinates onto the live game client."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.refresh()

    def refresh(self):
        self.x, self.y, self.w, self.h = client_geometry(self.hwnd)
        # The game UI scales with the client height and stays horizontally
        # centered, so one uniform factor maps base coordinates to the screen.
        self.s = self.h / BASE_H
        self.sx = self.s
        self.sy = self.s

    def to_screen(self, bx, by):
        offset = (bx - ORIGIN_X) - BASE_W / 2
        return (
            int(round(self.x + self.w / 2 + offset * self.s)),
            int(round(self.y + (by - ORIGIN_Y) * self.s)),
        )

    def to_screen_left(self, bx, by):
        """For UI elements anchored to the left edge (home hub side panel)."""
        return (
            int(round(self.x + (bx - ORIGIN_X) * self.s)),
            int(round(self.y + (by - ORIGIN_Y) * self.s)),
        )

    def box_to_px(self, box):
        x0, y0, x1, y1 = box
        ax, ay = self.to_screen(x0, y0)
        bx, by = self.to_screen(x1, y1)
        return ax, ay, max(1, bx - ax), max(1, by - ay)

    def grab(self):
        region = {"left": self.x, "top": self.y, "width": self.w, "height": self.h}
        with mss.mss() as screen:
            shot = np.array(screen.grab(region))
        return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)

    def crop(self, image, box):
        x0, y0, x1, y1 = box
        ax, ay = self.to_screen(x0, y0)
        bx, by = self.to_screen(x1, y1)
        ax -= self.x
        ay -= self.y
        bx -= self.x
        by -= self.y
        return image[max(0, ay):max(0, by), max(0, ax):max(0, bx)]

    def px_box(self, box):
        x0, y0, x1, y1 = box
        ax, ay = self.to_screen(x0, y0)
        bx, by = self.to_screen(x1, y1)
        return ax - self.x, ay - self.y, bx - self.x, by - self.y


def _gray(image):
    if image.ndim == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return image


class Templates:
    """Loads UI templates and matches them at the current client scale."""

    def __init__(self, assets_dir):
        self.assets_dir = assets_dir
        self._cache = {}
        self._scaled = {}

    def path(self, name):
        return os.path.join(self.assets_dir, name + ".png")

    def raw(self, name):
        if name not in self._cache:
            image = cv2.imread(self.path(name), cv2.IMREAD_GRAYSCALE)
            self._cache[name] = image
        return self._cache[name]

    def set_image(self, name, image):
        self._cache[name] = image

    def scaled(self, name, scale):
        key = (name, round(scale, 3))
        if key not in self._scaled:
            image = self.raw(name)
            if image is None:
                return None
            if abs(scale - 1.0) > 0.02:
                width = max(1, int(round(image.shape[1] * scale)))
                height = max(1, int(round(image.shape[0] * scale)))
                image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
            self._scaled[key] = image
        return self._scaled[key]

    def find(self, image, name, screen, region=None):
        template = self.scaled(name, screen.s)
        if template is None:
            return 0.0, (0, 0)
        gray = _gray(image)
        ox = oy = 0
        if region is not None:
            x0, y0, x1, y1 = screen.px_box(region)
            gray = gray[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
            ox, oy = x0, y0
        if gray.shape[0] < template.shape[0] or gray.shape[1] < template.shape[1]:
            return 0.0, (0, 0)
        result = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(result)
        cx = ox + loc[0] + template.shape[1] // 2
        cy = oy + loc[1] + template.shape[0] // 2
        # Convert client pixels back to base coordinates for the caller.
        bx = (cx - screen.w / 2) / screen.s + BASE_W / 2 + ORIGIN_X
        by = cy / screen.s + ORIGIN_Y
        return float(score), (int(round(bx)), int(round(by)))

    def find_at(self, image, name, screen, region):
        return self.find(image, name, screen, region)


def detect_state(image, templates, screen):
    scores = {}
    for name in STATE_ORDER:
        score, _ = templates.find(image, name, screen, STATE_REGIONS[name])
        scores[name] = score
        if score >= STATE_THRESHOLD[name]:
            return name, scores
    return None, scores
