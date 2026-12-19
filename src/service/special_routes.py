import logging
import math
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

import cv2
import numpy as np
import pydirectinput
import win32gui

from src.config.config import SpecialRoute
from src.core.exceptions import StopError
from src.core.geometry import Align, AnchorBBox, AnchorPoint
from src.core.i18n import I18nText
from src.core.pages import UIOp
from src.core.resource import Resource
from src.core.workflow import NodeContext
from src.util import hwnd_util, img_util
from src.util.img_sift_util import SIFTFeatureMatcher

logger = logging.getLogger(__name__)
ASSETS = Resource.Map.ROOT / "special_routes"

REGION_MENU = AnchorBBox(AnchorPoint(650, 0, Align.Right | Align.Top),
                         AnchorPoint(1280, 720, Align.Right | Align.Bottom))
MAP_SELECTOR_TITLE = AnchorBBox(AnchorPoint(650, 0, Align.Right | Align.Top),
                               AnchorPoint(915, 83, Align.Right | Align.Top))
MAP_SWITCH_BUTTON = AnchorBBox(AnchorPoint(700, 600, Align.Right | Align.Bottom),
                               AnchorPoint(1280, 720, Align.Right | Align.Bottom))
MAP_REGIONS = AnchorBBox(AnchorPoint(650, 65, Align.Right | Align.Top),
                         AnchorPoint(915, 720, Align.Right | Align.Bottom))
MAP_AREAS = AnchorBBox(AnchorPoint(915, 65, Align.Right | Align.Top),
                       AnchorPoint(1280, 720, Align.Right | Align.Bottom))
MAP_SWITCH_LABEL = r"切[换換]地[图圖]|Switch\s*Map"
MAP_REGION_LABELS = (I18nText.RoyaFrostlands, I18nText.Rinascita, I18nText.TheBlackShores, I18nText.Huanglong)
INTERACTION = AnchorBBox(AnchorPoint(670, 210, Align.Center | Align.Middle),
                         AnchorPoint(1210, 580, Align.Right | Align.Middle))
LOOT = AnchorBBox(AnchorPoint(0, 310, Align.Left | Align.Middle),
                 AnchorPoint(380, 645, Align.Left | Align.Bottom))
UTILITY_WHEEL = AnchorBBox(AnchorPoint(460, 210, Align.Center | Align.Middle),
                          AnchorPoint(1140, 470, Align.Center | Align.Middle))
UTILITY_NAME = AnchorBBox(AnchorPoint(450, 225, Align.Center | Align.Middle),
                         AnchorPoint(830, 410, Align.Center | Align.Middle))
UTILITY_WHEEL_LABEL = r"^(探索工具|功能入口|[松鬆][开開]以切[换換]|Utilities|Utility\s*Wheel|Shortcuts?|Release to Switch)$"
INVESTIGATE = r"^(调查|調查|Investigate)$"
MOTORBIKE = r"(摩托唤醒|摩托喚醒|科考摩托|Expedition\s*Motorbike)"
SENSOR = r"^(感应|感應|Sensor)$"
FLIGHT = r"^(翱翔|Flight|Soar)$"
CARGO_CREDITS = r"(贝币|貝幣|Shell\s*Credit).*?[x×*]?\s*2[,， ]?000\b"
CARGO_TARGET = 10


class MapMarker(NamedTuple):
    image: str
    center: tuple[int, int]
    half_size: tuple[int, int]


class Destination(NamedTuple):
    region: I18nText
    area: str
    map_image: str
    point: tuple[int, int]
    title: str
    marker: MapMarker
    subregion: I18nText | None = None


DISAL_REEF = r"^(狄萨莱海脊|狄薩萊海脊|Thessaleo\s*Fells)$"
SMALL_BEACON = r"^(小型信标|小型信標|Resonance\s*Beacon)$"
BEACON_MARKER = MapMarker("disal_reef", (382, 16), (4, 7))
RIFT_MARKER = MapMarker("disal_reef", (273, 132), (6, 6))
NEXUS_MARKER = MapMarker("fangspire_chasm", (188, 142), (8, 8))
ROCKS_NORTH = Destination(I18nText.Rinascita, DISAL_REEF, "disal_reef", BEACON_MARKER.center,
                          SMALL_BEACON, BEACON_MARKER, I18nText.Ragunna)
