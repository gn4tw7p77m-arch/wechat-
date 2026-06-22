import json
import sys
import types
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import chat_training
import memory as memory_module
import settings as settings_module
from chat_training import (
    extract_phrasebook_examples,
    extract_reply_examples,
    import_chat_zip_to_memory,
    parse_ab_chat_text,
    parse_message_rows,
    _iter_export_files,
    _ensure_package_import,
)
from reply_humanize import humanize_reply, normalize_replies
from memory import StyleMemory
from reply_engine import (
    ReplyEngine,
    auto_reply_decision,
    classify_intent,
    last_meaningful_other_message,
    latest_meaningful_message,
    parse_numbered_replies,
    select_best_reply_for_context,
    unreplied_other_messages,
)
from settings import AppSettings
from llm_clients import build_text_generation_request, extract_text_from_response, supported_provider_help
from main import (
    _current_unreplied_turn,
    _managed_context_allows_generation,
    _managed_api_failure_blocks_send,
    _managed_reply_gate_allows_generation,
    _managed_turn_signature,
    _should_learn_observed_chat,
    _should_auto_generate_for_context,
    _should_learn_sent_reply,
    _choose_target_wechat_window,
    _contexts_are_same_or_similar,
    _single_wechat_message,
    _snap_geometry_if_changed,
    _turn_has_real_new_message,
    _turn_key,
    _turns_are_same_or_similar,
)
from capture_ocr import ChatOCR
from scenario_bank import prompt_examples_for_intent, replies_for_intent, seed_count
from visible_content import VisibleContent, build_augmented_context, infer_visible_content_from_context


def _minimal_docx_bytes(text: str) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in text.splitlines())
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    return buffer.getvalue()


def _minimal_xlsx_bytes(lines: list[str]) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        shared = "".join(f"<si><t>{line}</t></si>" for line in lines)
        rows = "".join(
            f'<row r="{index}"><c r="A{index}" t="s"><v>{index - 1}</v></c></row>'
            for index, _line in enumerate(lines, 1)
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"{shared}</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{rows}</sheetData></worksheet>",
        )
    return buffer.getvalue()


class HumanizeTests(unittest.TestCase):
    def test_humanize_removes_common_ai_phrases_and_shortens(self):
        text = "好的，收到，我会尽快处理这个事情，并且第一时间同步给你。"

        result = humanize_reply(text)

        self.assertNotIn("第一时间", result)
        self.assertNotIn("尽快处理", result)
        self.assertLessEqual(len(result), 24)

    def test_normalize_replies_returns_three_unique_items(self):
        raw = [
            "好的，收到，我会尽快处理这个事情。",
            "好的，收到，我会尽快处理这个事情。",
            "没问题，我晚点看下。",
        ]

        result = normalize_replies(raw)

        self.assertEqual(len(result), 3)
        self.assertEqual(len(set(result)), 3)


