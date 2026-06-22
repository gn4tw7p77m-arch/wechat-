from __future__ import annotations

import hashlib
import re
import sys
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from queue import Empty, Queue

from chat_training import import_chat_zip_to_memory
from capture_ocr import ChatOCR
from float_ui import ReplyAssistantUI
from memory import StyleMemory
from reply_engine import ReplyEngine, latest_meaningful_message, select_best_reply_for_context, unreplied_other_messages
from sender import WeChatSender
from settings import AppSettings
from visible_content import VisibleContentAnalyzer, build_augmented_context
from wechat_window import WeChatWindow, WeChatWindowDetector


MSG = {
    "waiting": "\u7b49\u5f85\u5fae\u4fe1\u804a\u5929\u7a97\u53e3...",
    "no_key": "\u5df2\u542f\u52a8\u3002\u672a\u914d\u7f6e API Key \u65f6\u4f1a\u4f7f\u7528\u672c\u5730\u5907\u7528\u56de\u590d\u3002",
    "idle_partner": "\u7b49\u5f85\u5fae\u4fe1\u804a\u5929\u7a97\u53e3",
    "idle_status": "\u8bf7\u6253\u5f00\u5fae\u4fe1\u5e76\u70b9\u8fdb\u4e00\u4e2a\u804a\u5929",
    "current": "\u5f53\u524d\u804a\u5929\uff1a{title}",
    "manual_ready": "\u5df2\u5b9a\u4f4d\u5fae\u4fe1\u3002\u70b9\u201c\u8bc6\u522b\u5f53\u524d\u804a\u5929\u201d\u751f\u6210\u56de\u590d\u3002",
    "recognizing": "\u6b63\u5728\u8bc6\u522b\u5f53\u524d\u804a\u5929...",
    "step_located": "1/5 \u5df2\u5b9a\u4f4d\u5fae\u4fe1\u804a\u5929\u7a97\u53e3\uff1a{title}",
    "step_capture": "2/5 \u6b63\u5728\u622a\u53d6\u5f53\u524d\u804a\u5929\u533a\u57df...",
    "step_ocr": "3/5 \u6b63\u5728\u8c03\u7528\u672c\u5730 OCR \u8bc6\u522b\u6c14\u6ce1\u6587\u5b57...",
    "step_clean": "4/5 \u6b63\u5728\u6e05\u7406\u65f6\u95f4\u6233\u548c\u56fe\u6807\u566a\u58f0...",
    "step_generate": "6/6 正在结合记忆和上下文生成回复...",
    "step_visible": "5/6 正在理解图片、卡片和可见标题...",
    "no_text": "\u6ca1\u6709\u8bc6\u522b\u5230\u804a\u5929\u6587\u5b57",
    "unchanged": "\u804a\u5929\u5185\u5bb9\u65e0\u53d8\u5316",
    "generating": "\u6b63\u5728\u751f\u6210\u56de\u590d...",
    "generated": "\u5df2\u751f\u6210 {count} \u6761\u56de\u590d｜来源：{source}",
    "visible_skip": "识别为表情包/纯图片且没有实际问题，已跳过回复。",
    "wait_other": "\u6700\u65b0\u6709\u6548\u6d88\u606f\u662f\u6211\u65b9\u53d1\u51fa\uff0c\u5df2\u505c\u6b62\u81ea\u52a8\u56de\u590d\uff0c\u7b49\u5f85\u5bf9\u65b9\u4e0b\u4e00\u6761\u6d88\u606f\u3002",
    "monitor_error": "\u76d1\u63a7\u5f02\u5e38\uff1a{error}",
    "no_window": "\u8bf7\u5148\u70b9\u8fdb\u4e00\u4e2a\u5fae\u4fe1\u804a\u5929",
    "no_context": "\u8fd8\u6ca1\u6709\u8bc6\u522b\u5230\u804a\u5929\u5185\u5bb9",
    "regenerating": "\u6b63\u5728\u91cd\u65b0\u751f\u6210...",
    "auto_on": "\u5df2\u5f00\u542f\u81ea\u52a8\u8bc6\u522b\u3002\u5207\u6362\u804a\u5929\u540e\u4f1a\u81ea\u52a8\u751f\u6210\u3002",
    "auto_off": "\u5df2\u5173\u95ed\u81ea\u52a8\u8bc6\u522b\u3002\u8bf7\u624b\u52a8\u70b9\u51fb\u8bc6\u522b\u6309\u94ae\u3002",
    "training_on": "\u5df2\u5f00\u542f\u8bad\u7ec3\u6a21\u5f0f\uff1a\u5c06\u6301\u7eed\u5b66\u4e60\u4e0a\u4e0b\u6587\u548c\u4f60\u53d1\u51fa\u7684\u56de\u590d\uff0c\u4e0d\u4f1a\u81ea\u52a8\u53d1\u9001\u3002",
    "training_off": "\u5df2\u5173\u95ed\u8bad\u7ec3\u6a21\u5f0f\u3002",
    "training_learned": "\u8bad\u7ec3\u6a21\u5f0f\u5df2\u5b66\u4e60\u5f53\u524d\u804a\u5929\u4e0a\u4e0b\u6587\u548c\u6211\u65b9\u56de\u590d\u3002",
    "managed_on": "\u5df2\u5f00\u542f\u5168\u6258\u7ba1\uff1a\u751f\u6210\u540e\u4f1a\u5148\u5ba1\u6838\u8bed\u5883\uff0c\u518d\u81ea\u52a8\u53d1\u9001\u6700\u5408\u9002\u7684\u4e00\u6761\u3002",
    "managed_off": "\u5df2\u5173\u95ed\u5168\u6258\u7ba1\u3002",
    "auto_sending": "\u5168\u6258\u7ba1\u5ba1\u6838\u540e\u9009\u4e2d\uff1a{text}",
    "api_failed_stop_send": "接口未生效，已停止全托管自动发送。请先检查 API Key、额度、模型名或 Base URL。",
    "no_send_window": "\u6ca1\u6709\u53ef\u53d1\u9001\u7684\u5fae\u4fe1\u7a97\u53e3",
    "training_imported": "训练包已导入：{files} 个文件，{turns} 轮对话，写入 {examples} 条长期记忆样例。",
}


