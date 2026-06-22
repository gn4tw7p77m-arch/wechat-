from __future__ import annotations

import re
import zipfile
import json
import csv
import html
import importlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from memory import StyleMemory


@dataclass(frozen=True)
class ChatTurn:
    speaker: str
    text: str


def parse_ab_chat_text(text: str) -> list[ChatTurn]:
    turns: list[ChatTurn] = []
    current_speaker = ""
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_speaker, current_lines
        body = "\n".join(line.strip() for line in current_lines if line.strip()).strip()
        if current_speaker and body:
            turns.append(ChatTurn(current_speaker, body))
        current_speaker = ""
        current_lines = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^([AB])\s*[:：]\s*(.*)$", line, re.I)
        if match:
            flush()
            current_speaker = match.group(1).upper()
            current_lines = [match.group(2).strip()]
            continue
        if current_speaker:
            current_lines.append(line)
    flush()
    return turns


def parse_wechatbak_txt(text: str, own_names: Iterable[str] = ("我",)) -> list[ChatTurn]:
    own = {name.strip() for name in own_names if name and name.strip()}
    turns: list[ChatTurn] = []
    current_speaker = ""
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_speaker, current_lines
        body = "\n".join(line.strip() for line in current_lines if line.strip()).strip()
        if current_speaker and body:
            turns.append(ChatTurn(current_speaker, body))
        current_speaker = ""
        current_lines = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("WechatBakTool") or line.startswith("===") or line.startswith("导出时间"):
            continue
        match = re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s*\|\s*([^:：|]{1,80})[:：]\s*(.*)$", line)
        if match:
            flush()
            sender = match.group(1).strip()
            current_speaker = "B" if sender in own else "A"
            current_lines = [match.group(2).strip()]
            continue
        if current_speaker:
            current_lines.append(line)
    flush()
    return turns


def parse_message_rows(rows: Iterable[dict[str, object]], own_names: Iterable[str] = ("我",)) -> list[ChatTurn]:
    own = {name.strip() for name in own_names if name and name.strip()}
    turns: list[ChatTurn] = []
    for row in rows:
        lowered = {str(key).strip().lower(): value for key, value in row.items()}
        sender = _first_value(lowered, ["sender", "发送人", "昵称", "nickname", "name", "from", "talker"])
        content = _first_value(lowered, ["content", "消息", "内容", "文字消息", "text", "message", "strcontent"])
        if not content:
            continue
        speaker = "B" if str(sender).strip() in own else "A"
        turns.append(ChatTurn(speaker, str(content).strip()))
    return turns


def extract_reply_examples(turns: Iterable[ChatTurn], assistant_speaker: str = "B") -> list[dict[str, str]]:
    items = list(turns)
    examples: list[dict[str, str]] = []
    for index, turn in enumerate(items):
        if turn.speaker != assistant_speaker:
            continue
        reply = _clean_training_text(turn.text)
        if not _is_useful_reply(reply):
            continue
        cue = _build_cue(items[max(0, index - 8) : index])
        if not cue:
            continue
        examples.append(
            {
                "partner": "聊天记录训练",
                "cue": cue,
                "reply": reply,
                "source": "chat_zip_training",
            }
        )
    return examples


def extract_phrasebook_examples(rows: Iterable[dict[str, object]], source: str = "chat_zip_training") -> list[dict[str, str]]:
    examples: list[dict[str, str]] = []
    for row in rows:
        normalized = {_normalize_column_name(str(key)): value for key, value in row.items()}
        reply = _first_normalized_value(
            normalized,
            [
                "话术内容必填",
                "话术内容",
                "回复内容",
                "回复",
                "答案",
                "内容",
                "message",
                "reply",
            ],
        )
        reply = _clean_training_text(reply)
        if not _is_useful_reply(reply):
            continue

        cue_parts = [
            _first_normalized_value(normalized, ["一级分类必填", "一级分类", "分类", "category"]),
            _first_normalized_value(normalized, ["二级分类选填", "二级分类", "子分类", "subcategory"]),
            _first_normalized_value(normalized, ["话术标题选填", "话术标题", "标题", "场景", "问题", "关键词", "title"]),
        ]
        cue = " / ".join(part for part in (_clean_training_text(item) for item in cue_parts) if part)
        if not cue:
            cue = reply[:40]
        examples.append(
            {
                "partner": "话术库训练",
                "cue": cue,
                "reply": reply,
                "source": source,
            }
        )
    return examples


