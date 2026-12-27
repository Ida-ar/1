import base64
import hashlib
import io
import math
import subprocess
import time
import urllib.parse
import webbrowser
from typing import Any

import mss
import pyautogui
from PIL import Image, ImageDraw

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

HIGH_RISK_ACTIONS = {"delete_file", "send_message", "system_setting", "admin_cmd"}
MEDIA_KEYS = {"playpause", "nexttrack", "prevtrack", "volumemute", "volumeup", "volumedown"}
SAFE_KEYS = {
    "enter",
    "tab",
    "esc",
    "escape",
    "space",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    *(f"f{i}" for i in range(1, 13)),
}
SAFE_HOTKEYS = {
    frozenset(("ctrl", "t")),
    frozenset(("ctrl", "w")),
    frozenset(("ctrl", "f")),
    frozenset(("ctrl", "l")),
    frozenset(("ctrl", "tab")),
    frozenset(("ctrl", "shift", "tab")),
    frozenset(("alt", "left")),
    frozenset(("alt", "right")),
    frozenset(("alt", "f4")),
    frozenset(("alt", "tab")),
    frozenset(("win", "d")),
    frozenset(("win", "e")),
}
DANGEROUS_COMMAND_MARKERS = (
    "rm -rf",
    "format c:",
    "shutdown",
    "reg delete",
    "del /f",
    "rd /s",
    "powershell",
    "cmd.exe",
    "mkfs",
    "dd if=",
    "chmod 777",
)


def _contains_dangerous_command(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in DANGEROUS_COMMAND_MARKERS)


def classify_risk(action_name: str, payload: dict[str, Any] | None = None) -> str:
    payload = payload or {}
    if action_name in HIGH_RISK_ACTIONS:
        return "high"
    cmd = str(payload.get("command") or payload.get("cmd") or "").lower()
    if _contains_dangerous_command(cmd):
        return "high"
    if action_name == "cmd":
        return "high"
    if action_name == "hotkey":
        raw_keys = payload.get("keys") or []
        keys = frozenset(str(key).strip().lower() for key in raw_keys if str(key).strip())
        if not keys or keys not in SAFE_HOTKEYS:
            return "high"
    if action_name == "press" and str(payload.get("key", "")).strip().lower() in {"delete", "del"}:
        return "high"
    if action_name == "type" and payload.get("enter") and _contains_dangerous_command(str(payload.get("text", ""))):
        return "high"
    return "low"