class WeChatStyleReplyAssistant:
    def __init__(self) -> None:
        self.settings = AppSettings().load()
        self.memory = StyleMemory().load()
        self.detector = WeChatWindowDetector()
        self.ocr = ChatOCR(self.settings)
        self.visible_analyzer = VisibleContentAnalyzer(self.settings)
        self.engine = ReplyEngine(self.settings, self.memory)
        self.sender = WeChatSender()
        self.queue: Queue[tuple[str, object]] = Queue()
        self.current_window: WeChatWindow | None = None
        self.current_context = ""
        self.current_hash = ""
        self.last_capture = 0.0
        self.processing = False
        self.running = True
        self.progress_steps: list[str] = []
        self.last_auto_reply_signature = ""
        self.pending_auto_reply_signature = ""
        self.handled_auto_reply_signatures: set[str] = set()
        self.managed_send_inflight = False
        self.managed_waiting_for_own_echo = False
        self.last_managed_sent_text = ""
        self.managed_last_handled_turn_messages: list[str] = []
        self.managed_last_handled_turn_key = ""
        self.managed_last_sent_at = 0.0
        self.managed_last_handled_partner = ""
        self.last_window_key = ""
        self.last_snap_geometry = ""
        self.ui = ReplyAssistantUI(
            self.settings,
            {
                "settings": self._open_settings,
                "recognize": self._recognize_current,
                "training_changed": self._training_changed,
                "auto_changed": self._auto_changed,
                "managed_changed": self._managed_changed,
                "source_mode_changed": self._source_mode_changed,
                "regenerate": self._regenerate,
                "send": self._send,
                "import_training_zip": self._import_training_zip,
            },
        )

    def start(self) -> None:
        self.ui.set_status(MSG["waiting"] if self.settings.api_key else MSG["no_key"])
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self.ui.root.after(250, self._ui_loop)
        self.ui.mainloop()
        self.running = False

    def _monitor_loop(self) -> None:
        while self.running:
            try:
                wechat = self.detector.foreground_chat()
                if not wechat and (
                    self.settings.auto_recognize or self.settings.training_mode or self.settings.managed_auto_reply
                ):
                    wechat = self.detector.any_chat_window()
                if not wechat:
                    self.queue.put(("idle", None))
                    time.sleep(self.settings.poll_interval_ms / 1000)
                    continue

                self.current_window = wechat
                window_key = _window_key(wechat)
                if window_key != self.last_window_key:
                    self.last_window_key = window_key
                    self.current_hash = ""
                    self.last_capture = 0.0
                self.queue.put(("window", wechat))
                if self.settings.managed_auto_reply and self.managed_send_inflight:
                    time.sleep(self.settings.poll_interval_ms / 1000)
                    continue
                if self.settings.auto_recognize or self.settings.training_mode:
                    now = time.time()
                    if now - self.last_capture >= self.settings.capture_cooldown_seconds:
                        self.last_capture = now
                        self._process_window(wechat, force=False)
            except Exception as exc:
                self.queue.put(("status", MSG["monitor_error"].format(error=exc)))
            time.sleep(self.settings.poll_interval_ms / 1000)

    def _process_window(self, wechat: WeChatWindow, force: bool) -> None:
        if self.processing:
            return
        if self.settings.managed_auto_reply and self.managed_send_inflight and not force:
            return
        self.processing = True
        training_only = self.settings.training_mode and not self.settings.auto_recognize and not self.settings.managed_auto_reply and not force
        try:
            self.queue.put(("progress_clear", None))
            self._progress(MSG["step_located"].format(title=wechat.title))
            if _should_clear_replies_before_capture(force, training_only):
                self.queue.put(("clear_replies", None))
            self._progress(MSG["step_capture"])
            image = self.ocr.capture(wechat)
            if image is None:
                self.queue.put(("status", self.ocr.engine_error or MSG["no_text"]))
                return
            self._progress(MSG["step_ocr"])
            context = self.ocr.read_image(image)
            self._progress(MSG["step_clean"])
            if not context.strip():
                self._progress(MSG["step_visible"])
                visible = self.visible_analyzer.analyze("", image)
                if visible.should_skip_reply:
                    context = build_augmented_context("[对方] [图片]", visible)
                    self.current_context = context
                    self.queue.put(("context", context))
                    self.queue.put(("clear_replies", None))
                    self.queue.put(("status", MSG["visible_skip"]))
                    return
                if visible.summary:
                    context = build_augmented_context("[对方] [图片]", visible)
                else:
                    msg = self.visible_analyzer.last_error or self.ocr.engine_error or MSG["no_text"]
                    self.queue.put(("status", msg))
                    return
            else:
                self._progress(MSG["step_visible"])
                visible = self.visible_analyzer.analyze(context, image)
            if visible.should_skip_reply:
                self.current_context = build_augmented_context(context, visible)
                self.queue.put(("context", self.current_context))
                self.queue.put(("clear_replies", None))
                self.queue.put(("status", MSG["visible_skip"]))
                return
            context = build_augmented_context(context, visible)
            digest = hashlib.sha1(f"{wechat.title}\n{context}".encode("utf-8")).hexdigest()
            if not force and self.current_context and _contexts_are_same_or_similar(self.current_context, context):
                self.current_hash = digest
                self.queue.put(("status", MSG["unchanged"]))
                return
            if not force and digest == self.current_hash:
                self.queue.put(("status", MSG["unchanged"]))
                return
            self.current_hash = digest
            self.current_context = context
            if _should_learn_observed_chat(self.settings.training_mode, self.settings.managed_auto_reply):
                self.memory.learn_from_chat_text(context)
            self.queue.put(("context", context))
            if training_only:
                self.queue.put(("status", MSG["training_learned"]))
                return
            if self.settings.managed_auto_reply and self.managed_last_handled_partner != wechat.title:
                self.managed_last_handled_turn_messages = []
                self.managed_last_handled_turn_key = ""
                self.managed_last_handled_partner = wechat.title
            if self.settings.managed_auto_reply and self.managed_waiting_for_own_echo:
                allow_generation, still_waiting = _managed_reply_gate_allows_generation(
                    context,
                    self.managed_waiting_for_own_echo,
                    self.last_managed_sent_text,
                    self.managed_last_handled_turn_messages,
                    allow_new_without_own_echo=True,
                )
                self.managed_waiting_for_own_echo = still_waiting
                if still_waiting:
                    self.queue.put(("status", MSG["wait_other"]))
                    return
                if not allow_generation:
                    self.queue.put(("status", MSG["wait_other"]))
                    return
            latest_role, _latest_text = latest_meaningful_message(context)
            if not _should_auto_generate_for_context(
                context,
                force=force,
                managed=self.settings.managed_auto_reply,
                handled_messages=self.managed_last_handled_turn_messages,
            ):
                self.queue.put(("status", MSG["wait_other"]))
                return
            self._progress(MSG["step_generate"])
            target_turn = _current_unreplied_turn(context)
            replies = self.engine.generate(context, wechat.title, target_turn=target_turn)
            self.queue.put(("replies", replies))
            self.queue.put(("reply_source", self._reply_source_label()))
            self.queue.put(("status", self._generated_status(len(replies))))
            self._maybe_managed_send(context, replies)
        finally:
            self.processing = False

    def _generated_status(self, count: int) -> str:
        status = MSG["generated"].format(count=count, source=self.engine.last_source)
        if self.engine.last_error:
            status += f"；接口提示：{self.engine.last_error}"
        return status

    def _reply_source_label(self) -> str:
        label = f"来源：{self.engine.last_source}"
        if self.engine.last_error:
            label += "｜接口未生效"
        return label

    def _ui_loop(self) -> None:
        while True:
            try:
                kind, data = self.queue.get_nowait()
            except Empty:
                break

            if kind == "idle":
                self.ui.set_partner(MSG["idle_partner"])
                self.ui.set_status(MSG["idle_status"])
            elif kind == "window" and isinstance(data, WeChatWindow):
                self.ui.set_partner(MSG["current"].format(title=data.title))
                if not self.settings.auto_recognize:
                    self.ui.set_status(MSG["manual_ready"])
                self.last_snap_geometry = _snap_geometry_if_changed(
                    self.ui.root,
                    self.detector.snap_geometry(data, self.ui.root.winfo_width(), self.ui.root.winfo_height()),
                    self.last_snap_geometry,
                )
            elif kind == "status":
                self.ui.set_status(str(data))
            elif kind == "progress":
                self.ui.set_status(str(data))
                self.ui.set_progress(list(self.progress_steps))
            elif kind == "progress_clear":
                self.progress_steps.clear()
                self.ui.clear_progress()
            elif kind == "context":
                self.ui.set_context(str(data))
            elif kind == "replies":
                self.ui.set_replies(list(data))
            elif kind == "reply_source":
                self.ui.set_reply_source(str(data))
            elif kind == "clear_replies":
                self.ui.clear_replies()
        if self.running:
            self.ui.root.after(250, self._ui_loop)

    def _open_settings(self) -> None:
        self.ui.show_settings_dialog()

    def _import_training_zip(self, zip_path: str) -> str:
        stats = import_chat_zip_to_memory(Path(zip_path), self.memory, max_examples=self.memory.max_examples)
        self.memory.load()
        return MSG["training_imported"].format(**stats)

    def _recognize_current(self) -> None:
        wechat = self._target_wechat_window()
        if not wechat:
            self.ui.set_status(MSG["no_window"])
            return
        self.current_window = wechat
        threading.Thread(target=lambda: self._process_window(wechat, force=True), daemon=True).start()

    def _auto_changed(self, enabled: bool) -> None:
        self.current_hash = ""
        self.last_capture = 0.0
        self.ui.set_status(MSG["auto_on"] if enabled else MSG["auto_off"])
        if enabled:
            wechat = self._target_wechat_window()
            if wechat:
                self.current_window = wechat
                threading.Thread(target=lambda: self._process_window(wechat, force=True), daemon=True).start()

    def _training_changed(self, enabled: bool) -> None:
        self.settings.training_mode = enabled
        self.settings.save()
        self.current_hash = ""
        self.last_capture = 0.0
        self.ui.set_status(MSG["training_on"] if enabled else MSG["training_off"])
        if enabled:
            wechat = self._target_wechat_window()
            if wechat:
                self.current_window = wechat
                threading.Thread(target=lambda: self._process_window(wechat, force=False), daemon=True).start()

    def _managed_changed(self, enabled: bool) -> None:
        self.settings.managed_auto_reply = enabled
        if enabled:
            self.settings.auto_recognize = True
            self.last_capture = 0.0
            self.managed_waiting_for_own_echo = False
            self.managed_last_handled_turn_messages = []
            self.managed_last_handled_turn_key = ""
            self.managed_last_sent_at = 0.0
            self.managed_last_handled_partner = ""
        self.settings.save()
        self.ui.set_status(MSG["managed_on"] if enabled else MSG["managed_off"])
        if enabled:
            self.current_hash = ""
            wechat = self._target_wechat_window()
            if wechat:
                self.current_window = wechat
                threading.Thread(target=lambda: self._process_window(wechat, force=True), daemon=True).start()
            else:
                self.ui.set_status(MSG["no_window"])

    def _source_mode_changed(self, mode: str) -> None:
        self.settings.reply_source_mode = mode if mode in {"model", "memory", "model_memory"} else "model_memory"
        self.settings.save()
        names = {"model": "大模型", "memory": "训练数据", "model_memory": "大模型+训练数据"}
        self.ui.set_status(f"回复来源已切换为：{names.get(self.settings.reply_source_mode, '大模型+训练数据')}")

    def _target_wechat_window(self) -> WeChatWindow | None:
        return _choose_target_wechat_window(
            self.detector.foreground_chat(),
            self.detector.any_chat_window(),
            self.current_window,
        )

    def _maybe_managed_send(self, context: str, replies: list[str]) -> None:
        if not self.settings.managed_auto_reply or not replies or not self.current_window:
            return
        if _managed_api_failure_blocks_send(self.settings, self.engine):
            self.queue.put(("status", MSG["api_failed_stop_send"]))
            return
        latest_role, latest_text = latest_meaningful_message(context)
        if latest_role != "对方":
            self.queue.put(("status", MSG["wait_other"]))
            return
        unreplied_messages = _current_unreplied_turn(context)
        if not unreplied_messages:
            self.queue.put(("status", MSG["wait_other"]))
            return
        if _turns_are_same_or_similar(self.managed_last_handled_turn_messages, unreplied_messages):
            self.queue.put(("status", MSG["wait_other"]))
            return
        signature = _managed_turn_signature(self.current_window.title, unreplied_messages)
        if (
            signature == self.last_auto_reply_signature
            or signature == self.pending_auto_reply_signature
            or signature in self.handled_auto_reply_signatures
            or self.managed_send_inflight
        ):
            self.queue.put(("status", MSG["wait_other"]))
            return
        selection_context = _turn_messages_to_context(unreplied_messages)
        text = _select_managed_reply(
            selection_context,
            replies,
            prefer_model_order="API" in self.engine.last_source,
        )
        if not text:
            return
        if len(unreplied_messages) == 1:
            text = _single_wechat_message(text)
        self.last_auto_reply_signature = signature
        self.pending_auto_reply_signature = signature
        self.handled_auto_reply_signatures.add(signature)
        self.managed_last_handled_turn_messages = list(unreplied_messages)
        self.managed_last_handled_turn_key = _turn_key(unreplied_messages)
        self.managed_last_handled_partner = self.current_window.title
        self.managed_last_sent_at = time.time()
        self.managed_send_inflight = True
        self.managed_waiting_for_own_echo = False
        self.last_managed_sent_text = text
        self.queue.put(("status", MSG["auto_sending"].format(text=text)))

        def delayed_send() -> None:
            try:
                time.sleep(self.settings.auto_reply_delay_seconds)
                if self.current_window:
                    ok, message = self.sender.send(self.current_window.hwnd, text)
                    if ok:
                        self.managed_waiting_for_own_echo = True
                    else:
                        self.pending_auto_reply_signature = ""
                    self.queue.put(("status", message))
            finally:
                self.managed_send_inflight = False
                if self.pending_auto_reply_signature == signature:
                    self.pending_auto_reply_signature = ""

        threading.Thread(target=delayed_send, daemon=True).start()

    def _regenerate(self) -> None:
        if not self.current_context:
            self.ui.set_status(MSG["no_context"])
            return
        self.ui.set_status(MSG["regenerating"])
        self.ui.clear_replies()

        def work() -> None:
            partner = self.current_window.title if self.current_window else ""
            replies = self.engine.generate(self.current_context, partner, target_turn=_current_unreplied_turn(self.current_context))
            self.queue.put(("replies", replies))
            self.queue.put(("reply_source", self._reply_source_label()))
            self.queue.put(("status", self._generated_status(len(replies))))

        threading.Thread(target=work, daemon=True).start()

    def _send(self, text: str, source: str = "manual_edit") -> None:
        if not self.current_window:
            self.ui.set_status(MSG["no_send_window"])
            return
        hwnd = self.current_window.hwnd
        partner = self.current_window.title
        self.ui.root.withdraw()

        def work() -> None:
            ok, message = self.sender.send(hwnd, text)
            if ok and _should_learn_sent_reply(source):
                self.memory.learn_from_sent_reply(partner, self.current_context, text, source=source)
            self.queue.put(("status", message))

        threading.Thread(target=work, daemon=True).start()
        self.ui.root.after(700, self.ui.root.deiconify)

    def _progress(self, text: str) -> None:
        self.progress_steps.append(text)
        self.queue.put(("progress", text))