def import_chat_zip_to_memory(zip_path: Path | str, memory: StyleMemory, max_examples: int = 3000) -> dict[str, int]:
    path = Path(zip_path)
    all_examples: list[dict[str, str]] = []
    files = 0
    turns_count = 0

    for name, raw in _iter_export_files(path):
        turns = _parse_export_file(name, raw, own_names=("我",))
        files += 1
        if turns:
            turns_count += len(turns)
            all_examples.extend(extract_reply_examples(turns))
            continue
        phrasebook_examples = _parse_phrasebook_file(name, raw, "chat_zip_training")
        if phrasebook_examples:
            turns_count += len(phrasebook_examples)
            all_examples.extend(phrasebook_examples)
        else:
            files -= 1

    selected = _dedupe_examples(all_examples)[:max_examples]
    memory.load()
    memory.examples = [item for item in memory.examples if item.get("source") != "chat_zip_training"]
    memory.learn_from_training_examples(selected)
    return {"files": files, "turns": turns_count, "examples": len(selected)}


def import_wechat_exports_to_memory(
    source_path: Path | str,
    memory: StyleMemory,
    max_examples: int = 3000,
    own_names: Iterable[str] = ("我",),
) -> dict[str, int]:
    path = Path(source_path)
    all_examples: list[dict[str, str]] = []
    files = 0
    turns_count = 0

    for name, raw in _iter_export_files(path):
        turns = _parse_export_file(name, raw, own_names)
        files += 1
        if turns:
            turns_count += len(turns)
            for item in extract_reply_examples(turns):
                item["source"] = "wechat_export_training"
                all_examples.append(item)
            continue
        phrasebook_examples = _parse_phrasebook_file(name, raw, "wechat_export_training")
        if phrasebook_examples:
            turns_count += len(phrasebook_examples)
            all_examples.extend(phrasebook_examples)
        else:
            files -= 1

    selected = _dedupe_examples(all_examples)[:max_examples]
    memory.load()
    memory.examples = [item for item in memory.examples if item.get("source") != "wechat_export_training"]
    memory.learn_from_training_examples(selected)
    return {"files": files, "turns": turns_count, "examples": len(selected)}


def _decode_chat_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _iter_export_files(path: Path) -> Iterable[tuple[str, bytes]]:
    supported = {".txt", ".md", ".csv", ".tsv", ".json", ".docx", ".xlsx", ".xls", ".html", ".htm"}
    if path.is_dir():
        for item in path.rglob("*"):
            if item.is_file() and item.suffix.lower() in supported:
                yield item.name, item.read_bytes()
        return
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if Path(name).suffix.lower() in supported:
                    yield name, archive.read(name)
        return
    if path.is_file() and path.suffix.lower() in supported:
        yield path.name, path.read_bytes()