class Hands:
    def __init__(self, vision_width: int = 960, vision_height: int = 540):
        self.vision_width = vision_width
        self.vision_height = vision_height
        self.screen_width, self.screen_height = pyautogui.size()
        self.ui_elements: dict[int, tuple[int, int, str]] = {}
        self.last_click: tuple[int, int] | None = None
        self.last_action_verified: bool = False
        self.active_url: str = ""
        self._last_frame_jpg: bytes = b""
        self._last_url: str = ""
        self._last_url_ts: float = 0.0

    def is_anticheat_running(self) -> bool:
        try:
            out = subprocess.check_output(
                ["tasklist"],
                creationflags=subprocess.CREATE_NO_WINDOW,
                text=True,
                errors="ignore",
            ).lower()
            return any(proc in out for proc in ("easyanticheat", "beservice", "vgtray", "vgc.exe", "faceit"))
        except Exception as e:
            print(f"[Hands] античит не проверен: {e}")
            return False

    def _scale(self, vx: float, vy: float) -> tuple[int, int]:
        rx = int(max(0, min(self.screen_width - 1, vx * self.screen_width / max(1, self.vision_width))))
        ry = int(max(0, min(self.screen_height - 1, vy * self.screen_height / max(1, self.vision_height))))
        return rx, ry

    def _capture_rgb(self) -> Image.Image:
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return img.resize((self.vision_width, self.vision_height), Image.Resampling.BILINEAR)

    def frame_hash(self) -> str:
        small = self._capture_rgb().resize((160, 90), Image.Resampling.BILINEAR)
        return hashlib.sha256(small.tobytes()).hexdigest()

    def take_screenshot_b64(self) -> str:
        img = self._capture_rgb()
        if self.ui_elements:
            draw = ImageDraw.Draw(img)
            for elem_id, (rx, ry, _) in list(self.ui_elements.items())[:45]:
                vx = int(rx * self.vision_width / max(1, self.screen_width))
                vy = int(ry * self.vision_height / max(1, self.screen_height))
                draw.rectangle([vx - 2, vy - 12, vx + 24, vy + 2], fill="#FACC15", outline="#000000")
                draw.text((vx + 2, vy - 11), str(elem_id), fill="#000000")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        self._last_frame_jpg = buf.getvalue()
        return base64.b64encode(self._last_frame_jpg).decode("ascii")

    def get_ui_summary(self) -> str:
        if not self.ui_elements:
            return "нет"
        return ", ".join(f"{k}:{v[2][:18]}" for k, v in list(self.ui_elements.items())[:25])

    def focus_window(
        self,
        process_names: tuple[str, ...] = ("chrome", "msedge", "brave", "firefox", "opera", "vivaldi"),
    ) -> bool:
        if not process_names or any(not p.replace(".", "").isalnum() for p in process_names):
            return False
        joined = ",".join(f"'{p}'" for p in process_names)
        script = (
            f"$procs = @({joined});"
            "$p = Get-Process | Where-Object { $procs -contains $_.ProcessName.ToLower() -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1;"
            "if ($p) { $ws = New-Object -ComObject WScript.Shell; $null = $ws.AppActivate($p.Id); 'OK' } else { 'NO' }"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", script],
                creationflags=subprocess.CREATE_NO_WINDOW,
                text=True,
                errors="ignore",
            ).strip()
            if "OK" in out:
                time.sleep(0.12)
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _valid_http_url(url: str) -> bool:
        if not url or any(char in url for char in "\r\n"):
            return False
        try:
            parsed = urllib.parse.urlsplit(url)
            return (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
            )
        except ValueError:
            return False

    def navigate(self, url: str, new_tab: bool = False, cooldown: float = 5.0) -> str:
        clean_url = (url or "").strip()
        if not self._valid_http_url(clean_url):
            self.last_action_verified = False
            return f"err(некорректный url: {clean_url})"

        now = time.monotonic()
        if clean_url == self._last_url and (now - self._last_url_ts) < cooldown:
            focused = self.focus_window()
            self.last_action_verified = focused
            if not focused:
                return f"err(не удалось сфокусировать браузер: {clean_url})"
            return f"focused({clean_url})"

        try:
            before = self.frame_hash()
            if new_tab and not self.focus_window():
                self.last_action_verified = False
                return "err(браузер не найден для новой вкладки)"
            if not webbrowser.open(clean_url, new=2 if new_tab else 0):
                self.last_action_verified = False
                return f"err(система не открыла url: {clean_url})"
            self._last_url = clean_url
            self._last_url_ts = now
            self.active_url = clean_url
            deadline = time.monotonic() + 3.0
            after = before
            while time.monotonic() < deadline:
                time.sleep(0.2)
                after = self.frame_hash()
                if after != before:
                    break
            changed = after != before
            self.last_action_verified = changed
            return f"navigate({clean_url};{'changed' if changed else 'unchanged'})"
        except Exception as e:
            self.last_action_verified = False
            return f"err({type(e).__name__}: {e})"

    def youtube_search(self, query: str) -> str:
        q = (query or "").strip()
        if not q:
            return self.navigate("https://www.youtube.com/")
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
        return self.navigate(url, cooldown=2.0)

    def media_key(self, key: str = "playpause") -> str:
        k = (key or "playpause").strip().lower()
        if k not in MEDIA_KEYS:
            self.last_action_verified = False
            return f"err(неизвестная media-клавиша: {k})"
        try:
            before = self.frame_hash()
            self.focus_window()
            pyautogui.press(k)
            time.sleep(0.22)
            changed = before != self.frame_hash()
            self.last_action_verified = changed
            return f"media:{k}({'changed' if changed else 'unchanged'})"
        except Exception as e:
            self.last_action_verified = False
            return f"err({type(e).__name__}: {e})"

    def browser_find(self, text: str) -> str:
        if not text:
            self.last_action_verified = False
            return "err(пустой текст поиска)"
        if not self.focus_window():
            self.last_action_verified = False
            return "err(браузер не найден)"
        try:
            before = self.frame_hash()
            pyautogui.hotkey("ctrl", "f")
            time.sleep(0.08)
            self._paste_unicode(text)
            pyautogui.press("enter")
            time.sleep(0.2)
            changed = before != self.frame_hash()
            self.last_action_verified = changed
            return f"find({text[:24]};{'changed' if changed else 'unchanged'})"
        except Exception as e:
            self.last_action_verified = False
            return f"err({type(e).__name__}: {e})"

    def click_and_verify(self, vx: float, vy: float, label: str = "click") -> dict[str, Any]:
        try:
            vx = float(vx)
            vy = float(vy)
        except (TypeError, ValueError):
            self.last_action_verified = False
            return {"verified": False, "delta": 0.0, "message": "err(координаты должны быть числами)"}
        if (
            not math.isfinite(vx)
            or not math.isfinite(vy)
            or not 0 <= vx < self.vision_width
            or not 0 <= vy < self.vision_height
        ):
            self.last_action_verified = False
            return {"verified": False, "delta": 0.0, "message": "err(координаты вне области экрана)"}
        rx, ry = self._scale(vx, vy)
        try:
            before = self.frame_hash()
            self.last_click = (int(vx), int(vy))
            pyautogui.moveTo(rx, ry, duration=0.04)
            pyautogui.click()
            time.sleep(0.2)
            changed = before != self.frame_hash()
            self.last_action_verified = changed
            return {
                "verified": changed,
                "delta": 1.0 if changed else 0.0,
                "message": f"{label}({rx},{ry}):{'changed' if changed else 'unchanged'}",
            }
        except Exception as e:
            self.last_action_verified = False
            return {"verified": False, "delta": 0.0, "message": f"err({type(e).__name__}: {e})"}

    def execute(self, action: dict[str, Any]) -> str:
        if not isinstance(action, dict):
            return "err(действие должно быть JSON-объектом)"
        act = str(action.get("action", "")).strip().lower()
        if classify_risk(act, action) == "high":
            self.last_action_verified = False
            return f"err(опасное действие заблокировано: {act})"
        try:
            if act == "click_id":
                raw_id = action.get("id")
                if raw_id is None:
                    return "err(нет id)"
                elem_id = int(raw_id)
                if elem_id not in self.ui_elements:
                    return f"err(нет id {elem_id})"
                rx, ry, name = self.ui_elements[elem_id]
                vx = rx * self.vision_width / max(1, self.screen_width)
                vy = ry * self.vision_height / max(1, self.screen_height)
                res = self.click_and_verify(vx, vy, f"click_id:{elem_id}:{name}")
                return f"{res['message']} delta={res['delta']:.2f}"

            if act == "click":
                if action.get("x") is None or action.get("y") is None:
                    return "err(нет координат)"
                res = self.click_and_verify(action["x"], action["y"], "click")
                return f"{res['message']} delta={res['delta']:.2f}"

            if act == "type":
                text = action.get("text", "")
                if not isinstance(text, str) or not text:
                    return "err(пустой или некорректный text)"
                if len(text) > 4000 or "\x00" in text:
                    return "err(некорректная длина или символы text)"
                before = self.frame_hash()
                if text.isascii():
                    pyautogui.write(text, interval=0.001)
                else:
                    self._paste_unicode(text)
                if action.get("enter"):
                    pyautogui.press("enter")
                time.sleep(0.15)
                changed = before != self.frame_hash()
                self.last_action_verified = changed
                return f"type({text[:32]};{'changed' if changed else 'unchanged'})"

            if act == "press":
                key = str(action.get("key", "")).strip().lower()
                if not key:
                    return "err(нет key)"
                if key in MEDIA_KEYS:
                    return self.media_key(key)
                if key not in SAFE_KEYS:
                    return f"err(клавиша не разрешена: {key})"
                before = self.frame_hash()
                pyautogui.press(key)
                time.sleep(0.15)
                changed = before != self.frame_hash()
                self.last_action_verified = changed
                return f"press({key};{'changed' if changed else 'unchanged'})"

            if act == "hotkey":
                raw_keys = action.get("keys") or []
                if not isinstance(raw_keys, list):
                    return "err(keys должно быть списком)"
                keys = [str(k).strip().lower() for k in raw_keys if str(k).strip()]
                if not keys or frozenset(keys) not in SAFE_HOTKEYS:
                    return "err(комбинация клавиш не разрешена)"
                before = self.frame_hash()
                pyautogui.hotkey(*keys)
                time.sleep(0.2)
                changed = before != self.frame_hash()
                self.last_action_verified = changed
                return f"hotkey({'+'.join(keys)};{'changed' if changed else 'unchanged'})"

            if act == "scroll":
                direction = str(action.get("direction", "")).strip().lower()
                if direction not in {"up", "down"}:
                    return "err(direction должно быть up или down)"
                try:
                    amount = int(action.get("amount", 3))
                except (TypeError, ValueError):
                    return "err(amount должно быть числом)"
                if not 1 <= amount <= 10:
                    return "err(amount должно быть от 1 до 10)"
                before = self.frame_hash()
                pyautogui.scroll(amount if direction == "up" else -amount)
                time.sleep(0.25)
                changed = before != self.frame_hash()
                self.last_action_verified = changed
                return f"scroll({direction};{'changed' if changed else 'unchanged'})"

            if act == "navigate":
                url = action.get("url", "")
                if not isinstance(url, str):
                    return "err(некорректный url)"
                return self.navigate(url, bool(action.get("new_tab", False)))

            if act == "media":
                return self.media_key(str(action.get("key", "playpause")))

            if act == "find":
                text = action.get("text", "")
                if not isinstance(text, str):
                    return "err(некорректный text)"
                return self.browser_find(text)

            return f"err(неизвестное действие {act})"
        except Exception as e:
            self.last_action_verified = False
            return f"err({type(e).__name__}: {e})"

    @staticmethod
    def _paste_unicode(text: str) -> None:
        import tkinter as tk

        root = tk.Tk()
        try:
            root.withdraw()
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.05)
            root.update()
        finally:
            root.destroy()
