"""Home-mill automation state machine driven purely by screen vision."""

import ctypes
import os
import time

import cv2
import numpy as np

import control
from ocr import Ocr
from vision import (BASE_W, COLLECT_CLOSE_FRAC, DIALOG_CLOSE, DIALOG_SLOT_X,
                    DIALOG_SLOT_Y, GRID_CENTER, GRID_REGION, HUB_BASKET, HUB_BUILD,
                    MAIN_BUTTON, MATERIAL_CIRCLE, MAX_BUTTON, ORIGIN_X, ORIGIN_Y,
                    PRODUCTS, QUEUE_X, QUEUE_Y, START_BUTTON, STATE_REGIONS,
                    USE_BUTTON, Screen, Templates, detect_state)
from window import find_window, is_foreground

user32 = ctypes.windll.user32
VK_F10 = 0x79

QUEUE_BAND_X = (250, 540)
DONE_THRESHOLD = 0.75
IDLE_THRESHOLD = 0.75
MILL_MATCH_THRESHOLD = 0.85
MILL_BODY_BOX = (50, 5, 222, 112)
MILL_WHEEL_BOX = (85, 30, 156, 96)
MATERIAL_UNIT = 300
MAX_MILL_SEARCH_FAILURES = 3
COLLECT_COOLDOWN = 3600.0