def _parse_export_file(name: str, raw: bytes, own_names: Iterable[str]) -> list[ChatTurn]:
    suffix = Path(name).suffix.lower()
    text = _decode_chat_bytes(raw)
    if suffix in {".txt", ".md"}:
        turns = parse_wechatbak_txt(text, own_names)
        return turns or parse_ab_chat_text(text)
    if suffix in {".html", ".htm"}:
        html_text = _html_text(text)
        turns = parse_wechatbak_txt(html_text, own_names)
        return turns or parse_ab_chat_text(html_text)
    if suffix == ".csv":
        rows = list(csv.DictReader(text.splitlines()))
        return parse_message_rows(rows, own_names)
    if suffix == ".tsv":
        rows = list(csv.DictReader(text.splitlines(), delimiter="\t"))
        return parse_message_rows(rows, own_names)
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(data, dict):
            data = data.get("messages") or data.get("data") or []
        if isinstance(data, list):
            return parse_message_rows([item for item in data if isinstance(item, dict)], own_names)
    if suffix == ".docx":
        return parse_ab_chat_text(_docx_text(raw))
    if suffix == ".xlsx":
        xlsx_text = _xlsx_text(raw)
        turns = parse_ab_chat_text(xlsx_text)
        if turns:
            return turns
        rows = list(csv.DictReader(xlsx_text.splitlines()))
        return parse_message_rows(rows, own_names)
    if suffix == ".xls":
        xls_text = _xls_text(raw)
        turns = parse_ab_chat_text(xls_text)
        if turns:
            return turns
        rows = list(csv.DictReader(xls_text.splitlines()))
        return parse_message_rows(rows, own_names)
    return []


def _parse_phrasebook_file(name: str, raw: bytes, source: str) -> list[dict[str, str]]:
    return extract_phrasebook_examples(_table_rows_from_export(name, raw), source=source)


def _table_rows_from_export(name: str, raw: bytes) -> list[dict[str, object]]:
    suffix = Path(name).suffix.lower()
    if suffix == ".csv":
        return list(csv.DictReader(_decode_chat_bytes(raw).splitlines()))
    if suffix == ".tsv":
        return list(csv.DictReader(_decode_chat_bytes(raw).splitlines(), delimiter="\t"))
    if suffix == ".json":
        try:
            data = json.loads(_decode_chat_bytes(raw))
        except json.JSONDecodeError:
            return []
        if isinstance(data, dict):
            data = data.get("messages") or data.get("data") or data.get("rows") or []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    if suffix == ".xlsx":
        return list(csv.DictReader(_xlsx_text(raw).splitlines()))
    if suffix == ".xls":
        return list(csv.DictReader(_xls_text(raw).splitlines()))
    return []


