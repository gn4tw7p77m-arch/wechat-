from __future__ import annotations

import re
from dataclasses import dataclass

from settings import AppSettings
from wechat_window import WeChatWindow


try:
    import pyautogui
except Exception:  # pragma: no cover
    pyautogui = None


@dataclass
class ChatLine:
    role: str
    text: str
    y: float


class ChatOCR:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._engine = None
        self._engine_error = ""

    @property
    def engine_error(self) -> str:
        return self._engine_error

    def capture_and_read(self, wechat: WeChatWindow) -> tuple[str, object | None]:
        image = self.capture(wechat)
        if image is None:
            return "", None
        return self.read_image(image), image

    def capture(self, wechat: WeChatWindow):
        if pyautogui is None:
            self._engine_error = "缺少 pyautogui，无法截图。"
            return None
        area = self.settings.chat_area
        left = wechat.rect.left + int(wechat.rect.width * area.x_left)
        top = wechat.rect.top + int(wechat.rect.height * area.y_top)
        right = wechat.rect.left + int(wechat.rect.width * area.x_right)
        bottom = wechat.rect.top + int(wechat.rect.height * area.y_bottom)
        width = max(1, right - left)
        height = max(1, bottom - top)
        try:
            return pyautogui.screenshot(region=(left, top, width, height))
        except Exception as exc:
            self._engine_error = f"截图失败：{exc}"
            return None

    def read_image(self, image) -> str:
        results = self._recognize(image)
        if not results:
            return ""
        lines = self._to_chat_lines(results, image.width)
        recent = lines[-10:]
        return "\n".join(f"[{item.role}] {item.text}" for item in recent if item.text.strip())

    def _recognize(self, image) -> list[dict]:
        engine = self._get_engine()
        if engine is None:
            return []
        try:
            raw = engine(self._prepare_image(image))
        except Exception as exc:
            self._engine_error = f"OCR 识别失败：{exc}"
            return []
        return self._normalize_ocr_result(raw)

    @staticmethod
    def _prepare_image(image):
        try:
            import numpy as np

            return np.array(image.convert("RGB"))
        except Exception:
            return image

    def _get_engine(self):
        if self._engine is not None:
            return self._engine
        try:
            from rapidocr_onnxruntime import RapidOCR

            ocr = RapidOCR()
            self._engine = lambda image: ocr(image)
            return self._engine
        except Exception:
            pass
        try:
            from rapidocr import RapidOCR

            ocr = RapidOCR()
            self._engine = lambda image: ocr(image)
            return self._engine
        except Exception as exc:
            self._engine_error = (
                "未安装 RapidOCR。请运行 pip install rapidocr-onnxruntime，"
                f"或查看 requirements.txt。详细：{exc}"
            )
            return None

    @staticmethod
    def _normalize_ocr_result(raw) -> list[dict]:
        if isinstance(raw, tuple):
            raw = raw[0]
        items: list[dict] = []
        for entry in raw or []:
            try:
                box, text = entry[0], str(entry[1]).strip()
                score = float(entry[2]) if len(entry) > 2 else 1.0
            except Exception:
                continue
            if not text or score < 0.25 or _is_noise_text(text):
                continue
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            items.append(
                {
                    "text": text,
                    "x": sum(xs) / len(xs),
                    "left": min(xs),
                    "right": max(xs),
                    "y": sum(ys) / len(ys),
                }
            )
        return items

    @staticmethod
    def _to_chat_lines(items: list[dict], image_width: int) -> list[ChatLine]:
        items = sorted(items, key=lambda item: item["y"])
        merged: list[dict] = []
        for item in items:
            text = item["text"].strip()
            if _is_noise_text(text):
                continue
            if merged and abs(item["y"] - merged[-1]["y"]) < 18:
                if item["x"] < merged[-1]["x"]:
                    merged[-1]["text"] = f"{text} {merged[-1]['text']}"
                else:
                    merged[-1]["text"] = f"{merged[-1]['text']} {text}"
                merged[-1]["y"] = (merged[-1]["y"] + item["y"]) / 2
                merged[-1]["x"] = (merged[-1]["x"] + item["x"]) / 2
                merged[-1]["left"] = min(float(merged[-1].get("left", merged[-1]["x"])), float(item.get("left", item["x"])))
                merged[-1]["right"] = max(float(merged[-1].get("right", merged[-1]["x"])), float(item.get("right", item["x"])))
            else:
                merged.append(dict(item))

        lines: list[ChatLine] = []
        for item in merged:
            left_edge = float(item.get("left", item["x"]))
            role = "我" if left_edge > image_width * 0.52 else "对方"
            text = re.sub(r"\s+", " ", item["text"]).strip()
            if text and not _is_noise_text(text):
                lines.append(ChatLine(role=role, text=text, y=item["y"]))
        return _merge_wrapped_chat_lines(lines)


def _is_noise_text(text: str) -> bool:
    cleaned = text.strip().replace("”", '"').replace("“", '"')
    if re.fullmatch(r"[\d:：/\-\s]+", cleaned):
        return True
    if re.fullmatch(r"(今天|昨天|前天)?\s*\d{1,2}[:：]\d{2}", cleaned):
        return True
    if re.fullmatch(r"(上午|下午|晚上|凌晨)?\s*\d{1,2}[:：]\d{2}", cleaned):
        return True
    if re.fullmatch(r"\d{1,3}\s*['\"]", cleaned):
        return True
    if re.fullmatch(r"[\(\[]?\d{1,3}\s*秒[\)\]]?", cleaned):
        return True
    return False


def _merge_wrapped_chat_lines(lines: list[ChatLine]) -> list[ChatLine]:
    merged: list[ChatLine] = []
    for line in lines:
        if merged and _looks_like_wrapped_continuation(merged[-1], line):
            merged[-1] = ChatLine(
                role=merged[-1].role,
                text=f"{merged[-1].text}{line.text}",
                y=line.y,
            )
            continue
        merged.append(line)
    return merged


def _looks_like_wrapped_continuation(previous: ChatLine, current: ChatLine) -> bool:
    if previous.role != current.role:
        return False
    gap = current.y - previous.y
    if gap <= 0 or gap > 34:
        return False
    if previous.text.endswith(("，", "、", "；", "：", ",")):
        return True
    return len(previous.text) >= 18 or len(current.text) >= 18