def _pressed(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class MillBot:
    def __init__(self, config, assets_dir, writer_dir, log, stop_event, hwnd=None):
        self.config = config
        self.assets_dir = assets_dir
        self.writer_dir = writer_dir
        self.log = log
        self.stop = stop_event
        self.hwnd = hwnd
        self.templates = Templates(assets_dir)
        self.ocr = Ocr(os.path.join(assets_dir, "ocr.ps1"))
        self._paused_logged = False
        self._mill_failures = 0
        self._last_esc = 0.0
        self._same_nav = 0
        self._last_nav_state = None
        self._mask_cache = {}
        self._last_collect = 0.0
        self._building_scrolled = False

    # -- helpers ---------------------------------------------------------
    def _sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self.stop.is_set() or _pressed(VK_F10):
                return False
            time.sleep(0.05)
        return True

    def _click(self, screen, base_point):
        x, y = screen.to_screen(*base_point)
        control.click(x, y)
        time.sleep(0.08)

    def _click_left(self, screen, base_point):
        x, y = screen.to_screen_left(*base_point)
        control.click(x, y)
        time.sleep(0.08)

    def _queue_states(self, screen, image=None):
        image = image if image is not None else screen.grab()
        states = []
        for y in QUEUE_Y:
            band = (QUEUE_BAND_X[0], y - 50, QUEUE_BAND_X[1], y + 50)
            done, _ = self.templates.find(image, "queue_done", screen, band)
            idle, _ = self.templates.find(image, "queue_idle", screen, band)
            if done >= DONE_THRESHOLD:
                states.append("done")
            elif idle >= IDLE_THRESHOLD:
                states.append("idle")
            else:
                states.append("busy")
        return states

    def _wait_for_state(self, screen, wanted, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.stop.is_set() or _pressed(VK_F10):
                return False
            image = screen.grab()
            state, _ = detect_state(image, self.templates, screen)
            if state is None:
                state, _ = self._ocr_detect(screen, image)
            if state == wanted:
                return True
            time.sleep(0.25)
        return False

    def _wait_any_state(self, screen, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.stop.is_set() or _pressed(VK_F10):
                return None
            image = screen.grab()
            state, _ = detect_state(image, self.templates, screen)
            if state is None:
                state, _ = self._ocr_detect(screen, image)
            if state:
                return state
            time.sleep(0.3)
        return None

    def _ocr_use_point(self, screen, image):
        """Locate the dialog's bottom-right '使用' button from its label."""
        try:
            lines = self.ocr.read(image)
        except Exception:
            return None
        for text, x, y, w, h in lines:
            norm = text.replace(" ", "")
            if "使用" not in norm or "选择" in norm or "原料" in norm:
                continue
            cx = x + w / 2
            cy = y + h / 2
            bx = int(round((cx - screen.w / 2) / screen.s + BASE_W / 2 + ORIGIN_X))
            by = int(round(cy / screen.s + ORIGIN_Y))
            if bx > 900 and by > 600:
                return (bx, by)
        return None

    def _ocr_detect(self, screen, image):
        """Resolution-independent fallback: identify the screen from its labels."""
        try:
            lines = self.ocr.read(image)
        except Exception:
            return None, None
        text = "".join(line[0].replace(" ", "").replace("·", "").replace("．", "")
                       for line in lines)
        if "收获物品" in text:
            return "collect_popup", None
        if "选择使用的原料" in text or "选择使用的原" in text:
            return "dialog_use", None
        if "开始生产" in text or "生产效率提升" in text:
            return "mill_title", None
        if "生产建筑" in text or "一键收取" in text:
            return "nav_building", None
        if "货品出售" in text or "闪亮奇珍" in text:
            return "nav_hub", None
        if "离开家园" in text or "星临图志" in text:
            return "nav_main", None
        if "建筑管理" in text:
            return "nav_hub", None
        return None, None

    def _product_settings(self, key):
        settings = self.config.get("products", {}).get(key, {})
        return (bool(settings.get("enabled", True)),
                int(settings.get("reserve", 100)),
                int(settings.get("stop", 3000)))

    # -- entry -----------------------------------------------------------
    def run(self):
        hwnd = self.hwnd or find_window()
        if not hwnd:
            self.log("未找到游戏窗口，请先启动游戏")
            return
        if not is_foreground(hwnd):
            self.log("等待游戏切换到前台（切换窗口的操作必须在工具界面线程执行）")
        self.log("开始运行，按 F10 停止")
        while not self.stop.is_set() and not _pressed(VK_F10):
            if not is_foreground(hwnd):
                if not self._paused_logged:
                    self.log("游戏不在前台，已暂停操作")
                    self._paused_logged = True
                time.sleep(0.8)
                continue
            self._paused_logged = False
            screen = Screen(hwnd)
            try:
                image = screen.grab()
            except Exception:
                time.sleep(0.5)
                continue
            state, scores = detect_state(image, self.templates, screen)
            if state is None:
                state, _ = self._ocr_detect(screen, image)
            if state in ("nav_main", "nav_hub", "nav_building"):
                if state == self._last_nav_state:
                    self._same_nav += 1
                else:
                    self._same_nav = 0
                self._last_nav_state = state
                if self._same_nav >= 3:
                    self.log("界面状态长时间未变化，按 ESC 重新识别")
                    control.tap("esc", 0.08)
                    self._last_esc = time.time()
                    self._sleep(1.2)
                    self._same_nav = 0
                    self._last_nav_state = None
                    continue
            else:
                self._same_nav = 0
                self._last_nav_state = None
            if state == "mill_title":
                started, idle = self._service_mill(screen)
                if (started == 0 and idle > 0 and
                        not self.stop.is_set() and not _pressed(VK_F10) and
                        time.time() - self._last_collect >= COLLECT_COOLDOWN):
                    if self._collect_materials(screen):
                        self.log("已收取材料，结束本轮")
                        self._sleep(int(self.config.get("poll", 15)))
                        continue
                self._sleep(int(self.config.get("poll", 15)))
                continue
            if state == "dialog_use":
                self.log("关闭材料选择弹窗")
                self._click(screen, DIALOG_CLOSE)
                self._sleep(0.6)
                continue
            if state == "collect_popup":
                self.log("关闭收取弹窗")
                self._click_collect_close(screen)
                self._sleep(0.8)
                continue
            if state == "nav_building":
                self._enter_mill(screen)
                continue
            if state == "nav_hub":
                self._building_scrolled = False
                self._click_left(screen, HUB_BUILD)
                self._sleep(0.9)
                continue
            if state == "nav_main":
                self._click(screen, MAIN_BUTTON)
                self._sleep(1.0)
                continue
            now = time.time()
            if now - self._last_esc < 2.0:
                # The menu fade-in needs a moment; do not toggle it closed again.
                self._sleep(0.4)
                continue
            self.log("未识别当前界面，按 ESC 返回")
            control.tap("esc", 0.08)
            self._last_esc = time.time()
            self._wait_any_state(screen, 3.0)
        self.log("已停止")

    # -- navigation ------------------------------------------------------
    def _has_mill_template(self):
        return self.templates.raw("mill_icon") is not None

    def _mill_mask(self, scale):
        key = round(scale, 3)
        if key not in self._mask_cache:
            base = self.templates.raw("mill_icon")
            if base is None:
                return None
            mask = np.zeros(base.shape, np.float32)
            bx0, by0, bx1, by1 = MILL_BODY_BOX
            mask[by0:by1, bx0:bx1] = 1.0
            x0, y0, x1, y1 = MILL_WHEEL_BOX
            mask[y0:y1, x0:x1] = 0.0
            if abs(scale - 1.0) > 0.02:
                mask = cv2.resize(mask, None, fx=scale, fy=scale,
                                  interpolation=cv2.INTER_NEAREST)
            self._mask_cache[key] = mask
        return self._mask_cache[key]

    def _masked_mill_match(self, image, screen):
        """Normalized correlation that ignores the spinning wheel region."""
        template = self.templates.scaled("mill_icon", screen.s)
        mask = self._mill_mask(screen.s)
        if template is None or mask is None:
            return 0.0, None
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        x0, y0, x1, y1 = screen.px_box(GRID_REGION)
        x0, y0 = max(0, x0), max(0, y0)
        sub = gray[y0:max(y0, y1), x0:max(x0, x1)]
        if sub.shape[0] < template.shape[0] or sub.shape[1] < template.shape[1]:
            return 0.0, None
        frame = sub.astype(np.float32)
        tpl = template.astype(np.float32)
        weight = mask.astype(np.float32)
        count = float(weight.sum())
        if count < 1:
            return 0.0, None
        tpl_mean = float((tpl * weight).sum()) / count
        tpl_zero = (tpl - tpl_mean) * weight
        tpl_var = float(((tpl - tpl_mean) ** 2 * weight).sum())
        s1 = cv2.matchTemplate(frame, weight, cv2.TM_CCORR)
        s2 = cv2.matchTemplate(frame * frame, weight, cv2.TM_CCORR)
        cross = cv2.matchTemplate(frame, tpl_zero, cv2.TM_CCORR)
        var_frame = np.maximum(s2 - (s1 * s1) / count, 1e-6)
        ncc = cross / np.sqrt(var_frame * tpl_var + 1e-6)
        _, score, _, loc = cv2.minMaxLoc(ncc)
        cx = x0 + loc[0] + template.shape[1] // 2
        cy = y0 + loc[1] + template.shape[0] // 2
        bx = (cx - screen.w / 2) / screen.s + BASE_W / 2 + ORIGIN_X
        by = cy / screen.s + ORIGIN_Y
        return float(score), (int(round(bx)), int(round(by)))

    def _best_mill_match(self, image, screen):
        return self._masked_mill_match(image, screen)

    def _enter_mill(self, screen):
        if not self._has_mill_template():
            self.log("缺少内置磨坊图像模板")
            self.stop.set()
            return
        grid_x, grid_y = screen.to_screen(*GRID_CENTER)
        best_overall = 0.0
        if self._building_scrolled:
            # Only reset when this list was already scrolled by an earlier attempt.
            control.wheel(60, grid_x, grid_y, pause=0.01)
            self._sleep(0.5)
            self._building_scrolled = False
        # The list opens at the top, so the first pass scans straight down.
        found, score = self._scan_mill(screen, grid_x, grid_y, 6, 0.22, 18)
        best_overall = max(best_overall, score)
        if found:
            return
        self._building_scrolled = True
        control.wheel(60, grid_x, grid_y, pause=0.01)
        self._sleep(0.5)
        found, score = self._scan_mill(screen, grid_x, grid_y, 2, 0.15, 45)
        best_overall = max(best_overall, score)
        if not found:
            self.log("未在建筑列表中找到磨坊卡片（最高匹配 %.2f）" % best_overall)

    def _scan_mill(self, screen, grid_x, grid_y, notch, settle, steps):
        best = 0.0
        previous = None
        stuck = 0
        for _ in range(steps):
            if self.stop.is_set() or _pressed(VK_F10):
                return True, best
            if not is_foreground(screen.hwnd):
                return True, best
            screen.refresh()
            image = screen.grab()
            score, point = self._best_mill_match(image, screen)
            if score > best:
                best = score
            if score >= MILL_MATCH_THRESHOLD:
                self.log("找到磨坊卡片 (%.2f)" % score)
                self._click(screen, point)
                self._sleep(0.9)
                if self._wait_for_state(screen, "mill_title", 2.5):
                    self.log("已进入磨坊")
                    self._mill_failures = 0
                    self._building_scrolled = False
                    return True, best
                self.log("点击后未进入磨坊，按 ESC 返回")
                control.tap("esc", 0.08)
                self._sleep(0.8)
                self._mill_failures += 1
                if self._mill_failures >= MAX_MILL_SEARCH_FAILURES:
                    self.log("连续 %d 次未进入磨坊，已停止" % self._mill_failures)
                    self.stop.set()
                return True, best
            small = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (160, 90))
            if previous is not None:
                stuck = stuck + 1 if float(cv2.absdiff(small, previous).mean()) < 0.8 else 0
                if stuck >= 3:
                    break
            previous = small
            control.wheel(-notch, grid_x, grid_y, pause=0.02)
            self._sleep(settle)
        return False, best

    # -- mill operations -------------------------------------------------
    def _service_mill(self, screen):
        claimed = 0
        while claimed < 4 and not self.stop.is_set() and not _pressed(VK_F10):
            states = self._queue_states(screen)
            if "done" not in states:
                break
            index = states.index("done")
            self.log("领取第 %d 个队列产物" % (index + 1))
            self._click(screen, (QUEUE_X, QUEUE_Y[index]))
            claimed += 1
            for _ in range(8):
                self._sleep(0.25)
                if self._queue_states(screen)[index] != "done":
                    break
        if claimed:
            self._sleep(0.8)
        states = self._queue_states(screen)
        idle = states.count("idle")
        if claimed:
            self.log("领取完成，空闲队列 %d 个" % idle)
        if idle <= 0:
            return 0, idle
        started = 0
        for key, name, bx, by in PRODUCTS:
            if idle <= 0 or self.stop.is_set() or _pressed(VK_F10):
                break
            enabled, reserve, stop_at = self._product_settings(key)
            if not enabled:
                continue
            result, idle = self._start_product(screen, key, name, bx, by, reserve, stop_at, idle)
            if result == "started":
                started += 1
            if result == "error":
                break
        return started, idle

    def _current_state(self, screen):
        image = screen.grab()
        state, _ = detect_state(image, self.templates, screen)
        if state is None:
            state, _ = self._ocr_detect(screen, image)
        return state

    def _return_to_hub(self, screen):
        for _ in range(5):
            if self.stop.is_set() or _pressed(VK_F10):
                return False
            state = self._current_state(screen)
            if state == "nav_hub":
                return True
            if state == "nav_main":
                self._click(screen, MAIN_BUTTON)
                self._sleep(1.0)
                continue
            control.tap("esc", 0.08)
            self._last_esc = time.time()
            self._sleep(1.3)
        return self._current_state(screen) == "nav_hub"

    def _click_collect_close(self, screen):
        x = screen.x + int(round(screen.w * COLLECT_CLOSE_FRAC[0]))
        y = screen.y + int(round(screen.h * COLLECT_CLOSE_FRAC[1]))
        control.click(x, y)
        time.sleep(0.08)

    def _collect_materials(self, screen):
        if not self._return_to_hub(screen):
            self.log("未能回到家园中枢，跳过收取材料")
            return False
        self._last_collect = time.time()
        self._click_left(screen, HUB_BASKET)
        self.log("点击果篮收取材料")
        self._sleep(1.2)
        popup = False
        for _ in range(2):
            state = self._current_state(screen)
            if state == "collect_popup":
                popup = True
                break
            self._sleep(0.7)
        if popup:
            self._click_collect_close(screen)
            self._sleep(0.8)
            self.log("已关闭收取弹窗")
        else:
            self.log("未检测到收取弹窗")
        return True

    def _start_product(self, screen, key, name, bx, by, reserve, stop_at, idle):
        self._click(screen, (bx, by))
        self._sleep(0.6)
        image = screen.grab()
        state, _ = detect_state(image, self.templates, screen)
        if state is None:
            state, _ = self._ocr_detect(screen, image)
        if state == "dialog_use":
            self._click(screen, DIALOG_CLOSE)
            return "unknown", idle
        if state != "mill_title":
            self.log("界面异常，停止本轮")
            return "error", idle
        if key == "salt":
            # 盐只有尘石一种材料，面板显示的就是盐本身的拥有量。
            try:
                owned = self.ocr.read_owned(screen, image)
            except Exception as exc:
                self.log("盐拥有数量识别失败: %s" % exc)
                return "unknown", idle
            if owned is None:
                self.log("盐拥有数量识别失败，跳过")
                return "skip", idle
            if owned > stop_at:
                self.log("盐拥有量 %d 超过上限 %d，跳过" % (owned, stop_at))
                return "skip", idle
        self._click(screen, MATERIAL_CIRCLE)
        if not self._wait_for_state(screen, "dialog_use", 2.0):
            self.log("%s 材料弹窗未打开" % name)
            return "unknown", idle
        image = screen.grab()
        use_score, use_point = self.templates.find(
            image, "dialog_use", screen, STATE_REGIONS["dialog_use"])
        # The dialog is a fixed overlay; read the button's real position so the
        # click survives resolution/UI-scale changes.
        use_point = self._ocr_use_point(screen, image) or use_point or USE_BUTTON
        try:
            counts = self.ocr.read_dialog_counts(screen, image)
        except Exception as exc:
            self.log("%s 材料数量识别失败: %s" % (name, exc))
            counts = None
        if counts is None:
            self._click(screen, DIALOG_CLOSE)
            return "unknown", idle
        self.log("%s 材料数量: %s" % (name, counts))
        threshold = reserve + MATERIAL_UNIT
        candidates = [index for index, value in enumerate(counts)
                      if value is not None and value >= threshold]
        if not candidates:
            self.log("%s 无可开产材料（阈值 %d）" % (name, threshold))
            self._click(screen, DIALOG_CLOSE)
            return "skip", idle
        # 不同品质材料产出不同品质的产物，拥有量按品质分别判断；
        # 当前面板显示的是上次所选品质的数量，因此逐一试用直到找到未达上限的品质。
        for position, pick in enumerate(candidates):
            if position > 0:
                self._click(screen, MATERIAL_CIRCLE)
                if not self._wait_for_state(screen, "dialog_use", 2.0):
                    self.log("%s 材料弹窗未打开" % name)
                    return "unknown", idle
            self._click(screen, (DIALOG_SLOT_X[pick], DIALOG_SLOT_Y))
            self._sleep(0.35)
            self._click(screen, use_point)
            self._sleep(0.8)
            image = screen.grab()
            state, _ = detect_state(image, self.templates, screen)
            if state is None:
                state, _ = self._ocr_detect(screen, image)
            if state == "dialog_use":
                self.log("材料弹窗未关闭")
                self._click(screen, DIALOG_CLOSE)
                return "unknown", idle
            if key != "salt":
                try:
                    owned = self.ocr.read_owned(screen, image)
                except Exception as exc:
                    self.log("%s 拥有数量识别失败: %s" % (name, exc))
                    return "skip", idle
                if owned is None:
                    self.log("%s 品质 %d 拥有数量识别失败，跳过" % (name, pick + 1))
                    return "skip", idle
                if owned > stop_at:
                    self.log("%s 品质 %d 拥有量 %d 超过上限 %d，尝试下一品质"
                             % (name, pick + 1, owned, stop_at))
                    continue
            self._click(screen, MAX_BUTTON)
            self._sleep(0.3)
            self._click(screen, START_BUTTON)
            after = idle
            deadline = time.time() + 2.5
            while time.time() < deadline:
                self._sleep(0.25)
                after = self._queue_states(screen).count("idle")
                if after < idle:
                    break
            if after < idle:
                self.log("开始生产 %s（材料第 %d 格）" % (name, pick + 1))
                return "started", after
            self.log("%s 开始生产未确认" % name)
            return "unknown", idle
        self.log("%s 所有可用品质均达到上限，跳过" % name)
        return "skip", idle