def _html_text(text: str) -> str:
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
    text = re.sub(r"(?i)</\s*(p|div|li|tr|h[1-6])\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def _docx_text(raw: bytes) -> str:
    lines: list[str] = []
    with zipfile.ZipFile(_bytes_path(raw)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
    for paragraph in re.findall(r"<w:p\b.*?</w:p>", xml, re.S):
        parts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", paragraph, re.S)
        text = html.unescape("".join(parts)).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _xlsx_text(raw: bytes) -> str:
    rows_out: list[str] = []
    with zipfile.ZipFile(_bytes_path(raw)) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_xml = archive.read("xl/sharedStrings.xml").decode("utf-8", errors="ignore")
            for item in re.findall(r"<si\b.*?</si>", shared_xml, re.S):
                parts = re.findall(r"<t[^>]*>(.*?)</t>", item, re.S)
                shared.append(html.unescape("".join(parts)).strip())
        sheet_names = sorted(name for name in archive.namelist() if name.startswith("xl/worksheets/") and name.endswith(".xml"))
        for sheet_name in sheet_names:
            sheet_xml = archive.read(sheet_name).decode("utf-8", errors="ignore")
            for row in re.findall(r"<row\b.*?</row>", sheet_xml, re.S):
                values: list[str] = []
                for cell in re.findall(r"<c\b(.*?)</c>", row, re.S):
                    attr, body = cell.split(">", 1) if ">" in cell else ("", cell)
                    value_match = re.search(r"<v>(.*?)</v>", body, re.S)
                    inline_match = re.search(r"<t[^>]*>(.*?)</t>", body, re.S)
                    value = ""
                    if value_match:
                        raw_value = html.unescape(value_match.group(1).strip())
                        if 't="s"' in attr:
                            try:
                                value = shared[int(raw_value)]
                            except Exception:
                                value = raw_value
                        else:
                            value = raw_value
                    elif inline_match:
                        value = html.unescape(inline_match.group(1).strip())
                    if value:
                        values.append(value)
                if values:
                    rows_out.append(",".join(values))
    return "\n".join(rows_out)


def _xls_text(raw: bytes) -> str:
    try:
        xlrd = _ensure_package_import("xlrd", "xlrd>=2.0.1")
    except Exception as exc:
        raise RuntimeError(
            "当前环境缺少 xlrd，程序已尝试自动安装但失败，无法读取 .xls 文件。"
            "请确认网络可用，或重新打开桌面启动程序后再导入。"
        ) from exc
    workbook = xlrd.open_workbook(file_contents=raw)
    lines: list[str] = []
    for sheet in workbook.sheets():
        for row_index in range(sheet.nrows):
            values = []
            for col_index in range(sheet.ncols):
                value = sheet.cell_value(row_index, col_index)
                if value is None:
                    continue
                text = str(value).strip()
                if text.endswith(".0"):
                    text = text[:-2]
                if text:
                    values.append(text)
            if values:
                lines.append(",".join(values))
    return "\n".join(lines)


def _ensure_package_import(module_name: str, package_spec: str):
    try:
        return importlib.import_module(module_name)
    except ImportError:
        if getattr(sys, "frozen", False):
            raise
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", package_spec],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        importlib.invalidate_caches()
        return importlib.import_module(module_name)


def _bytes_path(raw: bytes):
    import io

    return io.BytesIO(raw)


def _first_value(row: dict[str, object], keys: list[str]) -> str:
    for key in keys:
        value = row.get(key.lower())
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _first_normalized_value(row: dict[str, object], keys: list[str]) -> str:
    for key in keys:
        value = row.get(_normalize_column_name(key))
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _normalize_column_name(name: str) -> str:
    return re.sub(r"[\s:：()（）【】\[\]、，,。.!！?？]+", "", name).lower()


def _build_cue(previous_turns: list[ChatTurn]) -> str:
    useful = []
    for turn in previous_turns[-8:]:
        text = _clean_training_text(turn.text)
        if not text or _is_media_only(text):
            continue
        role = "对方" if turn.speaker == "A" else "我"
        useful.append(f"[{role}] {text}")
    return "\n".join(useful)


def _clean_training_text(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def _is_useful_reply(text: str) -> bool:
    if not text or _is_media_only(text):
        return False
    if len(text) < 2 or len(text) > 1000:
        return False
    noisy_markers = ["我已经添加了你", "朋友圈", "系统消息", "有看到消息吗", "看到消息了吗"]
    return not any(marker in text for marker in noisy_markers)


def _is_media_only(text: str) -> bool:
    return bool(re.fullmatch(r"[【\[]?(产品图片|图片|视频|语音|表情|链接)[】\]]?", text.strip()))


def _dedupe_examples(examples: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in examples:
        key = re.sub(r"\W+", "", f"{item.get('cue', '')}{item.get('reply', '')}")
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Import chat records into local style memory.")
    parser.add_argument("path", help="Zip/txt/csv/json file or folder containing chat records.")
    parser.add_argument("--max-examples", type=int, default=3000)
    parser.add_argument("--format", choices=["ab_zip", "wechat_export"], default="wechat_export")
    parser.add_argument("--own-name", action="append", default=["我"], help="Sender name treated as yourself.")
    args = parser.parse_args()

    if args.format == "ab_zip":
        stats = import_chat_zip_to_memory(Path(args.path), StyleMemory(), args.max_examples)
    else:
        stats = import_wechat_exports_to_memory(Path(args.path), StyleMemory(), args.max_examples, args.own_name)
    print(f"files={stats['files']} turns={stats['turns']} examples={stats['examples']}")