def main() -> None:
    if "--self-check" in sys.argv:
        from self_check import run_self_check

        run_self_check()
        return
    if "--api-check" in sys.argv:
        from self_check import run_api_check

        run_api_check()
        return
    WeChatStyleReplyAssistant().start()


def _current_unreplied_turn(context: str) -> list[str]:
    return unreplied_other_messages(context)


def _turn_messages_to_context(messages: list[str]) -> str:
    return "\n".join(f"[对方] {message}" for message in messages if message.strip())


def _should_clear_replies_before_capture(force: bool, training_only: bool) -> bool:
    return force and not training_only


def _should_learn_sent_reply(source: str) -> bool:
    return source in {"selected_candidate", "manual_edit"}


def _should_learn_observed_chat(training_only: bool, managed: bool) -> bool:
    return bool(training_only) and not managed


def _choose_target_wechat_window(
    foreground: WeChatWindow | None,
    discovered: WeChatWindow | None,
    current: WeChatWindow | None,
) -> WeChatWindow | None:
    return foreground or discovered or current


def _select_managed_reply(context: str, replies: list[str], prefer_model_order: bool = False) -> str:
    candidates = _filter_sendable_replies(context, replies)
    if not candidates:
        return ""
    if prefer_model_order:
        return candidates[0]
    return select_best_reply_for_context(context, candidates)