class MemoryTests(unittest.TestCase):
    def test_memory_stores_full_context_examples_with_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = StyleMemory(path)

            memory.learn_from_sent_reply(
                partner="张总",
                conversation_text="[对方] 把完整聊天原文长期保存是不允许的\n[我] 好",
                sent_reply="可以，我晚点发你一版。",
                source="manual_edit",
            )

            data = json.loads(path.read_text(encoding="utf-8"))
            serialized = json.dumps(data, ensure_ascii=False)
            self.assertIn("可以，我晚点发你一版。", serialized)
            self.assertEqual(data["examples"][-1]["source"], "manual_edit")
            self.assertIn("style_summary", data)
            self.assertIn("完整聊天原文长期保存", serialized)
            self.assertIn("created_at", data["examples"][-1])
            self.assertIn("conversation_hash", data["examples"][-1])
            self.assertGreaterEqual(memory.max_examples, 3000)

    def test_memory_marks_selected_candidate_only_after_send_learning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = StyleMemory(path)

            memory.learn_from_sent_reply(
                partner="李总",
                conversation_text="[对方] 这个放哪里",
                sent_reply="我先帮您安排好，晚点教您怎么放",
                source="selected_candidate",
            )

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["examples"][-1]["source"], "selected_candidate")
            self.assertIn("我先帮您安排好", data["examples"][-1]["reply"])

    def test_sent_reply_learning_sources_exclude_managed_auto(self):
        self.assertTrue(_should_learn_sent_reply("selected_candidate"))
        self.assertTrue(_should_learn_sent_reply("manual_edit"))
        self.assertFalse(_should_learn_sent_reply("managed_auto"))

    def test_training_zip_import_stores_full_context_and_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "chat.zip"
            memory_path = Path(tmp) / "memory.json"
            chat = "\n".join(
                [
                    "A: 这种能保平安的吗",
                    "B: 可以的，我先让师傅给您做加持，安排好后跟您说怎么放",
                    "A: 放在手机后面就行了嘛",
                    "B: 可以的，但是能放家里就尽量放家里面，主要怕带出去弄丢了",
                ]
            )
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("1.txt", chat)

            stats = import_chat_zip_to_memory(zip_path, StyleMemory(memory_path))
            stats_again = import_chat_zip_to_memory(zip_path, StyleMemory(memory_path))
            loaded = StyleMemory(memory_path).load()

            self.assertEqual(stats["files"], 1)
            self.assertGreaterEqual(stats["examples"], 2)
            self.assertEqual(stats["examples"], stats_again["examples"])
            self.assertTrue(any("怎么放" in item.get("cue", "") for item in loaded.examples))
            self.assertIn("放在手机后面就行了嘛", json.dumps(loaded.examples, ensure_ascii=False))
            self.assertTrue(all(item.get("conversation_hash") for item in loaded.examples))
            self.assertEqual(sum(1 for item in loaded.examples if item.get("source") == "chat_zip_training"), stats["examples"])

    def test_training_zip_import_accepts_docx_and_xlsx_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "chat.zip"
            memory_path = Path(tmp) / "memory.json"
            docx_bytes = _minimal_docx_bytes("A: 这个放哪里\nB: 放干净稳妥的位置就行")
            xlsx_bytes = _minimal_xlsx_bytes(["A: 领取方法在哪", "B: 我发你看下，很简单"])
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("chat.docx", docx_bytes)
                zf.writestr("chat.xlsx", xlsx_bytes)

            stats = import_chat_zip_to_memory(zip_path, StyleMemory(memory_path))
            loaded = StyleMemory(memory_path).load()
            serialized = json.dumps(loaded.examples, ensure_ascii=False)

            self.assertEqual(stats["files"], 2)
            self.assertGreaterEqual(stats["examples"], 2)
            self.assertIn("放干净稳妥的位置", serialized)
            self.assertIn("我发你看下", serialized)

    def test_training_zip_import_accepts_phrasebook_xls_rows(self):
        rows = [
            {
                "一级分类（必填）": "文昌话术",
                "二级分类（选填）": "收集信息",
                "话术标题（选填）": "客户进线不说话",
                "话术内容（必填）": "师兄，看到信息了吗？方便时回我一下就好",
            }
        ]

        examples = extract_reply_examples(parse_message_rows(rows))

        self.assertFalse(examples)
        phrasebook_examples = extract_phrasebook_examples(rows)
        self.assertEqual(len(phrasebook_examples), 1)
        self.assertIn("客户进线不说话", phrasebook_examples[0]["cue"])
        self.assertIn("方便时回我", phrasebook_examples[0]["reply"])

    def test_training_zip_import_accepts_phrasebook_xlsx_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "phrasebook.zip"
            memory_path = Path(tmp) / "memory.json"
            xlsx_bytes = _minimal_xlsx_bytes(
                [
                    "一级分类（必填）,二级分类（选填）,话术标题（选填）,话术内容（必填）",
                    "文昌话术,收集信息,客户问位置,这个放书房或者客厅都可以，避开潮湿和床头就行",
                ]
            )
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("kefubao.xlsx", xlsx_bytes)

            stats = import_chat_zip_to_memory(zip_path, StyleMemory(memory_path))
            loaded = StyleMemory(memory_path).load()
            serialized = json.dumps(loaded.examples, ensure_ascii=False)

            self.assertEqual(stats["files"], 1)
            self.assertEqual(stats["examples"], 1)
            self.assertIn("客户问位置", serialized)
            self.assertIn("避开潮湿和床头", serialized)

    def test_memory_suggests_replies_from_similar_training_cue(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = StyleMemory(Path(tmp) / "memory.json")
            memory.learn_from_training_examples(
                [
                    {
                        "partner": "训练样本",
                        "cue": "对方问 福宝能不能放手机后面 怎么放",
                        "reply": "我先去为您安排加持，安排好后教您怎么放",
                    }
                ]
            )

            suggestions = memory.suggest_replies("[对方] 这个可以放手机后面吗", limit=3)

            self.assertIn("安排加持", " ".join(suggestions))

    def test_prompt_block_includes_similar_full_context_and_real_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = StyleMemory(Path(tmp) / "memory.json")
            memory.learn_from_training_examples(
                [
                    {
                        "partner": "训练样本",
                        "cue": "[对方] 我想问一下领取使用方面的\n[对方] 我收到这个该放哪里",
                        "reply": "领取方法很简单，我发你看下",
                    }
                ]
            )

            block = memory.prompt_block("[对方] 我想问领取方法\n[对方] 这个该放哪里")

            self.assertIn("历史聊天片段", block)
            self.assertIn("我收到这个该放哪里", block)
            self.assertIn("当时真实回复", block)
            self.assertIn("领取方法很简单", block)

    def test_training_mode_learns_own_replies_from_observed_chat_with_full_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = StyleMemory(path)
            context = "\n".join(
                [
                    "[对方] 这个领取方法在哪里",
                    "[我] 领取方法很简单，我发你看下",
                ]
            )

            memory.learn_from_chat_text(context)
            data = json.loads(path.read_text(encoding="utf-8"))
            serialized = json.dumps(data, ensure_ascii=False)

            self.assertIn("领取方法很简单，我发你看下", serialized)
            self.assertIn("observed_chat", serialized)
            self.assertIn("这个领取方法在哪里", serialized)
            self.assertIn("conversation_hash", data["examples"][-1])


    def test_observed_chat_learning_only_runs_in_training_observation(self):
        self.assertTrue(_should_learn_observed_chat(training_only=True, managed=False))
        self.assertFalse(_should_learn_observed_chat(training_only=False, managed=False))
        self.assertFalse(_should_learn_observed_chat(training_only=False, managed=True))
        self.assertFalse(_should_learn_observed_chat(training_only=True, managed=True))


class ChatTrainingTests(unittest.TestCase):
    def test_parse_ab_chat_text_keeps_multiline_turns(self):
        text = "A: 求财运\nB: 好的师兄\n一会师傅为您祈福\nA：谢谢"

        turns = parse_ab_chat_text(text)

        self.assertEqual(len(turns), 3)
        self.assertEqual(turns[1].speaker, "B")
        self.assertIn("祈福", turns[1].text)

    def test_extract_reply_examples_uses_previous_context_as_cue(self):
        turns = parse_ab_chat_text("A: 求财运\nB: 好，一会师傅也会为您祈福下财运")

        examples = extract_reply_examples(turns)

        self.assertEqual(len(examples), 1)
        self.assertIn("求财运", examples[0]["cue"])
        self.assertIn("祈福", examples[0]["reply"])

    def test_missing_xls_reader_is_installed_on_demand_in_source_mode(self):
        fake_module = types.SimpleNamespace(__name__="xlrd")
        with patch.object(chat_training.importlib, "import_module", side_effect=[ImportError("missing"), fake_module]) as importer:
            with patch.object(chat_training.subprocess, "check_call") as check_call:
                result = _ensure_package_import("xlrd", "xlrd>=2.0.1")

        self.assertIs(result, fake_module)
        self.assertEqual(importer.call_count, 2)
        check_call.assert_called_once()


    def test_training_import_accepts_md_html_and_tsv_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "chat.md").write_text("A: 这个怎么放\nB: 放客厅正南方就行", encoding="utf-8")
            (root / "chat.tsv").write_text("sender\tcontent\n客户\t怎么领取\n我\t我发你看下\n", encoding="utf-8")
            (root / "chat.html").write_text("<p>A: 还需要每天动吗</p><p>B: 不用每天动，放稳就行</p>", encoding="utf-8")

            names = sorted(name for name, _raw in _iter_export_files(root))

            self.assertEqual(names, ["chat.html", "chat.md", "chat.tsv"])