ROCKS_RIFT = Destination(I18nText.Rinascita, DISAL_REEF, "disal_reef", RIFT_MARKER.center,
                         r"^(祝祭海渊|祝祭海淵|Abyss\s*of\s*Sacrifice)$", RIFT_MARKER, I18nText.Ragunna)
ROCKS_SOUTH = Destination(I18nText.Rinascita, DISAL_REEF, "disal_reef", (320, 189),
                          SMALL_BEACON, BEACON_MARKER, I18nText.Ragunna)
TRUCKS = Destination(I18nText.RoyaFrostlands, r"^(牙列石[壑壁]|Fangspire\s*Chasm)$", "fangspire_chasm",
                     NEXUS_MARKER.center, r"^(中枢信标|中樞信標|Resonance\s*Nexus)$", NEXUS_MARKER, I18nText.LahaiRoi)
VAULT = Destination(I18nText.Rinascita, r"^(下层金库|下層金庫|Vault\s*Underground)$",
                    "lower_vault", (363, 166), SMALL_BEACON, BEACON_MARKER, I18nText.Ragunna)


@dataclass(frozen=True)
class Walk:
    trace: str
    count: int
    rocks: tuple[int, ...] = ()
    jumps: tuple[int, ...] = ()
    launches: tuple[int, ...] = ()
    landings: tuple[int, ...] = ()
    drawers: tuple[int, ...] = ()
    door: int | None = None


# Frames from BV1E4rmBvEbt, chapters starting at 00:24, 02:37 and 03:55.
# Indices follow each crop sheet in row order. Flight and pickup indices mark the input at that point.
ROCK_WALKS = (
    (ROCKS_NORTH, Walk("rocks_north", 18, rocks=(4, 6, 11, 13, 17), jumps=(1,),
                       launches=(9,), landings=(2, 11))),
    (ROCKS_RIFT, Walk("rocks_rift", 14, rocks=(6, 8, 9, 10, 12, 13),
                      launches=(2,), landings=(5,))),
    (ROCKS_SOUTH, Walk("rocks_south", 20, rocks=(4, 6, 8, 16, 19), jumps=(2,),
                       launches=(9, 13), landings=(3, 16))),
)
VAULT_WALK = Walk("precious_metals", 67, drawers=(24, 29, 32, 36, 37, 42, 51, 54, 60, 64), door=18)


@lru_cache(maxsize=None)
def asset(name: str) -> np.ndarray:
    return img_util.read_img(ASSETS / f"{name}.png", alpha=False)


def locate_map_marker(frame: np.ndarray, predicted: tuple[float, float], marker: MapMarker) -> tuple[int, int] | None:
    height, width = frame.shape[:2]
    x, y = predicted
    if not (0 <= x < width and 0 <= y < height):
        return None

    # The map zoom changes terrain scale. Marker size follows the HUD instead.
    hud_scale = height / 360
    search_radius = 12 * hud_scale
    half_width, half_height = marker.half_size
    padding = math.ceil(search_radius + (max(marker.half_size) + 2) * hud_scale)
    x1, x2 = max(0, round(x) - padding), min(width, round(x) + padding + 1)
    y1, y2 = max(0, round(y) - padding), min(height, round(y) + padding + 1)
    search = cv2.cvtColor(frame[y1:y2, x1:x2, :3], cv2.COLOR_BGR2GRAY)
    search = cv2.resize(search, (round((x2 - x1) / hud_scale), round((y2 - y1) / hud_scale)),
                        interpolation=cv2.INTER_AREA)

    marker_x, marker_y = marker.center
    template = asset(marker.image)[marker_y - half_height:marker_y + half_height + 1,
                                  marker_x - half_width:marker_x + half_width + 1]
    template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    best_score = 0.64
    best_point = None
    for factor in (0.88, 1, 1.12):
        size = (round(template.shape[1] * factor), round(template.shape[0] * factor))
        scaled_template = cv2.resize(template, size, interpolation=cv2.INTER_LINEAR)
        scores = cv2.matchTemplate(search, scaled_template, cv2.TM_CCOEFF_NORMED)
        rows, columns = np.ogrid[:scores.shape[0], :scores.shape[1]]
        centers_x = x1 + (columns + size[0] / 2) * (x2 - x1) / search.shape[1]
        centers_y = y1 + (rows + size[1] / 2) * (y2 - y1) / search.shape[0]
        distances = np.hypot(centers_x - x, centers_y - y)
        scores[distances > search_radius] = -1
        scores -= 0.006 * distances / hud_scale
        _, score, _, (column, row) = cv2.minMaxLoc(scores)
        if score >= best_score:
            best_score = score
            best_point = round(centers_x[0, column]), round(centers_y[row, 0])
    return best_point