def _filter_sendable_replies(context: str, replies: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    context_key = _compact_for_echo_match(context)
    for reply in replies:
        text = str(reply or "").strip()
        key = _compact_for_echo_match(text)
        if not text or not key or key in seen:
            continue
        if key in context_key or context_key in key:
            continue
        result.append(text)
        seen.add(key)
    return result


def _managed_api_failure_blocks_send(settings: AppSettings, engine: ReplyEngine) -> bool:
    return bool(settings.api_key and engine.last_error and "API" not in engine.last_source)


def _managed_context_allows_generation(context: str, handled_messages: list[str] | None = None) -> bool:
    latest_role, _latest_text = latest_meaningful_message(context)
    if latest_role != "对方":
        return False
    unreplied_messages = _current_unreplied_turn(context)
    if not unreplied_messages:
        return False
    if handled_messages and _turns_are_same_or_similar(handled_messages, unreplied_messages):
        return False
    return True


def _should_auto_generate_for_context(
    context: str,
    force: bool,
    managed: bool,
    handled_messages: list[str] | None = None,
) -> bool:
    if managed:
        return _managed_context_allows_generation(context, handled_messages)
    if force:
        return True
    latest_role, _latest_text = latest_meaningful_message(context)
    return latest_role == "对方"


def _managed_reply_gate_allows_generation(
    context: str,
    waiting_for_own_echo: bool,
    last_sent_text: str,
    handled_messages: list[str] | None = None,
    allow_new_without_own_echo: bool = False,
) -> tuple[bool, bool]:
    if not waiting_for_own_echo:
        return True, False
    current_turn = _current_unreplied_turn(context)
    latest_role, _latest_text = latest_meaningful_message(context)
    if latest_role == "我":
        return False, False
    if allow_new_without_own_echo and handled_messages and _turn_has_real_new_message(handled_messages, current_turn):
        return True, False
    if not _context_has_own_echo(context, last_sent_text):
        return False, True
    if handled_messages and _turns_are_same_or_similar(handled_messages, current_turn):
        return False, True
    if handled_messages and current_turn:
        return True, False
    return _managed_context_allows_generation(context, handled_messages), False


def _turn_key(messages: list[str]) -> str:
    return "\n".join(_normalize_turn_message(message) for message in messages if _normalize_turn_message(message))


def _normalize_turn_message(text: str) -> str:
    cleaned = text.strip().lower()
    cleaned = cleaned.replace("哪儿", "哪里").replace("那儿", "那里")
    cleaned = re.sub(r"[\s\W_]+", "", cleaned)
    return cleaned


def _turns_are_same_or_similar(old_messages: list[str] | None, new_messages: list[str] | None) -> bool:
    old = [_normalize_turn_message(message) for message in (old_messages or []) if _normalize_turn_message(message)]
    new = [_normalize_turn_message(message) for message in (new_messages or []) if _normalize_turn_message(message)]
    if not old or not new or len(old) != len(new):
        return False
    return all(_messages_are_similar(left, right) for left, right in zip(old, new))


def _turn_has_real_new_message(old_messages: list[str] | None, new_messages: list[str] | None) -> bool:
    old = old_messages or []
    new = new_messages or []
    if not old or len(new) <= len(old):
        return False
    if _turns_are_same_or_similar(old, new[: len(old)]):
        tail = [_normalize_turn_message(message) for message in new[len(old) :]]
        return any(len(message) >= 2 for message in tail)
    return False


def _messages_are_similar(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if left == right or left in right or right in left:
        return True
    return SequenceMatcher(None, left, right).ratio() >= 0.78


def _contexts_are_same_or_similar(old_context: str, new_context: str) -> bool:
    old_messages = _context_role_messages(old_context)
    new_messages = _context_role_messages(new_context)
    if not old_messages or not new_messages or len(old_messages) != len(new_messages):
        return False
    for (old_role, old_text), (new_role, new_text) in zip(old_messages, new_messages):
        if old_role != new_role:
            return False
        if not _messages_are_similar(_normalize_turn_message(old_text), _normalize_turn_message(new_text)):
            return False
    return True


def _context_role_messages(context: str) -> list[tuple[str, str]]:
    messages: list[tuple[str, str]] = []
    for line in context.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("[可见内容理解]"):
            continue
        match = re.match(r"^\[([^\]]+)\]\s*(.+)$", stripped)
        if not match:
            continue
        role = _normalize_context_role(match.group(1))
        text = match.group(2).strip()
        if role and text:
            messages.append((role, text))
    return messages


def _normalize_context_role(role: str) -> str:
    cleaned = role.strip()
    if cleaned in {"对方", "瀵规柟"} or "瀵规柟" in cleaned:
        return "other"
    if cleaned in {"我", "鎴"} or cleaned.startswith("鎴") or cleaned.startswith("閹"):
        return "own"
    return ""


def _context_has_own_echo(context: str, last_sent_text: str) -> bool:
    expected = _compact_for_echo_match(last_sent_text)
    for line in context.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("[鎴") or stripped.startswith("[我")):
            continue
        actual = _compact_for_echo_match(stripped.split("]", 1)[-1] if "]" in stripped else stripped)
        if not expected:
            return bool(actual)
        if expected in actual or actual in expected:
            return True
        if len(expected) >= 8 and expected[:8] in actual:
            return True
        if len(actual) >= 8 and actual[:8] in expected:
            return True
        if SequenceMatcher(None, expected, actual).ratio() >= 0.46:
            return True
    return False


def _context_has_other_after_last_own(context: str) -> bool:
    saw_own = False
    saw_other_after_own = False
    for line in context.splitlines():
        stripped = line.strip()
        if stripped.startswith("[鎴") or stripped.startswith("[我"):
            saw_own = True
            saw_other_after_own = False
        elif stripped.startswith("[瀵规柟]") or stripped.startswith("[对方]"):
            if saw_own:
                saw_other_after_own = True
    return saw_other_after_own


def _compact_for_echo_match(text: str) -> str:
    return "".join(ch for ch in text.strip() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _window_key(wechat: WeChatWindow) -> str:
    return f"{wechat.hwnd}:{wechat.title}"


def _snap_geometry_if_changed(root, geometry: str, previous: str) -> str:
    if not geometry:
        return previous
    if _geometry_close_enough(geometry, previous):
        return previous or geometry
    root.geometry(geometry)
    return geometry


def _geometry_close_enough(current: str, previous: str) -> bool:
    if not previous:
        return False
    current_parts = _parse_geometry(current)
    previous_parts = _parse_geometry(previous)
    if not current_parts or not previous_parts:
        return current == previous
    cw, ch, cx, cy = current_parts
    pw, ph, px, py = previous_parts
    return cw == pw and ch == ph and abs(cx - px) <= 2 and abs(cy - py) <= 2


def _parse_geometry(value: str) -> tuple[int, int, int, int] | None:
    match = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", value or "")
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _single_wechat_message(text: str) -> str:
    cleaned = " ".join(part.strip() for part in text.splitlines() if part.strip())
    for separator in ["。", "！", "？", ";", "；"]:
        if separator in cleaned:
            first, _rest = cleaned.split(separator, 1)
            return (first + separator).strip()
    return cleaned.strip()


def _managed_turn_signature(title: str, unreplied_messages: list[str]) -> str:
    turn_text = "\n".join(message.strip() for message in unreplied_messages if message.strip())
    return hashlib.sha1(f"{title}\n{turn_text}".encode("utf-8")).hexdigest()

if __name__ == "__main__":
    main()
