from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from io import BytesIO

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

from settings import AppSettings


@dataclass
class VisibleContent:
    message_type: str = "text"
    summary: str = ""
    confidence: str = "low"
    source: str = "screen_ocr"
    should_skip_reply: bool = False


def infer_visible_content_from_context(context: str) -> VisibleContent:
    last = _last_other_text(context)
    if not last:
        return VisibleContent(message_type="unknown", summary="", confidence="low", should_skip_reply=False)
    if _looks_like_sticker(last):
        return VisibleContent(
            message_type="sticker",
            summary="识别为表情包或贴图，没有实际文字问题，默认不回复。",
            confidence="medium",
            should_skip_reply=True,
        )
    if _has_url(last):
        return VisibleContent(
            message_type="link",
            summary=f"链接消息：{_strip_url_tail(last)}。只根据聊天窗口可见文字理解，不打开链接。",
            confidence="medium",
            should_skip_reply=False,
        )
    if _looks_like_card(context):
        return VisibleContent(
            message_type="card",
            summary=f"卡片/公众号预览可见内容：{last}",
            confidence="medium",
            should_skip_reply=False,
        )
    if _looks_like_image_placeholder(last):
        return VisibleContent(
            message_type="image",
            summary="疑似图片消息，OCR 未读到足够文字；需要视觉模型或人工查看。",
            confidence="low",
            should_skip_reply=True,
        )
    return VisibleContent(message_type="text", summary="", confidence="high", should_skip_reply=False)


class VisibleContentAnalyzer:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.last_error = ""

    def analyze(self, context: str, image=None) -> VisibleContent:
        self.last_error = ""
        visible = infer_visible_content_from_context(context)
        if visible.message_type in {"card", "link"}:
            return visible
        if visible.message_type == "sticker":
            return visible
        if image is None or not self.settings.api_key or self.settings.api_provider != "zhipu":
            return visible
        if not _should_call_vision(context, visible):
            return visible
        vision = self._analyze_image_with_zhipu(image, context)
        if vision.summary:
            return vision
        return visible

    def _analyze_image_with_zhipu(self, image, context: str) -> VisibleContent:
        if requests is None:
            self.last_error = "requests 组件不可用，无法调用视觉模型"
            return VisibleContent()
        try:
            image_url = _image_to_data_url(image)
            payload = {
                "model": self.settings.vision_model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "你在帮助微信回复助手理解当前聊天截图。只看截图中可见内容，不要假装打开链接或读过全文。\n"
                                    "判断最后一条对方消息类型：text/card/link/image/sticker/unknown。\n"
                                    "如果是表情包、纯贴图、无实际问题，should_skip_reply=true。\n"
                                    "如果是公众号/卡片/图片，只总结屏幕上可见标题、摘要、文字和对方意图。\n"
                                    "输出严格 JSON："
                                    '{"message_type":"card","summary":"...","confidence":"high|medium|low","should_skip_reply":false}\n'
                                    f"OCR上下文：\n{context[-1200:]}"
                                ),
                            },
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    }
                ],
                "temperature": 0.2,
                "max_tokens": 220,
            }
            response = requests.post(
                self.settings.base_url.rstrip("/") + "/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.settings.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=20,
            )
            if int(getattr(response, "status_code", 200) or 200) >= 400:
                self.last_error = f"视觉模型 HTTP {response.status_code}: {str(getattr(response, 'text', ''))[:200]}"
                return VisibleContent()
            response.raise_for_status()
            content = response.json().get("choices", [{}])[0].get("message", {}).get("content", "")
            return _parse_vision_json(str(content))
        except Exception as exc:
            self.last_error = f"视觉模型识别失败：{exc}"
            return VisibleContent()


def build_augmented_context(context: str, visible: VisibleContent) -> str:
    if not visible.summary:
        return context
    return (
        f"{context.rstrip()}\n"
        f"[可见内容理解] 类型：{visible.message_type}；置信度：{visible.confidence}；"
        f"来源：{visible.source}；{visible.summary}"
    )


def _parse_vision_json(content: str) -> VisibleContent:
    import json

    match = re.search(r"\{.*\}", content, re.S)
    if not match:
        return VisibleContent()
    try:
        data = json.loads(match.group(0))
    except Exception:
        return VisibleContent()
    message_type = str(data.get("message_type", "unknown")).strip() or "unknown"
    summary = str(data.get("summary", "")).strip()
    confidence = str(data.get("confidence", "low")).strip() or "low"
    should_skip = bool(data.get("should_skip_reply", False))
    return VisibleContent(
        message_type=message_type,
        summary=summary,
        confidence=confidence,
        source="zhipu_vision",
        should_skip_reply=should_skip,
    )


def _image_to_data_url(image) -> str:
    buffer = BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=80)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _should_call_vision(context: str, visible: VisibleContent) -> bool:
    if visible.message_type in {"image", "unknown"}:
        return True
    text = _last_other_text(context)
    if len(text) <= 4 and not _has_url(text):
        return True
    return any(marker in context for marker in ["[图片]", "[动画表情]", "公众号", "小程序", "卡片"])


def _last_other_text(context: str) -> str:
    for line in reversed((context or "").splitlines()):
        stripped = line.strip()
        if stripped.startswith("[对方]"):
            return stripped.split("]", 1)[-1].strip()
    return ""


def _has_url(text: str) -> bool:
    return bool(re.search(r"https?://|www\.", text, re.I))


def _strip_url_tail(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _looks_like_sticker(text: str) -> bool:
    cleaned = re.sub(r"\s+", "", text)
    if cleaned in {"[表情]", "[动画表情]", "[贴图]", "[图片表情]", "表情", "动画表情"}:
        return True
    if len(cleaned) <= 6 and any(mark in cleaned for mark in ["😂", "🤣", "😭", "😅", "👍", "🙏"]):
        return True
    return False


def _looks_like_image_placeholder(text: str) -> bool:
    cleaned = re.sub(r"\s+", "", text)
    return cleaned in {"[图片]", "图片", "[照片]", "照片"}


def _looks_like_card(context: str) -> bool:
    markers = ["公众号", "小程序", "发布", "阅读", "招聘", "岗位", "五险", "一金", "链接卡片"]
    return sum(1 for marker in markers if marker in context) >= 2