class ReplyParsingTests(unittest.TestCase):
    def test_seed_scenario_bank_covers_common_intents(self):
        self.assertGreaterEqual(seed_count(), 8)
        self.assertTrue(replies_for_intent("food_share"))
        self.assertIn("米线", prompt_examples_for_intent("food_share"))

    def test_classify_intent_for_common_scenarios(self):
        self.assertEqual(classify_intent("[对方] 好的"), "low_ack")
        self.assertEqual(classify_intent("[对方] 收到了，谢谢"), "thanks")
        self.assertEqual(classify_intent("[对方] 米线\n[对方] 麻麻的"), "food_share")
        self.assertEqual(classify_intent("[对方] 岗位招聘，五险一金"), "job_card")
        self.assertEqual(classify_intent("[对方] 看见消息血压上来了"), "venting")
        self.assertEqual(classify_intent("[对方] 我想问一下领取使用方面的\n[对方] 我收到这个该放哪里"), "how_to_receive")

    def test_generic_method_or_position_words_do_not_force_receive_scene(self):
        self.assertEqual(classify_intent("[对方] 这个方法靠谱吗"), "question")
        self.assertEqual(classify_intent("[对方] 这个位置可以吗"), "question")
        self.assertEqual(classify_intent("[对方] 使用起来方便吗"), "question")

    def test_auto_reply_decision_only_allows_low_risk_scenarios(self):
        self.assertEqual(auto_reply_decision("[对方] 收到了，谢谢")[0], True)
        self.assertEqual(auto_reply_decision("[对方] 好的")[0], True)
        self.assertEqual(auto_reply_decision("[对方] 这个怎么处理？")[0], False)
        self.assertEqual(auto_reply_decision("[对方] 米线\n[对方] 麻麻的")[0], False)

    def test_parse_numbered_replies_extracts_three_items(self):
        content = "1. 可以，我晚点看下\n2. 行，我先确认下\n3. 我处理完跟你说"

        result = parse_numbered_replies(content)

        self.assertEqual(result, ["可以，我晚点看下", "行，我先确认下", "我处理完跟你说"])

    def test_parse_replies_filters_model_analysis_lines(self):
        content = "消息理解：对方在吐槽\n回复建议：\n哈哈，确实有点烦人"

        result = parse_numbered_replies(content)

        self.assertEqual(result, ["哈哈，确实有点烦人"])

    def test_fallback_does_not_invent_topic_for_simple_ack(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "[对方] 8\"\n[对方] 5\"\n[我] 对 相当于没有资质 不能说医疗相关\n[对方] 好的\n[对方] 知道了"

        result = engine.generate(context, "好友")

        joined = " ".join(result)
        self.assertNotIn("市场", joined)
        self.assertNotIn("细分", joined)
        self.assertTrue(any("嗯" in item or "好" in item or "不用回" in item for item in result))

    def test_last_meaningful_other_message_skips_timestamps_and_own_messages(self):
        context = "\n".join(
            [
                "[我] 之前感觉你老晚还在上",
                "[对方] 是这样的",
                "[对方] 同事问题很多的",
                "[我] 这不挺正常的吗",
                "[对方] 昨天22:20",
                "[我] 我知道了，中流砥柱是这样的",
                "[对方] 我看见有的人的消息就血压上来了",
                "[对方] 不不不，普通员工而已。",
            ]
        )

        self.assertEqual(last_meaningful_other_message(context), "不不不，普通员工而已。")

    def test_latest_meaningful_message_reports_role(self):
        context = "[对方] 你们都是假的吧\n[我] 孩子考试加油哦"

        role, text = latest_meaningful_message(context)

        self.assertEqual(role, "我")
        self.assertEqual(text, "孩子考试加油哦")

    def test_latest_meaningful_message_handles_current_chinese_ocr_roles(self):
        context = "\n".join(
            [
                "[对方] 这里面放什么？先生?",
                "[我] 里面是微信电脑版",
                "[对方] 对。我的聚宝盆里面放点什么？先生",
            ]
        )

        role, text = latest_meaningful_message(context)

        self.assertEqual(role, "对方")
        self.assertEqual(text, "对。我的聚宝盆里面放点什么？先生")

    def test_unreplied_other_messages_returns_current_customer_turn(self):
        context = "\n".join(
            [
                "[对方] 这个放哪里",
                "[我] 我发你看下",
                "[对方] 收到了",
                "[对方] 放在房间哪个位置",
                "[对方] 需要每天动它吗",
            ]
        )

        result = unreplied_other_messages(context)

        self.assertEqual(result, ["收到了", "放在房间哪个位置", "需要每天动它吗"])

    def test_managed_reply_selection_returns_empty_when_latest_is_own_message(self):
        context = "[对方] 你们都是假的吧\n[我] 孩子考试加油哦"

        selected = select_best_reply_for_context(context, ["祝福孩子", "加油"])

        self.assertEqual(selected, "")

    def test_managed_reply_selection_rejects_own_previous_reply(self):
        context = "\n".join(
            [
                "[对方] 这里面放什么？先生?",
                "[我] 里面是微信电脑版",
                "[对方] 对。我的聚宝盆里面放点什么？先生",
            ]
        )
        replies = ["里面是微信电脑版", "可以放在干净稳妥的位置", "微信电脑版"]

        selected = select_best_reply_for_context(context, replies)

        self.assertEqual(selected, "可以放在干净稳妥的位置")

    def test_fallback_handles_workplace_venting_with_context(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "\n".join(
            [
                "[我] 这不挺正常的吗",
                "[对方] 我看见有的人的消息就血压上来了",
                "[对方] 不不不，普通员工而已。",
            ]
        )

        result = engine.generate(context, "业务系统二开")

        joined = " ".join(result)
        self.assertNotIn("累了吧", joined)
        self.assertNotIn("知道了", joined)
        self.assertTrue(any("普通员工" in item or "血压" in item or "绷" in item for item in result))

    def test_fallback_handles_thanks_with_playful_nickname_without_echoing_nickname(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "\n".join(
            [
                "[对方] 好，我吃了饭去拿",
                "[对方] 王晨，呀背收了，谢谢儿子",
            ]
        )

        result = engine.generate(context, "韩洪英")

        joined = " ".join(result)
        self.assertNotIn("孝顺", joined)
        self.assertNotIn("儿子真", joined)
        self.assertTrue(any("客气" in item or "收到" in item or "拿到" in item for item in result))

    def test_thanks_scene_uses_configured_api(self):
        settings = AppSettings()
        settings.api_key = "configured"
        engine = ReplyEngine(settings, StyleMemory())
        context = "[对方] 好，我吃了饭去拿\n[对方] 王晨，呀背收了，谢谢儿子"

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"choices": [{"message": {"content": "1. 不客气\n2. 收到就行\n3. 好的"}}]}
            result = engine.generate(context, "韩洪英")

        post.assert_called_once()
        self.assertTrue(any("客气" in item or "收到" in item or "拿到" in item for item in result))

    def test_job_card_reply_uses_context_instead_of_parroting_last_line(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "\n".join(
            [
                "[我] 牛逼",
                "[对方] 马钻",
                "[对方] 不客气",
                "[对方] 小那会",
                "[对方] 昭通4家单位招人，部分岗位有五险一金",
                "[对方] 量，关注昭通，就来这里！",
            ]
        )

        result = engine.generate(context, "人间油")

        joined = " ".join(result)
        self.assertNotIn("有兴趣吗", joined)
        self.assertNotIn("关注了", joined)
        self.assertTrue(any("岗位" in item or "五险" in item or "转给" in item or "机会" in item for item in result))

    def test_reply_candidates_do_not_copy_last_message_verbatim(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "[对方] 昭通4家单位招人，部分岗位有五险一金"

        result = engine.generate(context, "人间油")

        self.assertFalse(any("昭通4家单位招人" in item for item in result))

    def test_food_photo_context_gets_specific_food_reply(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "\n".join(
            [
                "[对方] 来自陕西的米线",
                "[对方] 麻麻的",
            ]
        )

        result = engine.generate(context, "璇仔")

        joined = " ".join(result)
        self.assertNotIn("我试试看", joined)
        self.assertNotIn("收到啦", joined)
        self.assertTrue(any("香" in item or "花椒" in item or "上头" in item or "米线" in item for item in result))

    def test_substantive_context_filters_low_effort_replies(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())

        result = engine._quality_filter(
            ["收到啦", "我看下", "这个岗位看着还可以"],
            "[对方] 昭通4家单位招人，部分岗位有五险一金",
        )

        self.assertEqual(result, ["这个岗位看着还可以"])

    def test_quality_filter_removes_unsupported_training_jargon(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())

        result = engine._quality_filter(
            ["福宝能量星，加油", "不是不是，刚刚没说清楚"],
            "[对方] 你们都是假的吧",
        )

        self.assertEqual(result, ["不是不是，刚刚没说清楚"])

    def test_how_to_receive_reply_uses_actionable_context(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())
        context = "\n".join(
            [
                "[对方] 我想问一下领取使用方面的",
                "[对方] 我收到这个该放哪里",
            ]
        )

        result = engine.generate(context, "百年赤水")

        joined = " ".join(result)
        self.assertNotIn("不客气", joined)
        self.assertTrue(any("领" in item or "放" in item or "位置" in item or "方法" in item for item in result))

    def test_managed_reply_selection_prefers_contextual_candidate(self):
        context = "\n".join(
            [
                "[对方] 需要增强工作流，自动化提效，装 SuperPowers。",
                "[对方] 这10个插件一套配齐，Codex不只是写代码，而是帮你把活干完。",
            ]
        )
        replies = ["嗯嗯，挺厉害的", "这一套确实是效率工具箱了", "收到啦"]

        selected = select_best_reply_for_context(context, replies)

        self.assertEqual(selected, "这一套确实是效率工具箱了")

    def test_managed_reply_selection_avoids_parroting_last_message(self):
        context = "[对方] 真是高能量女孩"
        replies = ["真是高能量女孩", "哈哈，确实挺有能量的", "收到啦"]

        selected = select_best_reply_for_context(context, replies)

        self.assertEqual(selected, "哈哈，确实挺有能量的")

    def test_selection_avoids_training_jargon_not_in_current_context(self):
        context = "[对方] 你们都是假的吧"
        replies = ["福宝能量星，加油", "不是不是，刚刚没说清楚", "祝福孩子考试顺利"]

        selected = select_best_reply_for_context(context, replies)

        self.assertEqual(selected, "不是不是，刚刚没说清楚")

    def test_complex_requirement_filters_fragmented_replies(self):
        engine = ReplyEngine(AppSettings(), StyleMemory())

        result = engine._quality_filter(
            ["自动上架就行", "客服会对接", "可以按流程做：识别意图、上架活动、查单核销"],
            "[对方] 商家会在群里对接霸王餐活动，想用机器人理解意图，自动上架活动，售后查单核销",
        )

        self.assertEqual(result, ["可以按流程做：识别意图、上架活动、查单核销"])


class OCRCleaningTests(unittest.TestCase):
    def test_chat_lines_filter_voice_durations_and_keep_real_text(self):
        items = [
            {"text": '8"', "x": 110, "y": 10},
            {"text": '5"', "x": 112, "y": 42},
            {"text": "好的", "x": 120, "y": 88},
            {"text": "知道了", "x": 120, "y": 130},
        ]

        lines = ChatOCR._to_chat_lines(items, 600)

        self.assertEqual([line.text for line in lines], ["好的", "知道了"])

    def test_chat_lines_filter_wechat_timestamps(self):
        items = [
            {"text": "昨天 22:20", "x": 300, "y": 10},
            {"text": "不不不，普通员工而已。", "x": 120, "y": 48},
        ]

        lines = ChatOCR._to_chat_lines(items, 600)

        self.assertEqual([line.text for line in lines], ["不不不，普通员工而已。"])

    def test_long_other_message_keeps_other_role_after_merge(self):
        items = [
            {"text": "需要增强工作流", "x": 120, "left": 70, "right": 210, "y": 40},
            {"text": "自动化提效", "x": 365, "left": 310, "right": 420, "y": 42},
        ]

        lines = ChatOCR._to_chat_lines(items, 600)

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].role, "对方")
        self.assertIn("自动化提效", lines[0].text)

    def test_wrapped_long_bubble_lines_are_merged(self):
        items = [
            {"text": "商家会在群里对接面发放霸王餐活动，都是我们客服处理的，", "x": 210, "left": 80, "right": 520, "y": 100},
            {"text": "我想用机器人理解他们的意图，自动上架霸王餐活动，", "x": 205, "left": 82, "right": 510, "y": 126},
            {"text": "给他们做售后查单查核销", "x": 180, "left": 84, "right": 410, "y": 152},
        ]

        lines = ChatOCR._to_chat_lines(items, 900)

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].role, "对方")
        self.assertIn("机器人理解他们的意图", lines[0].text)
        self.assertIn("售后查单查核销", lines[0].text)


class VisibleContentTests(unittest.TestCase):
    def test_link_context_is_visible_link_without_fetching(self):
        context = "[对方] 链接：https://pan.quark.cn/s/025f43b57d39 怎么样?"

        visible = infer_visible_content_from_context(context)

        self.assertEqual(visible.message_type, "link")
        self.assertIn("不打开链接", visible.summary)
        self.assertFalse(visible.should_skip_reply)

    def test_sticker_context_skips_reply(self):
        context = "[对方] [表情]"

        visible = infer_visible_content_from_context(context)

        self.assertEqual(visible.message_type, "sticker")
        self.assertTrue(visible.should_skip_reply)

    def test_augmented_context_includes_visible_understanding(self):
        context = "[对方] 昭通4家单位招人，部分岗位有五险一金"
        visible = VisibleContent(
            message_type="card",
            summary="招聘卡片：昭通4家单位招人，部分岗位有五险一金",
            confidence="high",
            source="screen_ocr",
            should_skip_reply=False,
        )

        augmented = build_augmented_context(context, visible)

        self.assertIn("[可见内容理解] 类型：card", augmented)
        self.assertIn("招聘卡片", augmented)


class SettingsTests(unittest.TestCase):
    def test_text_provider_settings_roundtrip_supports_custom_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            settings = AppSettings(config_path=path)
            settings.api_provider = "custom_http"
            settings.reply_source_mode = "memory"
            settings.api_key = "test-key"
            settings.base_url = "https://example.com/generate"
            settings.model = "custom-model"
            settings.custom_headers = '{"Authorization":"Bearer {api_key}"}'
            settings.custom_body = '{"model":"{model}","prompt":"{prompt}"}'
            settings.custom_response_path = "data.answer"
            settings.save()

            loaded = AppSettings(config_path=path).load()

            self.assertEqual(loaded.api_provider, "custom_http")
            self.assertEqual(loaded.reply_source_mode, "memory")
            self.assertEqual(loaded.custom_headers, '{"Authorization":"Bearer {api_key}"}')
            self.assertEqual(loaded.custom_body, '{"model":"{model}","prompt":"{prompt}"}')
            self.assertEqual(loaded.custom_response_path, "data.answer")

    def test_supported_provider_help_lists_common_text_interfaces(self):
        help_text = supported_provider_help()

        for provider in ["Zhipu", "DeepSeek", "Qwen", "Doubao", "Moonshot", "SiliconFlow", "Custom HTTP"]:
            self.assertIn(provider, help_text)

    def test_deepseek_request_uses_provider_base_without_forcing_zhipu(self):
        settings = AppSettings()
        settings.api_provider = "deepseek"
        settings.api_key = "deepseek-key"
        settings.base_url = "https://api.deepseek.com"
        settings.model = "deepseek-chat"

        request = build_text_generation_request(settings, [{"role": "user", "content": "hello"}])

        self.assertEqual(request.url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer deepseek-key")
        self.assertEqual(request.payload["model"], "deepseek-chat")

    def test_custom_http_request_and_response_path(self):
        settings = AppSettings()
        settings.api_provider = "custom_http"
        settings.api_key = "abc"
        settings.base_url = "https://example.com/text"
        settings.model = "m1"
        settings.custom_headers = '{"X-Key":"{api_key}"}'
        settings.custom_body = '{"m":"{model}","q":"{prompt}","messages":{messages_json}}'
        settings.custom_response_path = "data.0.answer"

        request = build_text_generation_request(settings, [{"role": "user", "content": "hello"}])
        text = extract_text_from_response({"data": [{"answer": "1. hi\n2. ok\n3. yes"}]}, settings)

        self.assertEqual(request.url, "https://example.com/text")
        self.assertEqual(request.headers["X-Key"], "abc")
        self.assertEqual(request.payload["m"], "m1")
        self.assertEqual(request.payload["q"], "hello")
        self.assertEqual(text, "1. hi\n2. ok\n3. yes")

    def test_reply_engine_calls_api_for_ack_when_key_is_configured(self):
        settings = AppSettings()
        settings.api_provider = "deepseek"
        settings.api_key = "configured"
        settings.base_url = "https://api.deepseek.com"
        settings.model = "deepseek-chat"
        engine = ReplyEngine(settings, StyleMemory())
        response_payload = {"choices": [{"message": {"content": "1. ok\n2. got it\n3. no problem"}}]}

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = response_payload
            result = engine.generate("[对方] 收到了，谢谢", "friend")

        post.assert_called_once()
        self.assertIn("API", engine.last_source)
        self.assertTrue(result)

    def test_model_only_mode_does_not_include_training_examples_in_prompt(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] 放哪里", "reply": "这个放客厅正南方就行"}]
        )
        engine = ReplyEngine(settings, memory)

        prompt = engine._build_prompt("[对方] 放哪里", "好友")

        self.assertNotIn("相似历史聊天片段", prompt)
        self.assertNotIn("这个放客厅正南方就行", prompt)

    def test_model_only_prompt_does_not_use_keyword_scenario_examples(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        engine = ReplyEngine(settings, StyleMemory())

        prompt = engine._build_prompt("[对方] 我想用机器人理解意图，自动处理售后查单核销", "好友")

        self.assertNotIn("当前判断场景", prompt)
        self.assertNotIn("常见高质量示例", prompt)
        self.assertNotIn("场景：", prompt)
        self.assertNotIn("领取方法很简单", prompt)

    def test_model_memory_prompt_uses_memory_without_keyword_scenario_examples(self):
        settings = AppSettings()
        settings.reply_source_mode = "model_memory"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] 我想做自动查单核销", "reply": "可以先把查单和核销状态打通"}]
        )
        engine = ReplyEngine(settings, memory)

        prompt = engine._build_prompt("[对方] 我想做自动查单核销", "好友")

        self.assertIn("相似历史聊天片段", prompt)
        self.assertIn("可以先把查单和核销状态打通", prompt)
        self.assertNotIn("常见高质量示例", prompt)
        self.assertNotIn("场景：", prompt)

    def test_prompt_marks_unreplied_turn_and_latest_priority(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        engine = ReplyEngine(settings, StyleMemory())

        prompt = engine._build_prompt(
            "[我] 这个啊\n[对方] 发给我看一下\n[对方] 山海镇收到了，应该怎么放",
            "好友",
            target_turn=["发给我看一下", "山海镇收到了，应该怎么放"],
        )

        self.assertIn("当前需要回复的未回复轮次：\n发给我看一下\n山海镇收到了，应该怎么放", prompt)
        self.assertIn("本轮最后一句（最高优先级）：\n山海镇收到了，应该怎么放", prompt)
        self.assertIn("每个未回复的问题都要照顾到，并合并成一条自然回复", prompt)
        self.assertIn("不能编造", prompt)

    def test_model_only_mode_does_not_local_fallback_when_api_replies_are_invalid(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_provider = "deepseek"
        settings.api_key = "configured"
        settings.base_url = "https://api.deepseek.com"
        settings.model = "deepseek-chat"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            responses = []
            for _ in range(3):
                response = unittest.mock.Mock()
                response.status_code = 200
                response.raise_for_status.return_value = None
                response.json.return_value = {"choices": [{"message": {"content": "1. 理解了\n2. 帮你看看\n3. 怎么弄？"}}]}
                responses.append(response)
            post.side_effect = responses
            result = engine.generate("[对方] 山海镇收到了，应该怎么放", "好友")

        self.assertEqual(result, [])
        self.assertIn("API", engine.last_source)
        self.assertIn("未通过质量过滤", engine.last_error)

    def test_model_only_mode_does_not_use_training_data_to_pad_api_replies(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_key = "configured"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] 福宝放哪里", "reply": "这个放客厅正南方就行"}]
        )
        engine = ReplyEngine(settings, memory)

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"choices": [{"message": {"content": "1. 我看下具体情况"}}]}
            result = engine.generate("[对方] 福宝放哪里", "好友")

        self.assertIn("API", engine.last_source)
        self.assertNotIn("客厅正南方", " ".join(result))

    def test_model_only_mode_does_not_use_neutral_memory_when_api_returns_one_reply(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_key = "configured"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] alpha beta question?", "reply": "MEMORY_ONLY_REPLY_SHOULD_NOT_APPEAR"}]
        )
        engine = ReplyEngine(settings, memory)

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"choices": [{"message": {"content": "1. MODEL_ONLY_REPLY"}}]}
            result = engine.generate("[对方] alpha beta question?", "好友")

        self.assertIn("API", engine.last_source)
        self.assertNotIn("MEMORY_ONLY_REPLY_SHOULD_NOT_APPEAR", " ".join(result))

    def test_model_only_mode_refills_short_candidate_list_from_api(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_key = "configured"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            first = unittest.mock.Mock()
            first.status_code = 200
            first.raise_for_status.return_value = None
            first.json.return_value = {"choices": [{"message": {"content": "1. MODEL_REPLY_ONE"}}]}
            second = unittest.mock.Mock()
            second.status_code = 200
            second.raise_for_status.return_value = None
            second.json.return_value = {
                "choices": [{"message": {"content": "1. MODEL_REPLY_TWO\n2. MODEL_REPLY_THREE"}}]
            }
            post.side_effect = [first, second]
            result = engine.generate("[对方] alpha beta question?", "好友")

        self.assertEqual(post.call_count, 2)
        self.assertEqual(result, ["MODEL_REPLY_ONE", "MODEL_REPLY_TWO", "MODEL_REPLY_THREE"])

    def test_model_only_mode_retries_when_api_returns_generic_low_effort_replies(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_key = "configured"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            first = unittest.mock.Mock()
            first.status_code = 200
            first.raise_for_status.return_value = None
            first.json.return_value = {"choices": [{"message": {"content": "1. 理解了\n2. 帮你看看\n3. 怎么弄？"}}]}
            second = unittest.mock.Mock()
            second.status_code = 200
            second.raise_for_status.return_value = None
            second.json.return_value = {
                "choices": [{"message": {"content": "1. 山海镇可以放客厅\n2. 先放干净稳的位置\n3. 我发你具体摆法"}}]
            }
            post.side_effect = [first, second]
            result = engine.generate("[对方] 山海镇收到了，应该怎么放", "好友")

        self.assertEqual(post.call_count, 2)
        self.assertEqual(result, ["山海镇可以放客厅", "先放干净稳的位置", "我发你具体摆法"])
        self.assertIn("调用2次", engine.last_source)

    def test_managed_model_source_keeps_model_rank_instead_of_keyword_reranking(self):
        import main

        context = "[对方] 我想把售后查单核销这套流程自动化"
        replies = [
            "先把查单和核销状态打通，再让机器人按意图触发对应动作",
            "可以先确认流程",
            "收到，我看下",
        ]

        selected = main._select_managed_reply(context, replies, prefer_model_order=True)

        self.assertEqual(selected, replies[0])

    def test_engine_infers_unreplied_turn_for_manual_generation(self):
        settings = AppSettings()
        settings.reply_source_mode = "model"
        settings.api_key = "configured"
        engine = ReplyEngine(settings, StyleMemory())
        context = "[对方] 发给我看一下\n[我] 这个啊\n[对方] 山海镇收到了\n[对方] 应该怎么放"

        with patch.object(engine, "_build_prompt", wraps=engine._build_prompt) as build_prompt:
            with patch("reply_engine.requests.post") as post:
                post.return_value.status_code = 200
                post.return_value.raise_for_status.return_value = None
                post.return_value.json.return_value = {
                    "choices": [{"message": {"content": "1. 我把放法发你\n2. 先别乱放\n3. 我确认下具体位置"}}]
                }
                engine.generate(context, "好友")

        _conversation, _partner = build_prompt.call_args.args[:2]
        self.assertEqual(build_prompt.call_args.kwargs["target_turn"], ["山海镇收到了", "应该怎么放"])

    def test_memory_only_mode_uses_training_when_relevant_without_api_call(self):
        settings = AppSettings()
        settings.reply_source_mode = "memory"
        settings.api_key = "configured"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] 福宝放哪里", "reply": "这个放干净稳妥的位置就行"}]
        )
        engine = ReplyEngine(settings, memory)

        with patch("reply_engine.requests.post") as post:
            result = engine.generate("[对方] 福宝放哪里", "好友")

        post.assert_not_called()
        self.assertIn("训练数据", engine.last_source)
        self.assertIn("干净稳妥", " ".join(result))

    def test_memory_mode_falls_back_to_model_when_no_training_match(self):
        settings = AppSettings()
        settings.reply_source_mode = "memory"
        settings.api_key = "configured"
        memory = StyleMemory()
        memory.learn_from_training_examples(
            [{"cue": "[对方] 福宝放哪里", "reply": "这个放干净稳妥的位置就行"}]
        )
        engine = ReplyEngine(settings, memory)

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": "1. 确实有点意思\n2. 这个可以继续看\n3. 我也觉得还行"}}]
            }
            result = engine.generate("[对方] 这事还挺有意思", "好友")

        self.assertGreaterEqual(post.call_count, 1)
        self.assertIn("API", engine.last_source)
        self.assertIn("有点意思", " ".join(result))

    def test_reply_engine_reports_api_failure_instead_of_silent_fallback(self):
        settings = AppSettings()
        settings.api_provider = "deepseek"
        settings.api_key = "configured"
        settings.base_url = "https://api.deepseek.com"
        settings.model = "deepseek-chat"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post", side_effect=RuntimeError("bad key")):
            result = engine.generate("[对方] 这事还挺有意思的", "friend")

        self.assertTrue(result)
        self.assertNotIn("API", engine.last_source)
        self.assertIn("DeepSeek", engine.last_error)
        self.assertIn("bad key", engine.last_error)

    def test_reply_engine_reports_http_error_body_from_text_api(self):
        settings = AppSettings()
        settings.api_provider = "zhipu"
        settings.api_key = "configured"
        settings.base_url = "https://open.bigmodel.cn/api/paas/v4"
        settings.model = "glm-4.7-flash"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            post.return_value.status_code = 429
            post.return_value.text = '{"error":{"message":"rate limit or quota exceeded"}}'
            result = engine.generate("[对方] 这事还挺有意思的", "friend")

        self.assertTrue(result)
        self.assertNotIn("API", engine.last_source)
        self.assertIn("429", engine.last_error)
        self.assertIn("rate limit", engine.last_error)

    def test_zhipu_generation_falls_back_to_available_flash_model(self):
        settings = AppSettings()
        settings.api_provider = "zhipu"
        settings.api_key = "configured"
        settings.base_url = "https://open.bigmodel.cn/api/paas/v4"
        settings.model = "glm-4.7-flash"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            first = unittest.mock.Mock()
            first.status_code = 429
            first.text = '{"error":{"code":"1305","message":"busy"}}'
            second = unittest.mock.Mock()
            second.status_code = 200
            second.raise_for_status.return_value = None
            second.json.return_value = {"choices": [{"message": {"content": "1. 确实挺有意思\n2. 这个可以看看\n3. 我也觉得还行"}}]}
            post.side_effect = [first, second]
            result = engine.generate("[对方] 这事还挺有意思的", "friend")

        self.assertEqual(post.call_args_list[0].kwargs["json"]["model"], "glm-4.7-flash")
        self.assertEqual(post.call_args_list[1].kwargs["json"]["model"], "glm-4-flash-250414")
        self.assertIn("Zhipu API", engine.last_source)
        self.assertFalse(engine.last_error)
        self.assertIn("确实挺有意思", " ".join(result))

    def test_zhipu_default_model_uses_stable_free_text_flash(self):
        settings = AppSettings()

        self.assertEqual(settings.model, "glm-4-flash-250414")

    def test_reply_engine_reports_empty_api_response_text(self):
        settings = AppSettings()
        settings.api_provider = "custom_http"
        settings.api_key = "configured"
        settings.base_url = "https://example.com/text"
        settings.model = "m1"
        settings.custom_response_path = "data.answer"
        engine = ReplyEngine(settings, StyleMemory())

        with patch("reply_engine.requests.post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"data": {"wrong": ""}}
            result = engine.generate("[对方] 这事还挺有意思的", "friend")

        self.assertTrue(result)
        self.assertNotIn("API", engine.last_source)
        self.assertIn("没有识别到文本", engine.last_error)

    def test_managed_auto_send_is_blocked_when_configured_api_fails(self):
        settings = AppSettings()
        settings.api_key = "configured"
        engine = ReplyEngine(settings, StyleMemory())
        engine.last_source = "本地兜底规则"
        engine.last_error = "Zhipu API 调用失败：HTTP 429"

        self.assertTrue(_managed_api_failure_blocks_send(settings, engine))

    def test_single_wechat_message_keeps_only_first_sentence(self):
        text = "第一句先回复。第二句不要自动连发。\n第三句也不要"

        self.assertEqual(_single_wechat_message(text), "第一句先回复。")

    def test_auto_poll_does_not_clear_existing_replies_before_change_is_known(self):
        import main

        self.assertFalse(main._should_clear_replies_before_capture(force=False, training_only=False))
        self.assertFalse(main._should_clear_replies_before_capture(force=False, training_only=True))
        self.assertTrue(main._should_clear_replies_before_capture(force=True, training_only=False))

    def test_context_similarity_treats_ocr_noise_as_unchanged(self):
        old = "\n".join(
            [
                "[我] 售后查单用模板回复可以，但遇到复杂纠纷还是得人工介入",
                "[对方] 我买的餐食到了吗?",
                "[对方] 这个七粒米戒指怎么佩戴的",
            ]
        )
        new = "\n".join(
            [
                "[我] 售后查单用模板回复可以，但遇到复杂纠纷还是得人工介入，",
                "[对方] 我买的零食到了吗?",
                "[对方] 这个七粒米戒指怎么佩戴的",
            ]
        )

        self.assertTrue(_contexts_are_same_or_similar(old, new))

    def test_context_similarity_detects_new_customer_message(self):
        old = "[我] 放书房就行\n[对方] 收到了"
        new = "[我] 放书房就行\n[对方] 收到了\n[对方] 还需要每天动它吗"

        self.assertFalse(_contexts_are_same_or_similar(old, new))

    def test_target_window_prefers_discovered_wechat_over_stale_current_window(self):
        stale = types.SimpleNamespace(hwnd=1, title="旧聊天")
        discovered = types.SimpleNamespace(hwnd=2, title="新聊天")

        self.assertIs(_choose_target_wechat_window(None, discovered, stale), discovered)
        self.assertIs(_choose_target_wechat_window(discovered, stale, None), discovered)

    def test_managed_generation_guard_blocks_when_latest_is_own_even_when_forced(self):
        context = "[对方] 这个放哪里\n[我] 放书房就行"

        self.assertFalse(_should_auto_generate_for_context(context, force=True, managed=True, handled_messages=[]))

    def test_auto_generation_guard_allows_forced_manual_recognize(self):
        context = "[对方] 这个放哪里\n[我] 放书房就行"

        self.assertTrue(_should_auto_generate_for_context(context, force=True, managed=False, handled_messages=[]))

    def test_snap_geometry_skips_tiny_or_same_changes(self):
        class Root:
            def __init__(self):
                self.calls = []

            def geometry(self, value):
                self.calls.append(value)

        root = Root()
        last = ""
        last = _snap_geometry_if_changed(root, "440x700+100+100", last)
        last = _snap_geometry_if_changed(root, "440x700+100+100", last)
        last = _snap_geometry_if_changed(root, "440x700+101+101", last)
        last = _snap_geometry_if_changed(root, "440x700+120+130", last)

        self.assertEqual(root.calls, ["440x700+100+100", "440x700+120+130"])

    def test_managed_turn_signature_changes_only_when_customer_turn_changes(self):
        first = _managed_turn_signature("客户A", ["收到"])
        same = _managed_turn_signature("客户A", ["收到"])
        changed = _managed_turn_signature("客户A", ["收到", "放在哪里"])

        self.assertEqual(first, same)
        self.assertNotEqual(first, changed)

    def test_managed_context_allows_current_unreplied_turn_on_enable(self):
        context = "\n".join(
            [
                "[对方] 放家里的哪个位置比较合适",
                "[我] 我看下，晚点回你",
                "[对方] 看好了吗？放在哪里合适",
            ]
        )

        self.assertTrue(_managed_context_allows_generation(context))

    def test_managed_context_rejects_when_latest_message_is_own(self):
        context = "\n".join(
            [
                "[对方] 放家里的哪个位置比较合适",
                "[我] 我看下，晚点回你",
            ]
        )

        self.assertFalse(_managed_context_allows_generation(context))

    def test_current_unreplied_turn_uses_only_messages_after_latest_own_reply(self):
        context = "\n".join(
            [
                "[对方] 挂件放哪里",
                "[我] 放客厅或者书房都行",
                "[对方] 还有一个小的配饰是挂件吗",
                "[对方] 挂件需要单独放哪里吗",
            ]
        )

        self.assertEqual(
            _current_unreplied_turn(context),
            ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"],
        )

    def test_turn_similarity_treats_ocr_noise_as_same_turn(self):
        old = ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"]
        noisy = ["还有一个小配饰是挂件吗", "挂件需要单独放哪儿吗"]

        self.assertEqual(_turn_key(old), _turn_key(old))
        self.assertTrue(_turns_are_same_or_similar(old, noisy))
        self.assertFalse(_turn_has_real_new_message(old, noisy))

    def test_turn_new_message_detects_appended_customer_message(self):
        old = ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"]
        new = old + ["我的都已经到家了，怎么加持"]

        self.assertFalse(_turns_are_same_or_similar(old, new))
        self.assertTrue(_turn_has_real_new_message(old, new))

    def test_managed_context_rejects_already_handled_turn_with_ocr_noise(self):
        context = "\n".join(
            [
                "[对方] 还有一个小配饰是挂件吗",
                "[对方] 挂件需要单独放哪儿吗",
            ]
        )
        handled = ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"]

        self.assertFalse(_managed_context_allows_generation(context, handled))

    def test_managed_context_allows_turn_with_appended_new_message(self):
        context = "\n".join(
            [
                "[对方] 还有一个小配饰是挂件吗",
                "[对方] 挂件需要单独放哪儿吗",
                "[对方] 我的都已经到家了，怎么加持",
            ]
        )
        handled = ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"]

        self.assertTrue(_managed_context_allows_generation(context, handled))

    def test_managed_gate_waits_until_own_sent_message_is_seen(self):
        context = "\n".join(
            [
                "[瀵规柟] 鏀跺埌浜?",
                "[瀵规柟] 鏀惧湪鎴块棿鍝釜浣嶇疆",
            ]
        )

        allow, waiting = _managed_reply_gate_allows_generation(context, True, "鎴戝彂浣犵湅涓?", ["鏀跺埌浜?"])

        self.assertFalse(allow)
        self.assertTrue(waiting)

    def test_managed_gate_allows_new_customer_message_even_without_own_echo(self):
        context = "\n".join(
            [
                "[瀵规柟] 收到了",
                "[瀵规柟] 那我放哪里合适",
            ]
        )

        allow, waiting = _managed_reply_gate_allows_generation(
            context,
            True,
            "我发你看下",
            ["收到了"],
            allow_new_without_own_echo=True,
        )

        self.assertTrue(allow)
        self.assertFalse(waiting)

    def test_managed_gate_allows_new_other_after_own_sent_message_is_seen(self):
        context = "\n".join(
            [
                "[对方] 收到了",
                "[我] 我发你看下",
                "[对方] 那我放哪个位置",
            ]
        )

        allow, waiting = _managed_reply_gate_allows_generation(context, True, "我发你看下", ["收到了"])

        self.assertTrue(allow)
        self.assertFalse(waiting)

    def test_managed_gate_allows_new_other_even_when_own_echo_text_is_ocr_noisy(self):
        context = "\n".join(
            [
                "[对方] 这个放哪里",
                "[我] 我晚点给你看下位置",
                "[对方] 那我等你",
            ]
        )

        allow, waiting = _managed_reply_gate_allows_generation(context, True, "我发你看下", ["这个放哪里"])

        self.assertTrue(allow)
        self.assertFalse(waiting)

    def test_managed_gate_keeps_waiting_for_same_handled_turn_with_ocr_noise(self):
        context = "\n".join(
            [
                "[对方] 还有一个小配饰是挂件吗",
                "[对方] 挂件需要单独放哪儿吗",
            ]
        )
        handled = ["还有一个小的配饰是挂件吗", "挂件需要单独放哪里吗"]

        allow, waiting = _managed_reply_gate_allows_generation(context, True, "通常放书房就行", handled)

        self.assertFalse(allow)
        self.assertTrue(waiting)

    def test_managed_gate_clears_waiting_when_latest_message_is_own_even_if_text_noisy(self):
        context = "\n".join(
            [
                "[对方] 挂件需要单独放哪里吗",
                "[我] 通常放书房或者客厅都可以",
            ]
        )

        allow, waiting = _managed_reply_gate_allows_generation(context, True, "放书房就行", ["挂件需要单独放哪里吗"])

        self.assertFalse(allow)
        self.assertFalse(waiting)

    def test_default_settings_use_manual_mode_and_right_chat_area(self):
        settings = AppSettings()

        self.assertFalse(settings.auto_recognize)
        self.assertFalse(settings.managed_auto_reply)
        self.assertFalse(settings.training_mode)
        self.assertGreaterEqual(settings.chat_area.x_left, 0.30)
        self.assertLessEqual(settings.chat_area.x_right, 0.98)

    def test_settings_roundtrip_keeps_api_key_out_of_source_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            settings = AppSettings(config_path=path)
            settings.api_key = "test-key"
            settings.model = "glm-4.7-flash"
            settings.auto_recognize = True
            settings.managed_auto_reply = True
            settings.training_mode = True
            settings.save()

            loaded = AppSettings(config_path=path)
            loaded.load()

            self.assertEqual(loaded.api_key, "test-key")
            self.assertEqual(loaded.model, "glm-4-flash-250414")
            self.assertTrue(loaded.auto_recognize)
            self.assertTrue(loaded.managed_auto_reply)
            self.assertTrue(loaded.training_mode)

    def test_frozen_portable_defaults_store_data_next_to_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = Path(tmp) / "微信风格回复助手.exe"
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe_path)):
                config_path = settings_module.default_config_path()
                memory_path = memory_module.default_memory_path()

            self.assertEqual(config_path, Path(tmp) / "user_data" / "settings.json")
            self.assertEqual(memory_path, Path(tmp) / "user_data" / "memory.json")


class BuildReleaseTests(unittest.TestCase):
    def test_build_release_collects_dynamic_training_import_dependencies(self):
        import build_release

        required = set(build_release.REQUIRED_IMPORTS) | set(build_release.COLLECT_ALL_PACKAGES)

        self.assertIn("xlrd", required)


if __name__ == "__main__":
    unittest.main()