def trace_tiles(name: str, count: int):
    sheet = asset(name)
    for index in range(count):
        y, x = divmod(index, 10)
        yield sheet[y * 64:(y + 1) * 64, x * 64:(x + 1) * 64]


def minimap(frame: np.ndarray) -> np.ndarray:
    scale = frame.shape[0] / 360
    start, end = round(8 * scale), round(72 * scale)
    return cv2.resize(frame[start:end, start:end, :3], (64, 64), interpolation=cv2.INTER_AREA)


def terrain(tile: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY).astype(np.float32)
    coarse = cv2.GaussianBlur(gray, (0, 0), 1)
    return gray - cv2.GaussianBlur(gray, (0, 0), 2.5), coarse


# Exclude the arrow and the area covered by the video watermark from the terrain match.
_Y, _X = np.ogrid[12:52, 12:52]
_RADIUS_SQUARED = (_X - 32) ** 2 + (_Y - 32) ** 2
POSITION_MASK = ((_Y >= 23) & (_RADIUS_SQUARED <= 24 ** 2) & (_RADIUS_SQUARED >= 8 ** 2)).astype(np.uint8)
_DY, _DX = np.ogrid[-12:13, -12:13]
OFFSET_PENALTY = 0.004 * np.hypot(_DX, _DY)


def offset(current: tuple[np.ndarray, np.ndarray], target: tuple[np.ndarray, np.ndarray], *,
           minimum_scores: tuple[float, float] = (0.47, 0.64)) -> tuple[int, int] | None:
    for live, reference, confidence in zip(current, target, minimum_scores):
        scores = cv2.matchTemplate(live, reference[12:52, 12:52], cv2.TM_CCOEFF_NORMED, mask=POSITION_MASK)
        scores[~np.isfinite(scores)] = -1
        scores -= OFFSET_PENALTY
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= confidence and 0 < x < 24 and 0 < y < 24:
            return x - 12, y - 12
    return None


def player_arrow_color(image: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (16, 100, 125), (43, 255, 255))


def yellow_arrow(patch: np.ndarray) -> np.ndarray:
    mask = player_arrow_color(patch)
    yy, xx = np.ogrid[:24, :24]
    mask[(xx - 12) ** 2 + (yy - 12) ** 2 > 9 ** 2] = 0
    return mask


@lru_cache(maxsize=1)
def heading_templates():
    south = yellow_arrow(asset("heading"))
    return tuple((angle, cv2.warpAffine(south, cv2.getRotationMatrix2D((12, 12), 90 - angle, 1),
                                       (24, 24), flags=cv2.INTER_NEAREST))
                 for angle in range(0, 360, 10))


def heading(tile: np.ndarray) -> float | None:
    arrow = yellow_arrow(tile[20:44, 20:44])
    if cv2.countNonZero(arrow) < 8:
        return None
    search = cv2.copyMakeBorder(arrow, 2, 2, 2, 2, cv2.BORDER_CONSTANT)
    score, angle = max((float(cv2.matchTemplate(search, template, cv2.TM_CCORR_NORMED).max()), degrees)
                       for degrees, template in heading_templates())
    return angle if score >= 0.56 else None


@lru_cache(maxsize=1)
def map_player_templates() -> tuple[np.ndarray, ...]:
    # The reference world map contains the visible player arrow at (369, 44).
    arrow = player_arrow_color(asset("disal_reef")[33:56, 358:381])
    return tuple(cv2.warpAffine(arrow, cv2.getRotationMatrix2D((11, 11), angle, 1), (23, 23),
                                flags=cv2.INTER_NEAREST)
                 for angle in range(0, 360, 10))


def player_at_map_point(frame: np.ndarray, predicted: tuple[float, float]) -> bool:
    height, width = frame.shape[:2]
    x, y = predicted
    scale = height / 360
    radius = round(20 * scale)
    x1, y1 = round(x) - radius, round(y) - radius
    x2, y2 = x1 + 2 * radius + 1, y1 + 2 * radius + 1
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
        return False

    crop = cv2.resize(frame[y1:y2, x1:x2, :3], (41, 41), interpolation=cv2.INTER_AREA)
    current = player_arrow_color(crop)
    if cv2.countNonZero(current) < 30:
        return False
    rows, columns = np.ogrid[-9:10, -9:10]
    near_center = columns ** 2 + rows ** 2 <= 6 ** 2
    for template in map_player_templates():
        scores = cv2.matchTemplate(current, template, cv2.TM_CCORR_NORMED)
        if scores[near_center].max() >= 0.66:
            return True
    return False


def turn_delta(target: float, current: float) -> float:
    return (target - current + 180) % 360 - 180


class SpecialRoutes:
    def __init__(self, ctx: NodeContext):
        self.ctx = ctx
        self.ui = UIOp(ctx)
        self.control = ctx.control_service
        self.matcher = SIFTFeatureMatcher(min_match_count=10)

    def execute(self, route: SpecialRoute) -> bool:
        if not self.focus_game():
            return self.failure("Game window is not in the foreground for route navigation", route.value)
        self.ui.esc().sleep(0.5)  # Daily dispatches from the Terminal.
        if not self.ui.wait_back_home(8, 0.25):
            return False
        if route == SpecialRoute.BRITTLE_ROCKS:
            return self.brittle_rocks()
        if route == SpecialRoute.CARGO_TRUCKS:
            return self.cargo_trucks()
        if route == SpecialRoute.PRECIOUS_METALS:
            return self.precious_metals()
        raise ValueError(f"Unknown special route: {route!r}")

    def at_route_start(self, trace: str) -> bool:
        target = terrain(next(trace_tiles(trace, 1)))
        sample = minimap(self.ui.grap())
        if heading(sample) is None:
            return False
        relative = offset(terrain(sample), target, minimum_scores=(0.74, 0.88))
        return relative is not None and math.hypot(*relative) <= 1.5

    def travel(self, destination: Destination, *, start_trace: str) -> bool:
        if self.at_route_start(start_trace):
            logger.info("Special route: already at the route start (%s)", start_trace)
            return True

        self.control.map()
        if not self.open_map_selector():
            return self.failure("Map region selector did not open", destination.area)

        if not self.select_map_area(destination):
            return False

        self.ui.sleep(0.6).snapshot(roi=REGION_MENU, resize=False)
        if self.is_map_selector_open():
            self.ui.esc().sleep(0.4).snapshot(roi=REGION_MENU, resize=False)
        if not self.ui.search(MAP_SWITCH_LABEL, MAP_SWITCH_BUTTON):
            return self.failure("Area map did not open", destination.area)

        fast_travel = self.ctx.tr(I18nText.FastTravel)

        def click_fast_travel():
            self.ui.snapshot(roi=REGION_MENU, resize=False)
            return self.ui.search(destination.title, REGION_MENU) and self.click_map_text(fast_travel, REGION_MENU)

        template = self.matcher.build_feature_data(destination.map_image, asset(destination.map_image))
        for zoom in (0, 1, 1, -3, -1):
            frame = self.ui.grap()
            height, width = frame.shape[:2]
            if zoom:
                self.control.scroll_mouse(zoom, width // 2, height // 2)
                frame = self.ui.sleep(0.35).grap()
            match = self.matcher.match(frame[:, :, :3], template)
            if match is None or match.inliers < 10 or match.inlier_ratio < 0.45:
                continue
            predicted = self.matcher.feature_to_scene(match, destination.point)
            if player_at_map_point(frame, predicted):
                logger.info("Special route: player marker is at the route start (%s)", start_trace)
                self.ui.esc().sleep(0.4)
                return self.ui.wait_back_home(8, 0.25) or self.failure("Map did not close", start_trace)
            marker = locate_map_marker(frame, predicted, destination.marker)
            if marker is None:
                logger.debug("Special route: map marker not visible near (%.1f, %.1f)", *predicted)
                continue
            logger.info("Special route: selecting map marker at %s", marker)
            self.click_map(*marker)
            if self.ui.sleep(0.3).wait(2.5).until(click_fast_travel):
                if self.ui.sleep(1.2).wait_back_home(35, 0.5):
                    self.ui.sleep(0.5)
                    return True
                return self.failure("Fast travel did not finish", destination.area)
            if not self.ui.search(MAP_SWITCH_LABEL, MAP_SWITCH_BUTTON):
                self.ui.esc().sleep(0.35)
        return self.failure("Fast-travel point not found", destination.area)

    def click_map(self, x: int, y: int):
        if not self.focus_game():
            raise RuntimeError("Game window is not in the foreground for the map click")
        # Map buttons use the foreground cursor position for hit testing.
        window = self.ctx.window_service
        left, top, _, _ = window.get_client_rect_on_screen()
        self.control.set_mouse_position(left + x, top + y)
        self.ui.sleep(0.07)
        if not window.is_foreground_window():
            raise RuntimeError("Game window lost focus before the map click")
        pydirectinput.mouseDown(_pause=False)
        try:
            self.ui.sleep(0.05)
        finally:
            pydirectinput.mouseUp(_pause=False)

    def click_map_text(self, label: str, roi: AnchorBBox) -> bool:
        boxes = self.ui.search(label, roi)
        if not boxes:
            return False
        self.click_map(*boxes[0].center)
        return True

    def is_map_selector_open(self) -> bool:
        # OCR can merge the icon with the title or omit the title entirely.
        if self.ui.search(MAP_SWITCH_LABEL, MAP_SELECTOR_TITLE):
            return True
        return sum(bool(self.ui.search(self.ctx.tr(label), MAP_REGIONS)) for label in MAP_REGION_LABELS) >= 2

    def open_map_selector(self) -> bool:
        def open_selector():
            self.ui.snapshot(roi=REGION_MENU, resize=False)
            if self.is_map_selector_open():
                return True
            if self.click_map_text(MAP_SWITCH_LABEL, MAP_SWITCH_BUTTON):
                self.ui.sleep(0.5)
            return False

        if not self.ui.sleep(0.5).wait(8).until(open_selector):
            return False
        logger.info("Special route: map region selector opened")
        return True

    def select_map_area(self, destination: Destination) -> bool:
        region = self.ctx.tr(destination.region)
        subregion = self.ctx.tr(destination.subregion) if destination.subregion else None

        def open_region():
            self.ui.snapshot(roi=REGION_MENU, resize=False)
            if self.ui.search(destination.area, MAP_AREAS) or (subregion and self.ui.search(subregion, MAP_REGIONS)):
                return True
            if self.click_map_text(region, MAP_REGIONS):
                self.ui.sleep(0.5)
            return False

        if not self.ui.sleep(0.3).wait(5).until(open_region):
            return self.failure("Region not found", region.raw)

        if subregion:
            def open_subregion():
                self.ui.snapshot(roi=REGION_MENU, resize=False)
                if self.ui.search(destination.area, MAP_AREAS):
                    return True
                if self.click_map_text(subregion, MAP_REGIONS):
                    self.ui.sleep(0.5)
                return False

            if not self.ui.sleep(0.4).wait(5).until(open_subregion):
                return self.failure("Subregion or area not found", subregion.raw)

        def select_area():
            self.ui.snapshot(roi=REGION_MENU, resize=False)
            return self.click_map_text(destination.area, MAP_AREAS)

        if not self.ui.sleep(0.4).wait(5).until(select_area):
            return self.failure("Area not found", destination.area)
        logger.info("Special route: clicked map area %s", destination.area)
        return True

    @staticmethod
    def failure(message: str, detail) -> bool:
        logger.warning("Special route: %s (%s)", message, detail)
        return False

    @contextmanager
    def held(self, keys: tuple[str, ...]):
        self.ui.sleep(0)
        pressed = []
        try:
            for key in keys:
                pressed.append(key)
                self.control.key_down(key)
            yield
        finally:
            for key in reversed(pressed):
                self.control.key_up(key)

    def move(self, keys: tuple[str, ...], seconds: float):
        with self.held(keys):
            self.ui.sleep(seconds)

    def focus_game(self) -> bool:
        window = self.ctx.window_service
        if window.is_foreground_window():
            return True

        logger.info("Special route: waiting for the game window to come to the foreground")

        def try_focus():
            if not window.is_foreground_window():
                try:
                    hwnd_util.set_foreground_window(window.window)
                except win32gui.error:
                    return False
            return window.is_foreground_window()

        return bool(self.ui.wait(5, 0.25).until(try_focus))

    def select_utility(self, pattern: str) -> bool:
        if not self.focus_game():
            return self.failure("Game window is not in the foreground for the utility wheel", pattern)
        x1, y1, x2, y2 = self.ctx.window_service.get_client_rect_on_screen()
        center_x, center_y = (x2 - x1) / 2, (y2 - y1) * 0.46
        radius = (y2 - y1) * 0.175
        with self.held(("TAB",)):
            if not self.ui.sleep(0.35).wait(3).until(lambda: self.ui.snapshot(roi=UTILITY_WHEEL).search(
                    UTILITY_WHEEL_LABEL, UTILITY_WHEEL)):
                return self.failure("Utility wheel did not open with Tab", pattern)
            # Check between the eight main directions as well for wheels with a different slot count.
            for index in (*range(0, 16, 2), *range(1, 16, 2)):
                if not self.ctx.window_service.is_foreground_window():
                    return self.failure("Game window lost focus while selecting a utility", pattern)
                angle = index * math.tau / 16
                x = round(center_x + radius * math.cos(angle))
                y = round(center_y + radius * math.sin(angle))
                self.control.set_mouse_position(x1 + x, y1 + y)
                if self.ui.sleep(0.14).snapshot(roi=UTILITY_NAME, resize=False).search(pattern, UTILITY_NAME):
                    self.ui.click(x, y)
                    return True
            self.control.set_mouse_position(x1 + round(center_x), y1 + round(center_y))
        return False

    def rotate(self, degrees: float):
        if not self.focus_game():
            raise RuntimeError("Game window could not be brought to the foreground for route navigation")
        pydirectinput.moveRel(round(max(-250, min(250, degrees * 2.4))), 0, relative=True, _pause=False)

    def aim(self, angle: float | None):
        if angle is None:
            return
        for _ in range(6):
            current = heading(minimap(self.ui.grap()))
            if current is None or abs(delta := turn_delta(angle, current)) <= 17:
                return
            self.rotate(delta)
            # The minimap arrow follows the character. A short step updates it to the camera heading.
            self.move(("W",), 0.06)
            self.ui.sleep(0.12)

    def approach(self, target: np.ndarray, *, bike=False, airborne=False, tolerance=1.5) -> bool:
        target_terrain = terrain(target)
        target_heading = heading(target)
        duration = 9 if bike else 6
        deadline = time.monotonic() + duration
        misses = 0
        while time.monotonic() < deadline:
            self.ui.sleep(0.09)
            current = minimap(self.ui.grap())
            relative = offset(terrain(current), target_terrain)
            direction = heading(current)
            if relative is None:
                misses += 1
                if misses >= 6:
                    return False
                if (bike or airborne) and misses <= 3 and direction is not None and target_heading is not None:
                    if abs(turn_delta(target_heading, direction)) <= 25:
                        self.move(("W",), 0.16)
                continue
            misses = 0
            x, y = relative
            distance = math.hypot(x, y)
            if distance <= tolerance:
                return True
            if direction is None:
                continue
            desired = math.degrees(math.atan2(y, x))
            angle = turn_delta(desired, direction)
            seconds = max(0.10, min(0.30, distance * (0.018 if bike else 0.025)))
            if bike:
                # Back up if we've overshot along the lane. Steering would turn across traffic.
                if abs(angle) >= 150:
                    keys = ("S",)
                else:
                    keys = ("W",) if abs(angle) < 20 else ("W", "D" if angle > 0 else "A")
            else:
                # Avoid the reset-camera key, which can lock onto enemies inside the vault.
                keys = ("W",)
                if abs(angle) >= 15:
                    self.rotate(angle)
                    if not airborne:
                        seconds = 0.08  # Sample the new heading before walking farther.
            self.move(keys, seconds)
        return False

    def follow(self, walk: Walk) -> bool:
        airborne = False
        flight_selected = False
        missed = 0
        actions = {*walk.rocks, *walk.jumps, *walk.launches, *walk.landings, *walk.drawers, walk.door}
        for index, point in enumerate(trace_tiles(walk.trace, walk.count)):
            if not self.approach(point, airborne=airborne):
                missed += 1
                if index in actions or index == walk.count - 1 or missed >= 3:
                    return self.failure("Waypoint not reached", f"{walk.trace} #{index + 1}")
                continue
            missed = 0
            if index in walk.jumps or index in walk.launches:
                self.aim(heading(point))
                if index in walk.launches:
                    if not flight_selected:
                        if not self.select_utility(FLIGHT):
                            return self.failure("Flight utility not found at takeoff", f"{walk.trace} #{index + 1}")
                        flight_selected = True
                        self.ui.sleep(0.25)
                    self.control.use_utility()
                else:
                    self.control.jump()
                self.move(("W",), 0.35)
                airborne = True
            if index in walk.landings:
                self.control.attack()
                self.ui.sleep(0.45)
                airborne = False
            if index in walk.rocks:
                self.aim(heading(point))
                if not self.break_rocks():
                    return self.failure("Brittle rocks still visible", f"{walk.trace} #{index + 1}")
            if index == walk.door:
                self.aim(heading(point))
                self.ui.sleep(5)
            if index in walk.drawers:
                self.aim(heading(point))
                self.investigate()
        return True

    def brittle_rocks(self) -> bool:
        for destination, walk in ROCK_WALKS:
            if not self.travel(destination, start_trace=walk.trace):
                return False
            logger.info("Special route: arrived at the beacon, following %s", walk.trace)
            if not self.follow(walk):
                return False
        return True

    def break_rocks(self) -> bool:
        def visible():
            frame = self.ui.grap()
            height, width = frame.shape[:2]
            crop = frame[int(height * 0.18):int(height * 0.75), int(width * 0.19):int(width * 0.81), :3]
            hsv = cv2.cvtColor(cv2.resize(crop, (310, 166)), cv2.COLOR_BGR2HSV)
            markings = cv2.inRange(hsv, (78, 115, 133), (105, 255, 255))
            count, _, stats, _ = cv2.connectedComponentsWithStats(markings)
            sizes = stats[1:count, cv2.CC_STAT_AREA]
            return np.count_nonzero((sizes >= 3) & (sizes <= 220)) >= 3

        if not visible():
            return True
        for attempt in range(5):
            self.control.attack()
            self.ui.sleep(0.4)
            if not visible():
                return True
            if attempt == 0:
                # The exploration key activates Plushie Punch when standing by a brittle rock.
                self.control.use_utility()
                self.ui.sleep(0.6)
        return False

    def mounted(self) -> bool:
        frame = self.ui.grap()
        height, width = frame.shape[:2]
        screen = cv2.resize(frame[:, :, :3], (round(width / height * 360), 360))
        center = screen.shape[1] // 2
        region = screen[142:204, center + 7:center + 80]
        scores = cv2.matchTemplate(region, asset("bike"), cv2.TM_CCOEFF_NORMED)
        return float(scores.max()) >= 0.58

    def cargo_trucks(self) -> bool:
        if not self.travel(TRUCKS, start_trace="cargo_trucks"):
            return False
        if not self.select_utility(MOTORBIKE):
            return self.failure("Expedition Motorbike utility not found", TRUCKS.area)
        self.control.use_utility()
        if not self.ui.sleep(0.3).wait(5).until(self.mounted):
            return self.failure("Could not mount the Expedition Motorbike", TRUCKS.area)
        try:
            for index, point in enumerate(trace_tiles("cargo_trucks", 14)):
                if not self.approach(point, bike=True, tolerance=2):
                    return self.failure("Bridge waypoint not reached", index + 1)
            if not self.mounted():
                return self.failure("Expedition Motorbike left the road", TRUCKS.area)
            if not self.select_utility(SENSOR):
                return self.failure("Sensor utility not found", TRUCKS.area)
            return self.grab_cargo()
        finally:
            if self.ui.is_set() and self.ctx.window_service.is_foreground_window() and self.mounted():
                self.control.resonance_liberation()  # Dismount.

    def grab_cargo(self) -> bool:
        received = 0
        previous_rows = 0
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if not self.mounted():
                return self.failure("Expedition Motorbike left the road", received)
            self.control.use_utility()  # The bike's Universal Anchor takes priority near passing cargo.
            self.ui.sleep(0.6).snapshot(roi=LOOT, resize=False)
            rows = len(self.ui.search(CARGO_CREDITS, LOOT) or ())
            received += max(0, rows - previous_rows)
            previous_rows = rows
            if received >= CARGO_TARGET:
                logger.info("Special route: collected %s truck cargo rewards", received)
                return True
        return self.failure("Truck cargo collection timed out", f"{received}/{CARGO_TARGET}")

    def investigate(self):
        if self.ui.sleep(0.15).snapshot(roi=INTERACTION, resize=False).search(INVESTIGATE, INTERACTION):
            self.control.pick_up()
            self.ui.sleep(0.3)

    def precious_metals(self) -> bool:
        return self.travel(VAULT, start_trace=VAULT_WALK.trace) and self.follow(VAULT_WALK)
