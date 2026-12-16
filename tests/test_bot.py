import asyncio
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.ext import CommandHandler

os.environ.setdefault("TELEGRAM_TOKEN", "test-token")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")
os.environ.setdefault("NOTION_TOKEN", "test-notion-token")
os.environ.setdefault("NOTION_DATABASE_ID", "test-notion-db")
os.environ.setdefault("ALLOWED_USER_ID", "1")

import bot
from services import roast
from services.state_store import StateStore


class ApplicationSetupTests(unittest.TestCase):
    def _build_defaults(self, silent):
        builder = FakeApplicationBuilder(FakePollingApplication())
        with patch.object(bot, "ApplicationBuilder", return_value=builder), \
                patch.object(bot.settings, "silent_notifications", silent):
            bot.main()
        return builder.defaults_value

    def test_main_wires_silent_notifications_into_defaults(self):
        defaults = self._build_defaults(True)
        self.assertTrue(defaults.disable_notification)

    def test_main_respects_disabled_silent_notifications(self):
        defaults = self._build_defaults(False)
        self.assertFalse(defaults.disable_notification)


class PreviewRenderingTests(unittest.TestCase):
    def test_preview_text_combines_title_body_and_tags_with_html_escaping(self):
        entry_date = bot._default_entry_date()
        preview = bot._preview_text("Title <x>", "Body & notes", ["Daily", "work & life"], entry_date)

        self.assertEqual(
            preview,
            "<b>Title &lt;x&gt;</b>\n\n"
            "Body &amp; notes\n\n"
            f"Date: <code>{bot._entry_date_label(entry_date)}</code>\n\n"
            "<code>Daily</code> <code>work &amp; life</code>",
        )

    def test_preview_text_truncates_body_to_telegram_message_limit(self):
        entry_date = bot._default_entry_date()
        body = "x" * (bot.TELEGRAM_MESSAGE_LIMIT + 500)

        preview = bot._preview_text("Long voice transcript", body, [], entry_date)

        self.assertLessEqual(len(preview), bot.TELEGRAM_MESSAGE_LIMIT)
        self.assertIn("Preview truncated", preview)
        self.assertIn("Page 1/", preview)
        self.assertIn("Full text is kept", preview)
        self.assertNotEqual(preview, body)

    def test_preview_text_can_render_later_truncated_pages(self):
        entry_date = bot._default_entry_date()
        body = "\n".join(f"line {i:03d} " + "x" * 80 for i in range(120))

        first_page = bot._render_preview("Long voice transcript", body, [], entry_date, page=0)
        second_page = bot._render_preview("Long voice transcript", body, [], entry_date, page=1)

        self.assertTrue(first_page.truncated)
        self.assertGreater(first_page.page_count, 1)
        self.assertEqual(second_page.page, 1)
        self.assertEqual(second_page.page_count, first_page.page_count)
        self.assertLessEqual(len(second_page.text), bot.TELEGRAM_MESSAGE_LIMIT)
        self.assertIn(f"Page 2/{second_page.page_count}", second_page.text)
        self.assertNotEqual(first_page.text, second_page.text)

    def test_preview_keyboard_scopes_every_callback_to_entry_id(self):
        keyboard = bot._preview_keyboard(
            "entry-1",
            entry_date=bot._default_entry_date(),
        )
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertEqual(
            callback_data,
            [
                "pick_date:entry-1",
                "roast:entry-1",
                "save:entry-1",
                "cancel:entry-1",
            ],
        )
        labels = [button.text for row in keyboard.inline_keyboard for button in row]
        self.assertIn("Retry save", labels)

    def test_preview_keyboard_adds_top_pagination_row_only_when_truncated(self):
        keyboard = bot._preview_keyboard(
            "entry-1",
            entry_date=bot._default_entry_date(),
            show_pagination=True,
            preview_page=1,
            page_count=3,
        )
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertEqual(
            callback_data[:2],
            ["preview_page:entry-1:0", "preview_page:entry-1:2"],
        )

    def test_date_picker_keyboard_lists_last_seven_days_with_exit_paths(self):
        keyboard = bot._date_picker_keyboard("entry-1", selected_date=bot._default_entry_date())
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertEqual(
            [data for data in callback_data if data.startswith("set_date:entry-1:")],
            [f"set_date:entry-1:{entry_date}" for entry_date in bot._entry_date_options()],
        )
        self.assertEqual(callback_data[-2:], ["back_to_preview:entry-1", "cancel:entry-1"])

    def test_entry_date_options_use_configured_diary_day(self):
        with patch.object(bot, "diary_today", return_value=date(2026, 6, 21)):
            self.assertEqual(bot._default_entry_date(), "2026-06-21")
            self.assertEqual(
                bot._entry_date_options(),
                [
                    "2026-06-21",
                    "2026-06-20",
                    "2026-06-19",
                    "2026-06-18",
                    "2026-06-17",
                    "2026-06-16",
                    "2026-06-15",
                ],
            )

    def test_duplicate_voice_keyboard_scopes_actions_to_message_key(self):
        keyboard = bot._duplicate_voice_keyboard("123:10")
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertEqual(callback_data, ["add_duplicate:123:10", "cancel_duplicate:123:10"])

    def test_retry_processing_keyboard_scopes_action_to_message_key(self):
        keyboard = bot._retry_processing_keyboard("123:10")
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertEqual(callback_data, ["retry_process:123:10"])

    def test_callback_payload_parses_action_and_entry_id(self):
        update = SimpleNamespace(callback_query=SimpleNamespace(data="save:entry-1"))

        self.assertEqual(bot._callback_payload(update), ("save", "entry-1"))

    def test_callback_payload_ignores_date_value_when_parsing_entry_id(self):
        update = SimpleNamespace(callback_query=SimpleNamespace(data="set_date:entry-1:2026-06-08"))

        self.assertEqual(bot._callback_payload(update), ("set_date", "entry-1"))
        self.assertEqual(bot._callback_value(update), "2026-06-08")

    def test_callback_payload_rejects_unscoped_data(self):
        update = SimpleNamespace(callback_query=SimpleNamespace(data="save"))

        self.assertEqual(bot._callback_payload(update), (None, None))

    def test_telegram_message_url_prefers_native_message_link(self):
        message = SimpleNamespace(
            chat_id=-100123,
            message_id=10,
            link="https://t.me/c/123/10",
        )

        self.assertEqual(bot._telegram_message_url(message), "https://t.me/c/123/10")

    def test_telegram_message_url_builds_clickable_bot_deeplink_for_private_chat(self):
        message = SimpleNamespace(chat_id=123, message_id=10)

        self.assertEqual(
            bot._telegram_message_url(message, "diary_bot"),
            "https://t.me/diary_bot?start=src_123_10",
        )

    def test_telegram_message_url_falls_back_to_private_chat_protocol_link_without_bot_username(self):
        self.assertEqual(
            bot._telegram_message_url_from_ids(123, 10),
            "tg://openmessage?user_id=123&message_id=10",
        )

    def test_telegram_message_url_builds_private_supergroup_web_link_from_chat_id(self):
        self.assertEqual(
            bot._telegram_message_url_from_ids(-1009876543210, 77),
            "https://t.me/c/9876543210/77",
        )

    def test_entry_metadata_uses_voice_file_facts_for_deduplication(self):
        metadata = bot._entry_metadata({
            "kind": "voice",
            "chat_id": 123,
            "message_id": 10,
            "source_message_url": "tg://openmessage?user_id=123&message_id=10",
            "file_unique_id": "voice-unique",
            "duration": 42,
            "file_size": 1000,
        }, "transcribed text")

        self.assertEqual(metadata, {
            "source": "voice",
            "telegram_chat_id": 123,
            "telegram_message_id": 10,
            "source_message_url": "tg://openmessage?user_id=123&message_id=10",
            "voice_file_unique_id": "voice-unique",
            "audio_duration": 42,
            "audio_file_size": 1000,
        })

    def test_entry_metadata_hashes_manual_text_for_exact_deduplication(self):
        metadata = bot._entry_metadata({
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
        }, "exact text")

        self.assertEqual(metadata["source"], "text")
        self.assertEqual(metadata["telegram_chat_id"], 123)
        self.assertEqual(metadata["telegram_message_id"], 10)
        self.assertEqual(metadata["source_message_url"], "tg://openmessage?user_id=123&message_id=10")
        self.assertEqual(metadata["source_text_hash"], bot._source_text_hash("exact text"))

    def test_entry_metadata_uses_bot_deeplink_for_private_chat_when_username_is_available(self):
        metadata = bot._entry_metadata({
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
        }, "exact text", bot_username="@diary_bot")

        self.assertEqual(metadata["source_message_url"], "https://t.me/diary_bot?start=src_123_10")

    def test_entry_metadata_upgrades_stored_protocol_link_when_bot_username_is_available(self):
        metadata = bot._entry_metadata({
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
            "source_message_url": "tg://openmessage?user_id=123&message_id=10",
        }, "exact text", bot_username="diary_bot")

        self.assertEqual(metadata["source_message_url"], "https://t.me/diary_bot?start=src_123_10")


class ReplyToSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_to_source_uses_reply_parameters_for_stored_message(self):
        fake_bot = FakeSendBot()
        message_ref = bot.StoredMessageRef(fake_bot, chat_id=123, message_id=456)

        message = await bot._reply_to_source(message_ref, "Processing", parse_mode="HTML")

        self.assertEqual(message.message_id, 999)
        self.assertEqual(fake_bot.sent_messages[0]["chat_id"], 123)
        self.assertEqual(fake_bot.sent_messages[0]["text"], "Processing")
        self.assertEqual(fake_bot.sent_messages[0]["parse_mode"], "HTML")
        reply_parameters = fake_bot.sent_messages[0]["reply_parameters"]
        self.assertEqual(reply_parameters.message_id, 456)
        self.assertTrue(reply_parameters.allow_sending_without_reply)

    async def test_start_source_deeplink_sends_reply_to_original_message(self):
        fake_bot = FakeSendBot()
        source_message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=source_message)
        fake_context = SimpleNamespace(bot=fake_bot, args=["src_123_456"])

        await bot.handle_start(update, fake_context)

        self.assertEqual(len(fake_bot.sent_messages), 1)
        sent = fake_bot.sent_messages[0]
        self.assertEqual(sent["chat_id"], 123)
        self.assertEqual(sent["text"], "Source message")
        self.assertEqual(sent["reply_parameters"].message_id, 456)
        self.assertFalse(sent["reply_parameters"].allow_sending_without_reply)
        source_message.reply_text.assert_not_awaited()


class CreatePreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_preview_edits_existing_processing_reply_and_persists_draft(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        fake_state_store.messages["123:10"] = {
            "kind": "voice",
            "chat_id": 123,
            "message_id": 10,
            "file_unique_id": "voice-unique",
            "duration": 12,
            "file_size": 345,
        }

        fake_formatter = AsyncMock(return_value=("Title", "Body", ["work"]))
        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-1"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(
                source_message,
                fake_context,
                "raw transcription",
                message_key="123:10",
                preview_message=processing_message,
            )

        entry_date = bot._default_entry_date()
        fake_formatter.assert_awaited_once_with("raw transcription", language="en", rules=[])
        self.assertEqual(fake_context.bot.edits[0]["text"], "Saving to Notion...")
        edit = fake_context.bot.edits[-1]
        self.assertEqual(edit["chat_id"], 123)
        self.assertEqual(edit["message_id"], 20)
        self.assertEqual(edit["text"], bot._preview_text("Title", "Body", ["work"], entry_date, language="en"))
        self.assertEqual(edit["parse_mode"], "HTML")
        self.assertEqual(fake_state_store.marked_drafted, [("123:10", "entry-1")])
        self.assertEqual(fake_state_store.saved_drafts[0]["preview_msg_id"], 20)
        self.assertEqual(fake_state_store.saved_drafts[0]["entry_date"], entry_date)
        self.assertEqual(fake_state_store.saved_drafts[0]["raw_text"], "raw transcription")
        self.assertEqual(
            fake_state_store.saved_drafts[0]["metadata"]["source_message_url"],
            "https://t.me/diary_bot?start=src_123_10",
        )
        self.assertEqual(fake_state_store.saved_drafts[0]["metadata"]["voice_file_unique_id"], "voice-unique")
        self.assertFalse(fake_state_store.saved_drafts[0]["allow_duplicate"])
        self.assertIn("entry-1", fake_context.user_data[bot.DRAFTS_KEY])

    async def test_create_preview_sends_new_reply_when_no_processing_message_exists(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeSendBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(
            chat_id=123,
            message_id=10,
            get_bot=lambda: fake_context.bot,
        )

        fake_formatter = AsyncMock(return_value=("Title", "Body", []))
        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-2"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(source_message, fake_context, "plain text")

        fake_formatter.assert_awaited_once_with("plain text", language="en", rules=[])
        self.assertEqual(len(fake_context.bot.sent_messages), 1)
        reply_parameters = fake_context.bot.sent_messages[0]["reply_parameters"]
        self.assertEqual(reply_parameters.message_id, 10)
        self.assertTrue(reply_parameters.allow_sending_without_reply)
        self.assertEqual(fake_state_store.saved_drafts[0]["preview_msg_id"], 999)

    async def test_create_preview_keeps_full_text_when_telegram_preview_is_truncated(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        long_text = "x" * (bot.TELEGRAM_MESSAGE_LIMIT + 500)
        long_formatted = "y" * (bot.TELEGRAM_MESSAGE_LIMIT + 500)
        fake_formatter = AsyncMock(return_value=("Title", long_formatted, []))

        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-long"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(
                source_message,
                fake_context,
                long_text,
                message_key="123:10",
                preview_message=processing_message,
            )

        edit_text = fake_context.bot.edits[-1]["text"]
        keyboard = fake_context.bot.edits[-1]["reply_markup"]
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        self.assertLessEqual(len(edit_text), bot.TELEGRAM_MESSAGE_LIMIT)
        self.assertIn("Preview truncated", edit_text)
        self.assertIn("Page 1/", edit_text)
        self.assertEqual(callback_data[:2], ["preview_page:entry-long:0", "preview_page:entry-long:1"])
        self.assertEqual(fake_state_store.saved_drafts[0]["text"], long_formatted)
        self.assertEqual(fake_state_store.saved_drafts[0]["raw_text"], long_text)
        self.assertEqual(fake_state_store.saved_drafts[0]["preview_page"], 0)

    async def test_create_preview_applies_formatted_text_by_default(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        fake_formatter = AsyncMock(return_value=("Title", "formatted body", []))

        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-fmt"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(
                source_message,
                fake_context,
                "raw transcription",
                message_key="123:10",
                preview_message=processing_message,
            )

        draft = fake_state_store.saved_drafts[0]
        self.assertEqual(draft["text"], "formatted body")
        self.assertEqual(draft["raw_text"], "raw transcription")
        keyboard = fake_context.bot.edits[0]["reply_markup"]
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        self.assertNotIn("unformat:entry-fmt", callback_data)
        self.assertNotIn("format:entry-fmt", callback_data)

    async def test_create_preview_hides_format_when_formatted_text_matches_raw_text(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        fake_formatter = AsyncMock(return_value=("Title", "raw transcription", []))

        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-raw"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(
                source_message,
                fake_context,
                "raw transcription",
                message_key="123:10",
                preview_message=processing_message,
            )

        keyboard = fake_context.bot.edits[0]["reply_markup"]
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        self.assertNotIn("format:entry-raw", callback_data)

    async def test_create_preview_schedules_profile_refresh(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(
            bot=FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        fake_formatter = AsyncMock(return_value=("Title", "Body", []))

        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-refresh"),
            patch.object(bot.roast, "is_configured", return_value=False),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as fake_update,
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(
                source_message,
                fake_context,
                "plain text",
                message_key="123:10",
                preview_message=processing_message,
            )

        self.assertEqual(len(fake_context.application.created_tasks), 1)
        # The preview message carries the note about whatever the entry taught.
        fake_update.assert_called_once_with("plain text", processing_message, language="en")


class AutosaveTests(unittest.IsolatedAsyncioTestCase):
    async def _process_text(self, save_entry, fake_bot=None):
        fake_state_store = FakeStateStore()
        fake_state_store.messages["123:10"] = {
            "key": "123:10",
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
            "text": "plain text",
        }
        fake_context = SimpleNamespace(
            bot=fake_bot or FakeEditBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(chat_id=123, message_id=10)
        processing_message = SimpleNamespace(chat_id=123, message_id=20)
        with (
            patch.object(bot, "format_entry", new=AsyncMock(return_value=("Title", "Body", ["work"]))),
            patch.object(bot, "_new_entry_id", return_value="entry-1"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=save_entry),
            patch.object(bot.roast, "is_configured", return_value=True),
            patch.object(bot, "_roast_draft", new=AsyncMock()) as auto_roast,
            patch.object(bot.logger, "exception"),
        ):
            await bot._process_text_record(
                fake_state_store.messages["123:10"],
                source_message,
                fake_context,
                status_message=processing_message,
            )
        auto_roast.assert_called_once_with(
            processing_message, fake_context, fake_context.user_data[bot.DRAFTS_KEY]["entry-1"],
        )
        self.assertEqual(len(fake_context.application.created_tasks), 2)
        return fake_state_store, fake_context

    def _final(self, fake_context):
        final = fake_context.bot.edits[-1]
        buttons = [b for row in final["reply_markup"].inline_keyboard for b in row]
        return final, buttons

    async def test_autosave_writes_notion_and_shows_saved_buttons(self):
        save_entry = AsyncMock(return_value=SAVED)
        fake_state_store, fake_context = await self._process_text(save_entry)

        save_entry.assert_awaited_once()
        draft = fake_context.user_data[bot.DRAFTS_KEY]["entry-1"]
        self.assertEqual(draft["page_id"], "page-1")
        self.assertEqual(fake_state_store.marked_saved, ["123:10"])
        self.assertEqual(fake_state_store.marked_failed, [])
        self.assertEqual(fake_context.bot.edits[0]["text"], "Preparing preview...")
        first = fake_context.bot.edits[1]
        self.assertEqual(first["text"], "Saving to Notion...")
        self.assertIn("save:entry-1", [b.callback_data for row in first["reply_markup"].inline_keyboard for b in row])
        final, buttons = self._final(fake_context)
        self.assertIn("Title", final["text"])
        self.assertIn("https://www.notion.so/page1", [b.url for b in buttons])
        self.assertNotIn("save:entry-1", [b.callback_data for b in buttons])

    async def test_autosave_failure_keeps_draft_with_retry_save(self):
        fake_state_store, fake_context = await self._process_text(AsyncMock(side_effect=RuntimeError("down")))

        self.assertEqual(fake_state_store.marked_failed, [])
        self.assertEqual(fake_state_store.marked_drafted, [("123:10", "entry-1")])
        self.assertNotIn("page_id", fake_context.user_data[bot.DRAFTS_KEY]["entry-1"])
        final, buttons = self._final(fake_context)
        self.assertIn("Not saved to Notion: down", final["text"])
        retry = next(b for b in buttons if b.callback_data == "save:entry-1")
        self.assertEqual(retry.text, "Retry save")
        self.assertIn("cancel:entry-1", [b.callback_data for b in buttons])

    async def test_autosave_telegram_error_never_marks_message_failed(self):
        class FailingPreviewBot(FakeEditBot):
            async def edit_message_text(self, **kwargs):
                await super().edit_message_text(**kwargs)
                if kwargs.get("parse_mode") == "HTML":
                    raise RuntimeError("telegram down")

        fake_bot = FailingPreviewBot()
        fake_state_store, fake_context = await self._process_text(AsyncMock(return_value=SAVED), fake_bot)

        self.assertEqual(fake_state_store.marked_saved, ["123:10"])
        self.assertEqual(fake_state_store.marked_failed, [])
        self.assertNotIn("status", fake_state_store.messages["123:10"])
        callbacks = [
            b.callback_data
            for edit in fake_bot.edits if edit.get("reply_markup")
            for row in edit["reply_markup"].inline_keyboard for b in row
        ]
        self.assertFalse(any((c or "").startswith("retry_process:") for c in callbacks))

    async def test_autosave_duplicate_offers_add_anyway(self):
        fake_state_store, fake_context = await self._process_text(
            AsyncMock(return_value=SimpleNamespace(created=False, page_id="old-page"))
        )

        self.assertEqual(fake_state_store.marked_saved, [])
        self.assertNotIn("page_id", fake_context.user_data[bot.DRAFTS_KEY]["entry-1"])
        final, buttons = self._final(fake_context)
        self.assertIn("already been added", final["text"])
        self.assertEqual(buttons[0].callback_data, "save_anyway:entry-1")


class DuplicateVoiceFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_voice_warns_and_waits_when_voice_was_already_saved(self):
        fake_state_store = FakeStateStore()
        fake_state_store.duplicate_voice = {"key": "123:10", "status": "saved"}
        fake_context = SimpleNamespace(
            bot=FakeSendBot(),
            application=FakeApplication(),
            user_data={},
        )
        voice = SimpleNamespace(
            file_id="file-2",
            file_unique_id="voice-unique",
            duration=42,
            file_size=1000,
        )
        message = SimpleNamespace(
            chat_id=123,
            message_id=11,
            voice=voice,
            date=None,
            get_bot=lambda: fake_context.bot,
        )
        update = SimpleNamespace(effective_message=message)

        with patch.object(bot, "state_store", fake_state_store):
            await bot.handle_voice(update, fake_context)

        self.assertEqual(fake_state_store.marked_duplicate_pending, [("123:11", "123:10")])
        self.assertEqual(fake_context.application.created_tasks, [])
        self.assertIn("already been added", fake_context.bot.sent_messages[0]["text"])
        keyboard = fake_context.bot.sent_messages[0]["reply_markup"]
        self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "add_duplicate:123:11")

    async def test_duplicate_callback_confirms_and_starts_processing(self):
        fake_state_store = FakeStateStore()
        fake_state_store.messages["123:11"] = {
            "key": "123:11",
            "kind": "voice",
            "chat_id": 123,
            "message_id": 11,
        }
        fake_context = SimpleNamespace(
            bot=FakeSendBot(),
            application=FakeApplication(close_coroutines=True),
            user_data={},
        )
        fake_query = FakeQuery(data="add_duplicate:123:11")
        update = SimpleNamespace(callback_query=fake_query)

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_process_message_record", new=AsyncMock()),
        ):
            await bot.duplicate_callback(update, fake_context)

        self.assertEqual(fake_state_store.marked_duplicate_confirmed, ["123:11"])
        self.assertEqual(fake_query.edits[0]["text"], "Adding this voice message anyway...")
        self.assertEqual(len(fake_context.application.created_tasks), 1)


class RetryProcessingFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_text_processing_shows_retry_button(self):
        fake_state_store = FakeStateStore()
        fake_state_store.messages["123:10"] = {
            "key": "123:10",
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
            "text": "raw text",
        }
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        status_message = SimpleNamespace(chat_id=123, message_id=20)

        with (
            patch.object(bot, "format_entry", new=AsyncMock(side_effect=RuntimeError("formatter failed"))),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot.logger, "exception"),
        ):
            await bot._process_text_record(
                fake_state_store.messages["123:10"],
                SimpleNamespace(chat_id=123, message_id=10),
                fake_context,
                status_message=status_message,
            )

        self.assertEqual(fake_state_store.marked_failed, [("123:10", "formatter failed")])
        self.assertEqual(fake_context.bot.edits[0]["text"], "Preparing preview...")
        self.assertIn("Error: formatter failed", fake_context.bot.edits[1]["text"])
        keyboard = fake_context.bot.edits[1]["reply_markup"]
        self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "retry_process:123:10")

    async def test_retry_processing_callback_restarts_message_processing(self):
        fake_state_store = FakeStateStore()
        fake_state_store.messages["123:10"] = {
            "key": "123:10",
            "kind": "text",
            "status": "failed",
            "chat_id": 123,
            "message_id": 10,
            "text": "raw text",
        }
        fake_context = SimpleNamespace(
            bot=FakeSendBot(),
            application=FakeApplication(close_coroutines=True),
            user_data={},
        )
        fake_query = FakeQuery(data="retry_process:123:10")
        update = SimpleNamespace(callback_query=fake_query)
        fake_processor = AsyncMock()

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_process_message_record", new=fake_processor),
        ):
            await bot.retry_processing_callback(update, fake_context)

        self.assertEqual(fake_query.edits[0]["text"], "Retrying...")
        self.assertEqual(len(fake_context.application.created_tasks), 1)
        fake_processor.assert_called_once()
        args, kwargs = fake_processor.call_args
        self.assertEqual(args[0], "123:10")
        self.assertEqual(args[1].chat_id, 123)
        self.assertEqual(args[1].message_id, 10)
        self.assertIs(args[2], fake_context)
        self.assertIs(kwargs["status_message"], fake_query.message)


class RetryVoiceFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_auxiliary_voice_errors_offer_retry(self):
        cases = [
            ("chat_voice", lambda update, context: bot._handle_chat_mode_voice(update, context)),
            ("roast_followup", lambda update, context: bot._handle_roast_voice_followup(
                update, context, [{"role": "user", "content": "earlier"}]
            )),
            ("draft_voice_reply", lambda update, context: bot._handle_draft_voice_reply(
                update, context, {"id": "draft-1", "text": "entry"}
            )),
            ("memory_focus", lambda update, context: bot._receive_memory_focus_voice(update, context)),
        ]
        for purpose, run in cases:
            for outcome in ("error", "empty"):
                with self.subTest(purpose=purpose, outcome=outcome):
                    await self._assert_voice_failure(purpose, run, outcome)

    async def _assert_voice_failure(self, purpose, run, outcome):
        fake_bot = FakeRoastBot()
        store = FakeStateStore()
        message = SimpleNamespace(
            chat_id=123, message_id=10,
            voice=SimpleNamespace(file_id="voice-file"),
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(
            effective_message=message, effective_chat=SimpleNamespace(id=123),
        )
        context = SimpleNamespace(bot=fake_bot)
        transcription = AsyncMock(
            side_effect=RuntimeError("rate limited") if outcome == "error" else None,
            return_value="",
        )
        with (
            patch.object(bot, "state_store", store),
            patch.object(bot, "_transcribe_voice_file", new=transcription),
            patch.object(bot.logger, "exception"),
            patch.object(bot.roast, "is_configured", return_value=True),
        ):
            await run(update, context)

        self.assertEqual(store.voice_retries["123:10"]["purpose"], purpose)
        self.assertEqual(store.voice_retries["123:10"]["file_id"], "voice-file")
        self.assertEqual(
            fake_bot.edits[-1]["reply_markup"].inline_keyboard[0][0].callback_data,
            "retry_voice:123:10",
        )

    async def test_voice_retry_callback_replays_saved_context(self):
        cases = {
            "chat_voice": "_handle_chat_mode_voice",
            "roast_followup": "_handle_roast_voice_followup",
            "draft_voice_reply": "_handle_draft_voice_reply",
            "memory_focus": "_receive_memory_focus_voice",
        }
        for purpose, handler_name in cases.items():
            with self.subTest(purpose=purpose):
                store = FakeStateStore()
                store.voice_retries["123:10"] = {
                    "chat_id": 123, "message_id": 10, "file_id": "voice-file",
                    "purpose": purpose, "language": "en",
                    "chain": [{"role": "user", "content": "earlier"}],
                    "draft_id": "draft-1",
                }
                fake_query = FakeQuery(data="retry_voice:123:10")
                fake_bot = FakeRoastBot()
                context = SimpleNamespace(bot=fake_bot, user_data={"drafts": {}})
                update = SimpleNamespace(callback_query=fake_query)
                replay_handler = AsyncMock()
                with (
                    patch.object(bot, "state_store", store),
                    patch.object(bot, handler_name, new=replay_handler),
                    patch.object(bot, "_get_draft", return_value={"id": "draft-1"}),
                ):
                    await bot.retry_voice_callback(update, context)
                self.assertEqual(fake_query.edits[0]["text"], "Retrying...")
                replay_handler.assert_awaited_once()
                args, kwargs = replay_handler.await_args
                self.assertEqual(args[0].effective_message.voice.file_id, "voice-file")
                self.assertIs(kwargs["status_message"], fake_query.message)

    async def test_chat_voice_retry_processes_original_file_and_clears_retry(self):
        store = FakeStateStore()
        store.voice_retries["123:10"] = {
            "chat_id": 123, "message_id": 10, "file_id": "voice-file",
            "purpose": "chat_voice", "language": "en",
        }
        fake_query = FakeQuery(data="retry_voice:123:10")
        fake_bot = FakeRoastBot()
        context = SimpleNamespace(bot=fake_bot, application=FakeApplication(close_coroutines=True))
        transcription = AsyncMock(return_value="spoken text")
        with (
            patch.object(bot, "state_store", store),
            patch.object(bot, "_transcribe_voice_file", new=transcription),
            patch.object(bot, "_prepare_chat_chain", new=AsyncMock(return_value=[
                {"role": "user", "content": "spoken text"},
            ])),
            patch.object(bot, "_run_roast", new=AsyncMock(return_value=True)),
        ):
            await bot.retry_voice_callback(SimpleNamespace(callback_query=fake_query), context)

        transcription.assert_awaited_once_with(context, "voice-file")
        self.assertEqual(store.voice_retries, {})

    async def test_failed_chat_voice_roast_keeps_retry_without_duplicating_chain(self):
        store = FakeStateStore()
        fake_bot = FakeRoastBot()
        message = SimpleNamespace(
            chat_id=123, message_id=10, voice=SimpleNamespace(file_id="voice-file"),
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(effective_message=message)
        context = SimpleNamespace(bot=fake_bot, application=FakeApplication(close_coroutines=True))
        bot._chat_mode_chains.pop(123, None)
        with (
            patch.object(bot, "state_store", store),
            patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="spoken text")),
            patch.object(bot, "_prepare_chat_chain", new=AsyncMock(return_value=[
                {"role": "user", "content": "spoken text"},
            ])),
            patch.object(bot, "_run_roast", new=AsyncMock(return_value=False)),
            patch.object(bot.roast, "is_configured", return_value=True),
        ):
            await bot._handle_chat_mode_voice(update, context)

        self.assertNotIn(123, bot._chat_mode_chains)
        self.assertIn("123:10", store.voice_retries)


class FormatDraftFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_formatted_draft_keyboard_hides_format_and_original(self):
        draft = {
            "id": "entry-1",
            "title": "Title",
            "text": "formatted body",
            "raw_text": "raw transcription",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
        }

        keyboard = bot._preview_keyboard_for_draft(draft)
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertNotIn("unformat:entry-1", callback_data)
        self.assertNotIn("format:entry-1", callback_data)

    async def test_unformatted_draft_keyboard_hides_format_without_formatted_text(self):
        draft = {
            "id": "entry-1",
            "title": "Title",
            "text": "raw transcription",
            "raw_text": "raw transcription",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
        }

        keyboard = bot._preview_keyboard_for_draft(draft)
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]

        self.assertNotIn("format:entry-1", callback_data)
        self.assertNotIn("unformat:entry-1", callback_data)

    async def test_reply_to_draft_preview_updates_draft_via_ai(self):
        draft = {
            "id": "entry-1",
            "title": "Old Title",
            "text": "Old text",
            "raw_text": "Original speech",
            "tags": ["work"],
            "chat_id": 123,
            "preview_msg_id": 20,
            "entry_date": bot._default_entry_date(),
            "metadata": {},
        }
        user_msg = SimpleNamespace(
            text="поправь тайтл на Встреча и добавь тег важные",
            reply_to_message=SimpleNamespace(message_id=20),
            message_id=60,
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )
        fake_bot = FakeEditBot()
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={bot.DRAFTS_KEY: {"entry-1": draft}},
        )
        fake_state_store = FakeStateStore()
        fake_state_store.rules = [SimpleNamespace(id="r1", text="always keep concise")]

        async def fake_edit_entry_draft(**kwargs):
            self.assertEqual(kwargs["instruction"], "поправь тайтл на Встреча и добавь тег важные")
            self.assertEqual(kwargs["current_title"], "Old Title")
            self.assertEqual(kwargs["current_tags"], ["work"])
            self.assertEqual(kwargs["rules"], fake_state_store.rules)
            return "Встреча", "Old text", ["work", "важные"]

        with patch.object(bot, "state_store", fake_state_store), \
                patch.object(bot, "edit_entry_draft", new=fake_edit_entry_draft):
            await bot.receive_edit_reply(update, context)

        self.assertEqual(draft["title"], "Встреча")
        self.assertEqual(draft["tags"], ["work", "важные"])
        self.assertIn(60, draft.get("thread_msg_ids", []))
        self.assertEqual(fake_state_store.saved_drafts[-1]["title"], "Встреча")
        self.assertTrue(len(fake_bot.edits) > 0)
        self.assertIn("Встреча", fake_bot.edits[-1]["text"])

    async def test_voice_reply_to_draft_preview_transcribes_and_updates_draft(self):
        draft = {
            "id": "entry-1",
            "title": "Title",
            "text": "Text",
            "raw_text": "Raw",
            "tags": ["work"],
            "chat_id": 123,
            "preview_msg_id": 20,
            "entry_date": bot._default_entry_date(),
            "metadata": {},
        }
        voice = SimpleNamespace(file_id="voice-file-id")
        fake_bot = FakeRoastBot()
        user_msg = SimpleNamespace(
            voice=voice,
            reply_to_message=SimpleNamespace(message_id=20),
            message_id=61,
            chat_id=123,
            get_bot=lambda: fake_bot,
            reply_text=AsyncMock(return_value=SimpleNamespace(message_id=99)),
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={bot.DRAFTS_KEY: {"entry-1": draft}},
        )
        fake_state_store = FakeStateStore()

        async def fake_edit_entry_draft(**kwargs):
            self.assertEqual(kwargs["instruction"], "добавь тег sport")
            return "Title", "Text", ["work", "sport"]

        with patch.object(bot, "state_store", fake_state_store), \
                patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="добавь тег sport")), \
                patch.object(bot, "edit_entry_draft", new=fake_edit_entry_draft):
            await bot.handle_voice(update, context)

        self.assertEqual(draft["tags"], ["work", "sport"])
        self.assertEqual(fake_state_store.saved_drafts[-1]["tags"], ["work", "sport"])

    async def test_create_preview_passes_stored_rules_to_format_entry(self):
        fake_state_store = FakeStateStore()
        fake_state_store.rules = [SimpleNamespace(id="r1", text="always add tag work")]
        fake_context = SimpleNamespace(
            bot=FakeSendBot(),
            user_data={},
            application=FakeApplication(close_coroutines=True),
        )
        source_message = SimpleNamespace(
            chat_id=123,
            message_id=10,
            get_bot=lambda: fake_context.bot,
        )
        fake_formatter = AsyncMock(return_value=("Title", "Body", ["work"]))
        with (
            patch.object(bot, "format_entry", new=fake_formatter),
            patch.object(bot, "_new_entry_id", return_value="entry-3"),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()),
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
        ):
            await bot._create_preview(source_message, fake_context, "voice note")

        fake_formatter.assert_awaited_once_with("voice note", language="en", rules=fake_state_store.rules)


class DatePickerFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_entry_date_persists_and_returns_to_preview(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        selected_date = bot._entry_date_options()[1]
        draft = {
            "id": "entry-1",
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "chat_id": 123,
            "preview_msg_id": 20,
            "entry_date": bot._default_entry_date(),
        }
        update = SimpleNamespace(
            callback_query=SimpleNamespace(data=f"set_date:entry-1:{selected_date}")
        )

        with patch.object(bot, "state_store", fake_state_store):
            await bot._set_entry_date(update, fake_context, draft)

        self.assertEqual(draft["entry_date"], selected_date)
        self.assertEqual(fake_state_store.saved_drafts[-1]["entry_date"], selected_date)
        self.assertEqual(fake_context.bot.edits[0]["text"], bot._preview_text("Title", "Text", ["work"], selected_date))


class PreviewPageFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_preview_page_persists_and_edits_same_preview_message(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        entry_date = bot._default_entry_date()
        draft = {
            "id": "entry-1",
            "title": "Title",
            "text": "\n".join(f"line {i:03d} " + "x" * 80 for i in range(120)),
            "tags": ["work"],
            "chat_id": 123,
            "preview_msg_id": 20,
            "entry_date": entry_date,
            "preview_page": 0,
        }
        update = SimpleNamespace(callback_query=SimpleNamespace(data="preview_page:entry-1:1"))

        with patch.object(bot, "state_store", fake_state_store):
            await bot._set_preview_page(update, fake_context, draft)

        self.assertEqual(draft["preview_page"], 1)
        self.assertEqual(fake_state_store.saved_drafts[-1]["preview_page"], 1)
        self.assertEqual(fake_context.bot.edits[0]["message_id"], 20)
        self.assertIn("Page 2/", fake_context.bot.edits[0]["text"])


class CancelDraftTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_draft_removes_persisted_and_in_memory_draft(self):
        fake_state_store = FakeStateStore()
        fake_query = FakeQuery()
        fake_context = SimpleNamespace(user_data={
            bot.DRAFTS_KEY: {
                "entry-1": {
                    "id": "entry-1",
                    "message_key": "123:10",
                }
            }
        })
        draft = fake_context.user_data[bot.DRAFTS_KEY]["entry-1"]

        with patch.object(bot, "state_store", fake_state_store):
            await bot._cancel_draft(fake_query, fake_context, "entry-1", draft)

        self.assertNotIn("entry-1", fake_context.user_data[bot.DRAFTS_KEY])
        self.assertEqual(fake_state_store.marked_cancelled, ["123:10"])
        self.assertEqual(fake_state_store.removed_drafts, ["entry-1"])
        self.assertEqual(fake_query.edits[0]["text"], "Cancelled.")


class SaveDraftTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_draft_keeps_draft_and_retry_button_when_notion_save_fails(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {}})
        draft = {
            "id": "entry-1",
            "chat_id": 123,
            "preview_msg_id": 20,
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
            "message_key": "123:10",
            "saving": False,
        }
        calls = []

        async def failing_save_entry(
            title,
            text,
            tags,
            metadata=None,
            entry_date=None,
            allow_duplicate=False,
            original_text=None,
        ):
            calls.append((title, text, tags, metadata, entry_date, allow_duplicate, original_text))
            raise RuntimeError("notion timeout")

        with (
            patch.object(bot, "save_entry", new=failing_save_entry),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot.logger, "exception"),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertFalse(draft["saving"])
        self.assertEqual(calls[0][4], draft["entry_date"])
        self.assertFalse(calls[0][5])
        self.assertEqual(calls[0][6], "Text")
        self.assertEqual(fake_state_store.saved_drafts[-1]["id"], "entry-1")
        self.assertEqual(fake_context.bot.edits[0]["text"], "Saving to Notion...")
        self.assertIn("Not saved to Notion: notion timeout", fake_context.bot.edits[1]["text"])
        self.assertIn("Press Retry save", fake_context.bot.edits[1]["text"])
        self.assertEqual(fake_context.bot.edits[1]["message_id"], 20)
        callbacks = [b.callback_data for row in fake_context.bot.edits[1]["reply_markup"].inline_keyboard for b in row]
        self.assertIn("save:entry-1", callbacks)
        self.assertIn("cancel:entry-1", callbacks)

    async def test_save_draft_keeps_draft_and_offers_add_anyway_when_duplicate_found(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {}})
        draft = {
            "id": "entry-1",
            "chat_id": 123,
            "preview_msg_id": 20,
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
            "metadata": {"source": "voice"},
            "message_key": "123:10",
            "saving": False,
        }

        async def duplicate_save_entry(
            title,
            text,
            tags,
            metadata=None,
            entry_date=None,
            allow_duplicate=False,
            original_text=None,
        ):
            return SimpleNamespace(created=False)

        with (
            patch.object(bot, "save_entry", new=duplicate_save_entry),
            patch.object(bot, "state_store", fake_state_store),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertFalse(draft["saving"])
        self.assertEqual(fake_state_store.saved_drafts[-1]["id"], "entry-1")
        self.assertIn("voice message has already been added", fake_context.bot.edits[1]["text"])
        keyboard = fake_context.bot.edits[1]["reply_markup"]
        self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "save_anyway:entry-1")

    async def test_save_draft_passes_allow_duplicate_when_confirmed(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {"entry-1": {}}})
        draft = {
            "id": "entry-1",
            "chat_id": 123,
            "preview_msg_id": 20,
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
            "message_key": "123:10",
            "saving": False,
            "allow_duplicate": True,
        }
        calls = []

        async def successful_save_entry(
            title,
            text,
            tags,
            metadata=None,
            entry_date=None,
            allow_duplicate=False,
            original_text=None,
        ):
            calls.append((title, text, tags, metadata, entry_date, allow_duplicate, original_text))
            return SimpleNamespace(created=True, page_id="page-1")

        with (
            patch.object(bot, "save_entry", new=successful_save_entry),
            patch.object(bot, "state_store", fake_state_store),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertTrue(calls[0][5])
        self.assertEqual(fake_state_store.marked_saved, ["123:10"])

    async def test_save_draft_enriches_old_draft_metadata_with_clickable_source_url(self):
        fake_state_store = FakeStateStore()
        fake_state_store.messages["123:10"] = {
            "key": "123:10",
            "kind": "text",
            "chat_id": 123,
            "message_id": 10,
        }
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {"entry-1": {}}})
        draft = {
            "id": "entry-1",
            "chat_id": 123,
            "preview_msg_id": 20,
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
            "message_key": "123:10",
            "saving": False,
        }
        calls = []

        async def successful_save_entry(
            title,
            text,
            tags,
            metadata=None,
            entry_date=None,
            allow_duplicate=False,
            original_text=None,
        ):
            calls.append((title, text, tags, metadata, entry_date, allow_duplicate, original_text))
            return SimpleNamespace(created=True, page_id="page-1")

        with (
            patch.object(bot, "save_entry", new=successful_save_entry),
            patch.object(bot, "state_store", fake_state_store),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertEqual(calls[0][3]["source_message_url"], "https://t.me/diary_bot?start=src_123_10")
        self.assertEqual(calls[0][3]["source_text_hash"], bot._source_text_hash("Text"))
        self.assertEqual(calls[0][6], "Text")

    async def test_save_draft_passes_raw_text_as_original_text(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {"entry-1": {}}})
        draft = {
            "id": "entry-1",
            "chat_id": 123,
            "preview_msg_id": 20,
            "title": "Title",
            "text": "Formatted text",
            "raw_text": "Raw model text",
            "tags": ["work"],
            "entry_date": bot._default_entry_date(),
            "message_key": "123:10",
            "saving": False,
        }
        calls = []

        async def successful_save_entry(
            title,
            text,
            tags,
            metadata=None,
            entry_date=None,
            allow_duplicate=False,
            original_text=None,
        ):
            calls.append((title, text, tags, metadata, entry_date, allow_duplicate, original_text))
            return SimpleNamespace(created=True, page_id="page-1")

        with (
            patch.object(bot, "save_entry", new=successful_save_entry),
            patch.object(bot, "state_store", fake_state_store),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertEqual(calls[0][1], "Formatted text")
        self.assertEqual(calls[0][6], "Raw model text")


class SavedEntryTests(unittest.IsolatedAsyncioTestCase):
    def _draft(self, **extra):
        return {
            "id": "entry-1",
            "title": "Title",
            "text": "Text",
            "tags": ["work"],
            "chat_id": 123,
            "preview_msg_id": 20,
            "entry_date": bot._default_entry_date(),
            "message_key": "123:10",
            "saving": False,
            **extra,
        }

    def _callback_update(self, data):
        return SimpleNamespace(callback_query=FakeQuery(data), effective_message=None, effective_user=None)

    async def test_save_keeps_note_with_post_save_buttons(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {}})
        draft = self._draft()

        with (
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SimpleNamespace(created=True, page_id="ab-cd"))),
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot.roast, "is_configured", return_value=True),
        ):
            await bot._save_draft(fake_context, draft)

        self.assertEqual(draft["page_id"], "ab-cd")
        self.assertEqual(fake_state_store.saved_drafts[-1]["page_id"], "ab-cd")
        self.assertEqual(fake_state_store.marked_saved, ["123:10"])
        self.assertEqual(fake_state_store.removed_drafts, [])
        final = fake_context.bot.edits[-1]
        self.assertEqual(final["text"], bot._preview_text("Title", "Text", ["work"], draft["entry_date"]))
        buttons = [button for row in final["reply_markup"].inline_keyboard for button in row]
        callbacks = [button.callback_data for button in buttons if button.callback_data]
        self.assertIn("roast:entry-1", callbacks)
        self.assertIn("pick_date:entry-1", callbacks)
        self.assertIn("delete:entry-1", callbacks)
        self.assertNotIn("save:entry-1", callbacks)
        self.assertNotIn("cancel:entry-1", callbacks)
        self.assertIn("https://www.notion.so/abcd", [button.url for button in buttons])

    async def test_saved_note_rejects_save_and_cancel(self):
        fake_state_store = FakeStateStore()
        update = self._callback_update("cancel:entry-1")
        fake_context = SimpleNamespace(user_data={bot.DRAFTS_KEY: {"entry-1": self._draft(page_id="page-1")}})

        with patch.object(bot, "state_store", fake_state_store):
            await bot.entry_callback(update, fake_context)

        update.callback_query.message.reply_text.assert_awaited_once_with("This note is already saved to Notion.")
        self.assertEqual(fake_state_store.removed_drafts, [])

    async def test_delete_asks_confirmation_then_archives_page(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(user_data={bot.DRAFTS_KEY: {"entry-1": self._draft(page_id="page-1")}})
        archive = AsyncMock()

        with patch.object(bot, "state_store", fake_state_store), patch.object(bot, "archive_page", archive):
            ask = self._callback_update("delete:entry-1")
            await bot.entry_callback(ask, fake_context)
            archive.assert_not_awaited()
            keyboard = ask.callback_query.edits[-1]["reply_markup"]
            self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "delete_confirm:entry-1")

            confirm = self._callback_update("delete_confirm:entry-1")
            await bot.entry_callback(confirm, fake_context)

        archive.assert_awaited_once_with("page-1")
        self.assertEqual(fake_state_store.removed_drafts, ["entry-1"])
        self.assertEqual(fake_state_store.marked_cancelled, ["123:10"])
        self.assertNotIn("entry-1", fake_context.user_data[bot.DRAFTS_KEY])
        self.assertEqual(confirm.callback_query.edits[-1]["text"], "🗑 Deleted from Notion.")

    async def test_unsaved_draft_ignores_delete(self):
        archive = AsyncMock()
        update = self._callback_update("delete_confirm:entry-1")
        fake_context = SimpleNamespace(user_data={bot.DRAFTS_KEY: {"entry-1": self._draft()}})

        with patch.object(bot, "state_store", FakeStateStore()), patch.object(bot, "archive_page", archive):
            await bot.entry_callback(update, fake_context)

        archive.assert_not_awaited()

    async def test_saved_note_date_change_updates_notion(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        selected_date = bot._entry_date_options()[1]
        draft = self._draft(page_id="page-1")
        update = SimpleNamespace(callback_query=FakeQuery(f"set_date:entry-1:{selected_date}"))
        update_date = AsyncMock()

        with patch.object(bot, "state_store", fake_state_store), patch.object(bot, "update_entry_date", update_date):
            await bot._set_entry_date(update, fake_context, draft)

        update_date.assert_awaited_once_with("page-1", selected_date)
        self.assertEqual(draft["entry_date"], selected_date)
        self.assertEqual(fake_state_store.saved_drafts[-1]["entry_date"], selected_date)

    async def test_saved_note_date_change_failure_keeps_old_date(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        old_date = bot._default_entry_date()
        draft = self._draft(page_id="page-1")
        update = SimpleNamespace(callback_query=FakeQuery(f"set_date:entry-1:{bot._entry_date_options()[1]}"))

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "update_entry_date", AsyncMock(side_effect=RuntimeError("boom"))),
            patch.object(bot.logger, "exception"),
        ):
            await bot._set_entry_date(update, fake_context, draft)

        self.assertEqual(draft["entry_date"], old_date)
        self.assertTrue(all(saved["entry_date"] == old_date for saved in fake_state_store.saved_drafts))
        update.callback_query.message.reply_text.assert_awaited_once_with("Notion not updated: boom")
        self.assertIn(bot._entry_date_label(old_date), fake_context.bot.edits[-1]["text"])

    async def test_delete_failure_restores_saved_preview(self):
        fake_state_store = FakeStateStore()
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {"entry-1": self._draft(page_id="page-1")}})
        update = self._callback_update("delete_confirm:entry-1")

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "archive_page", AsyncMock(side_effect=RuntimeError("boom"))),
            patch.object(bot.logger, "exception"),
        ):
            await bot.entry_callback(update, fake_context)

        draft = fake_context.user_data[bot.DRAFTS_KEY]["entry-1"]
        self.assertFalse(draft["saving"])
        self.assertEqual(fake_state_store.removed_drafts, [])
        update.callback_query.message.reply_text.assert_awaited_once_with("Notion not updated: boom")
        callbacks = [b.callback_data for row in fake_context.bot.edits[-1]["reply_markup"].inline_keyboard for b in row]
        self.assertIn("delete:entry-1", callbacks)

    async def test_saved_note_busy_rejects_second_click(self):
        update = self._callback_update("delete_confirm:entry-1")
        fake_context = SimpleNamespace(user_data={bot.DRAFTS_KEY: {"entry-1": self._draft(page_id="page-1", saving=True)}})
        archive = AsyncMock()

        with patch.object(bot, "state_store", FakeStateStore()), patch.object(bot, "archive_page", archive):
            await bot.entry_callback(update, fake_context)

        archive.assert_not_awaited()

    def _reply_update(self):
        user_msg = SimpleNamespace(reply_text=AsyncMock(), message_id=60)
        return SimpleNamespace(effective_message=user_msg, effective_chat=SimpleNamespace(id=123)), user_msg

    def _reply_context(self, draft):
        return SimpleNamespace(
            bot=FakeEditBot(),
            user_data={bot.DRAFTS_KEY: {draft["id"]: draft}},
        )

    async def test_retry_save_callback_edits_preview_via_bot(self):
        fake_state_store = FakeStateStore()
        update = self._callback_update("save:entry-1")
        fake_context = SimpleNamespace(bot=FakeEditBot(), user_data={bot.DRAFTS_KEY: {"entry-1": self._draft()}})

        with (
            patch.object(bot, "save_entry", new=AsyncMock(return_value=SAVED)),
            patch.object(bot, "state_store", fake_state_store),
        ):
            await bot.entry_callback(update, fake_context)

        self.assertEqual(update.callback_query.edits, [])
        self.assertEqual(fake_context.bot.edits[0]["text"], "Saving to Notion...")
        self.assertEqual(fake_context.bot.edits[-1]["message_id"], 20)
        self.assertEqual(fake_context.user_data[bot.DRAFTS_KEY]["entry-1"]["page_id"], "page-1")

    async def test_reply_edit_on_saved_note_patches_notion(self):
        update, user_msg = self._reply_update()
        draft = self._draft(page_id="page-1", raw_text="Raw")
        fake_context = self._reply_context(draft)
        fake_state_store = FakeStateStore()
        update_content = AsyncMock()

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "edit_entry_draft", AsyncMock(return_value=("New", "New text", ["new"]))),
            patch.object(bot, "update_entry_content", update_content),
        ):
            applied = await bot._apply_draft_reply_edit(update, fake_context, draft, "shorter")

        self.assertTrue(applied)
        update_content.assert_awaited_once_with("page-1", "New", "New text", ["new"])
        self.assertEqual((draft["title"], draft["text"], draft["tags"]), ("New", "New text", ["new"]))
        self.assertEqual(draft["raw_text"], "Raw")
        self.assertFalse(draft["saving"])
        self.assertEqual(fake_state_store.saved_drafts[-1]["title"], "New")
        callbacks = [b.callback_data for row in fake_context.bot.edits[-1]["reply_markup"].inline_keyboard for b in row]
        self.assertIn("delete:entry-1", callbacks)

    async def test_reply_edit_notion_failure_keeps_old_fields(self):
        update, user_msg = self._reply_update()
        draft = self._draft(page_id="page-1")
        fake_context = self._reply_context(draft)
        fake_state_store = FakeStateStore()

        with (
            patch.object(bot, "state_store", fake_state_store),
            patch.object(bot, "edit_entry_draft", AsyncMock(return_value=("New", "New text", ["new"]))),
            patch.object(bot, "update_entry_content", AsyncMock(side_effect=RuntimeError("boom"))),
            patch.object(bot.logger, "exception"),
        ):
            applied = await bot._apply_draft_reply_edit(update, fake_context, draft, "shorter")

        self.assertFalse(applied)
        self.assertEqual((draft["title"], draft["text"], draft["tags"]), ("Title", "Text", ["work"]))
        self.assertFalse(draft["saving"])
        self.assertEqual(fake_state_store.saved_drafts, [])
        user_msg.reply_text.assert_awaited_once_with("Notion not updated: boom")

    async def test_reply_edit_without_changes_skips_notion_and_preview(self):
        update, user_msg = self._reply_update()
        draft = self._draft(page_id="page-1")
        fake_context = self._reply_context(draft)
        update_content = AsyncMock()

        with (
            patch.object(bot, "state_store", FakeStateStore()),
            patch.object(bot, "edit_entry_draft", AsyncMock(return_value=("Title", "Text", ["work"]))),
            patch.object(bot, "update_entry_content", update_content),
        ):
            applied = await bot._apply_draft_reply_edit(update, fake_context, draft, "same")

        self.assertTrue(applied)
        update_content.assert_not_awaited()
        self.assertEqual(fake_context.bot.edits, [])
        self.assertIn(60, draft["thread_msg_ids"])

    def test_reply_to_stored_draft_caches_a_copy(self):
        stored = self._draft(page_id="page-1")
        fake_store = SimpleNamespace(
            data={"drafts": {"entry-1": stored}},
            get_draft=lambda entry_id: dict(stored),
        )
        fake_context = SimpleNamespace(user_data={})
        with patch.object(bot, "state_store", fake_store):
            found = bot._find_draft_by_reply(fake_context, 123, 20)

        self.assertEqual(found, stored)
        self.assertIsNot(found, stored)
        self.assertIs(fake_context.user_data[bot.DRAFTS_KEY]["entry-1"], found)

    async def test_reply_edit_rejected_while_saving(self):
        update, user_msg = self._reply_update()
        draft = self._draft(saving=True)
        edit = AsyncMock()

        with patch.object(bot, "state_store", FakeStateStore()), patch.object(bot, "edit_entry_draft", edit):
            applied = await bot._apply_draft_reply_edit(update, self._reply_context(draft), draft, "shorter")

        self.assertFalse(applied)
        edit.assert_not_awaited()
        user_msg.reply_text.assert_awaited_once_with("This draft is already saving.")

    async def test_reply_edit_dropped_when_save_starts_during_model_call(self):
        update, user_msg = self._reply_update()
        draft = self._draft()

        async def edit_and_save(**kwargs):
            draft["saving"] = True
            return "New", "New text", ["new"]

        with patch.object(bot, "state_store", FakeStateStore()), patch.object(bot, "edit_entry_draft", side_effect=edit_and_save):
            applied = await bot._apply_draft_reply_edit(update, self._reply_context(draft), draft, "shorter")

        self.assertFalse(applied)
        self.assertEqual(draft["text"], "Text")

    async def test_reply_edit_dropped_when_note_deleted_during_model_call(self):
        update, user_msg = self._reply_update()
        draft = self._draft(page_id="page-1")
        fake_context = self._reply_context(draft)
        update_content = AsyncMock()

        async def edit_and_delete(**kwargs):
            fake_context.user_data[bot.DRAFTS_KEY].pop("entry-1")
            return "New", "New text", ["new"]

        with (
            patch.object(bot, "state_store", FakeStateStore()),
            patch.object(bot, "edit_entry_draft", side_effect=edit_and_delete),
            patch.object(bot, "update_entry_content", update_content),
        ):
            applied = await bot._apply_draft_reply_edit(update, fake_context, draft, "shorter")

        self.assertFalse(applied)
        update_content.assert_not_awaited()
        user_msg.reply_text.assert_awaited_once_with("This draft is no longer available.")

    async def test_voice_reply_on_saved_note_patches_notion(self):
        draft = self._draft(page_id="page-1")
        fake_bot = FakeRoastBot()
        user_msg = SimpleNamespace(
            voice=SimpleNamespace(file_id="voice-file-id"),
            reply_to_message=SimpleNamespace(message_id=20),
            message_id=61,
            chat_id=123,
            get_bot=lambda: fake_bot,
            reply_text=AsyncMock(return_value=SimpleNamespace(message_id=99)),
        )
        update = SimpleNamespace(effective_message=user_msg, effective_chat=SimpleNamespace(id=123))
        fake_context = SimpleNamespace(bot=fake_bot, user_data={bot.DRAFTS_KEY: {"entry-1": draft}})
        update_content = AsyncMock()

        with (
            patch.object(bot, "state_store", FakeStateStore()),
            patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="add tag sport")),
            patch.object(bot, "edit_entry_draft", AsyncMock(return_value=("Title", "Text", ["work", "sport"]))),
            patch.object(bot, "update_entry_content", update_content),
        ):
            await bot.handle_voice(update, fake_context)

        update_content.assert_awaited_once_with("page-1", "Title", "Text", ["work", "sport"])
        self.assertEqual(draft["tags"], ["work", "sport"])

    def test_saved_date_picker_hides_cancel_draft(self):
        keyboard = bot._date_picker_keyboard("entry-1", saved=True)
        callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
        self.assertNotIn("cancel:entry-1", callbacks)

    def test_reply_to_saved_note_finds_its_draft(self):
        draft = self._draft(page_id="page-1")
        fake_context = SimpleNamespace(user_data={bot.DRAFTS_KEY: {"entry-1": draft}})
        with patch.object(bot, "state_store", SimpleNamespace(data={"drafts": {}})):
            self.assertIs(bot._find_draft_by_reply(fake_context, 123, 20), draft)


class StatCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_stat_sends_formatted_audio_stats(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message)

        async def fake_build_audio_stats():
            return "stats"

        with (
            patch.object(bot, "build_audio_stats", fake_build_audio_stats),
            patch.object(bot, "format_audio_stats", return_value="*Аудио статистика*"),
        ):
            await bot.handle_stat(update, SimpleNamespace())

        self.assertEqual(message.reply_text.await_args_list[0].args, ("Counting saved audio stats...",))
        self.assertEqual(message.reply_text.await_args_list[1].args, ("*Аудио статистика*",))
        self.assertEqual(message.reply_text.await_args_list[1].kwargs, {"parse_mode": "Markdown"})


class MainRegistrationTests(unittest.TestCase):
    def test_main_restricts_all_commands_to_allowed_user(self):
        fake_app = FakePollingApplication()

        with patch.object(bot, "ApplicationBuilder", return_value=FakeApplicationBuilder(fake_app)):
            bot.main()

        command_handlers = [
            handler for handler in fake_app.handlers
            if isinstance(handler, CommandHandler)
        ]
        command_filters = {
            next(iter(handler.commands)): handler.filters
            for handler in command_handlers
        }

        self.assertEqual(
            set(command_filters),
            {"start", "help", "diary", "chat", "voice", "weekly", "stat", "memory", "rules", "lang"},
        )
        self.assertEqual(set(command_filters), {name for name, _ in bot.COMMANDS})
        for command, command_filter in command_filters.items():
            with self.subTest(command=command):
                self.assertEqual(command_filter.user_ids, frozenset({bot.settings.allowed_user_id}))

    def test_help_text_lists_every_command(self):
        for name, description in bot.COMMANDS:
            with self.subTest(command=name):
                self.assertIn(f"/{name} — {description}", bot.HELP_TEXT)


class LanguageCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_lang_command_without_args_shows_picker(self):
        message = SimpleNamespace(chat_id=123, reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message)
        context = SimpleNamespace(args=[])

        await bot.handle_lang(update, context)

        message.reply_text.assert_awaited_once()
        text, kwargs = message.reply_text.await_args.args[0], message.reply_text.await_args.kwargs
        self.assertIn("Current language", text)
        markup = kwargs["reply_markup"]
        self.assertIsInstance(markup, bot.InlineKeyboardMarkup)
        buttons = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        self.assertEqual(buttons, ["lang:en", "lang:ru"])

    async def test_lang_command_with_arg_switches_language(self):
        message = SimpleNamespace(chat_id=123, reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message)
        context = SimpleNamespace(args=["ru"], bot=SimpleNamespace(set_my_commands=AsyncMock()))

        with patch.object(bot.state_store, "set_language") as mock_set:
            await bot.handle_lang(update, context)

        mock_set.assert_called_once_with("ru")
        message.reply_text.assert_awaited_once()
        self.assertIn("Русский", message.reply_text.await_args.args[0])

    async def test_language_callback_saves_language_and_updates_chat_commands(self):
        query = FakeQuery(data="lang:ru")
        context = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))
        update = SimpleNamespace(callback_query=query)

        with patch.object(bot.state_store, "set_language") as set_language:
            await bot.language_callback(update, context)

        set_language.assert_called_once_with("ru")
        kwargs = context.bot.set_my_commands.await_args.kwargs
        self.assertEqual(kwargs["scope"].chat_id, 123)
        self.assertIn("Русский", query.edits[0]["text"])

    async def test_start_offers_language_picker_and_welcome(self):
        replies = []

        class Message:
            chat_id = 42
            message_id = 1

            async def reply_text(self, text, **kwargs):
                replies.append((text, kwargs))

        update = SimpleNamespace(effective_message=Message(), args=[])
        context = SimpleNamespace(bot=SimpleNamespace())

        await bot.handle_start(update, context)

        self.assertEqual(len(replies), 2)
        # First message offers language selection with inline buttons
        self.assertIsInstance(replies[0][1]["reply_markup"], bot.InlineKeyboardMarkup)
        # Second message is the welcome message with reply keyboard
        self.assertIn("Diary bot is online", replies[1][0])
        self.assertIsInstance(replies[1][1]["reply_markup"], bot.ReplyKeyboardMarkup)


class PostInitTests(unittest.IsolatedAsyncioTestCase):
    def _application(self):
        bot_api = SimpleNamespace(published=None)

        async def set_my_commands(commands, **kwargs):
            bot_api.published = commands

        bot_api.set_my_commands = set_my_commands
        return SimpleNamespace(bot=bot_api)

    async def test_post_init_publishes_menu_ensures_memory_pages_then_replays(self):
        application = self._application()
        replayed = []

        with patch.object(bot.state_store, "get_saved_language", return_value="en"), \
                patch.object(bot.notion_memory, "ensure_memory_pages", new=AsyncMock()) as ensure, \
                patch.object(bot, "_sync_memory", AsyncMock()), \
                patch.object(bot, "replay_unprocessed_messages", new=AsyncMock(side_effect=replayed.append)):
            await bot.post_init(application)

        self.assertEqual(
            [(command.command, command.description) for command in application.bot.published],
            [(name, description) for name, description in bot.COMMANDS],
        )
        ensure.assert_awaited_once_with()
        self.assertEqual(replayed, [application])

    async def test_startup_refreshes_chat_scope_in_saved_language(self):
        application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))
        with patch.object(bot.state_store, "get_saved_language", return_value="ru"), \
                patch.object(bot.notion_memory, "ensure_memory_pages", AsyncMock()), \
                patch.object(bot, "_sync_memory", AsyncMock()), \
                patch.object(bot, "replay_unprocessed_messages", AsyncMock()) as replay:
            await bot.post_init(application)
        calls = application.bot.set_my_commands.await_args_list
        scoped = calls[-1]
        self.assertEqual(scoped.kwargs["scope"].chat_id, bot.settings.allowed_user_id)
        self.assertEqual([(c.command, c.description) for c in scoped.args[0]],
            [(name, bot.t(description, "ru")) for name, description in bot.COMMANDS])
        self.assertIn("voice", [c.command for c in scoped.args[0]])
        self.assertEqual(len(calls), len(bot.SUPPORTED_LANGUAGES) + 2)
        replay.assert_awaited_once_with(application)

    async def test_chat_menu_failure_never_blocks_startup_replay(self):
        application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))
        with patch.object(bot, "_set_chat_commands", AsyncMock(side_effect=RuntimeError("menu failed"))), \
                patch.object(bot.notion_memory, "ensure_memory_pages", AsyncMock()), \
                patch.object(bot, "_sync_memory", AsyncMock()) as sync, \
                patch.object(bot, "replay_unprocessed_messages", AsyncMock()) as replay, \
                patch.object(bot.logger, "exception") as log:
            await bot.post_init(application)
        sync.assert_awaited_once()
        replay.assert_awaited_once_with(application)
        log.assert_called_once()

    async def test_post_init_still_replays_when_notion_is_unreachable(self):
        application = self._application()
        replayed = []

        with patch.object(
                    bot.notion_memory,
                    "ensure_memory_pages",
                    new=AsyncMock(side_effect=RuntimeError("notion down")),
                ), \
                patch.object(bot.logger, "exception"), \
                patch.object(bot, "_sync_memory", AsyncMock()), \
                patch.object(bot, "replay_unprocessed_messages", new=AsyncMock(side_effect=replayed.append)):
            await bot.post_init(application)

        self.assertEqual(replayed, [application])


class MultimodelRoastTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivered_roast_does_not_register_vote_state_when_multimodel_is_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = StateStore(Path(tmpdir) / "state.json")
            fake_bot = FakeRoastBot()
            target = SimpleNamespace(chat_id=123, message_id=10, get_bot=lambda: fake_bot)
            chain = [
                {"role": "user", "content": "entry"},
                {"role": "assistant", "content": "main roast"},
            ]

            with patch.object(bot, "state_store", store), \
                    patch.object(roast, "is_multimodel_configured", return_value=False):
                await bot._deliver_roast(
                    target,
                    chain,
                    SimpleNamespace(bot=fake_bot),
                    model="anthropic/claude-opus-5",
                    prompt_chain=chain[:-1],
                    memory_context={"system_prompt": "snapshot"},
                    language="en",
                )

            self.assertNotIn("reply_markup", fake_bot.sent[0])
            self.assertIsNone(store.get_multimodel_message(123, 1001))

    async def test_delivered_roast_gets_multimodel_keyboard_and_vote_mapping(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = StateStore(Path(tmpdir) / "state.json")
            fake_bot = FakeRoastBot()
            target = SimpleNamespace(chat_id=123, message_id=10, get_bot=lambda: fake_bot)
            context = SimpleNamespace(bot=fake_bot)
            chain = [
                {"role": "user", "content": "entry"},
                {"role": "assistant", "content": "main roast"},
            ]

            with patch.object(bot, "state_store", store), \
                    patch.object(roast, "is_multimodel_configured", return_value=True):
                await bot._deliver_roast(
                    target,
                    chain,
                    context,
                    model="anthropic/claude-opus-5",
                    prompt_chain=chain[:-1],
                    memory_context={"points": []},
                    language="en",
                )

            markup = fake_bot.sent[0]["reply_markup"]
            self.assertEqual(markup.inline_keyboard[0][0].callback_data, "multimodel")
            self.assertEqual(len(markup.inline_keyboard[0]), 1)
            with patch.object(roast, "is_multimodel_configured", return_value=True):
                self.assertEqual(bot._roast_action_keyboard("ru").inline_keyboard[0][0].text, "Мульти")
                self.assertEqual(bot._roast_action_keyboard("ru", voting=True).inline_keyboard[0][0].text, "Голосовать")
            self.assertEqual(
                store.get_multimodel_message(123, 1001)["model"],
                "anthropic/claude-opus-5",
            )

    async def test_multimodel_callback_uses_stored_system_prompt_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = StateStore(Path(tmpdir) / "state.json")
            session_id = store.register_multimodel_option(
                123,
                20,
                "anthropic/claude-opus-5",
                "main",
                [{"role": "user", "content": "entry"}],
                memory_context={"system_prompt": "original prompt", "points": []},
            )
            fake_bot = FakeRoastBot()
            fake_message = SimpleNamespace(
                chat_id=123,
                message_id=20,
                reply_text=AsyncMock(),
                get_bot=lambda: fake_bot,
            )
            query = SimpleNamespace(
                message=fake_message,
                answer=AsyncMock(),
            )
            update = SimpleNamespace(callback_query=query)

            async def fake_roast(*args, **kwargs):
                return roast.RoastReply(f"{kwargs['system_prompt_text']} answer", None)

            with patch.object(bot, "state_store", store), \
                    patch.object(bot.settings, "openrouter_roast_models", ["x-ai/grok-4.7"]), \
                    patch.object(roast, "is_multimodel_configured", return_value=True), \
                    patch.object(roast, "roast_with_openrouter_model", new=fake_roast):
                await bot.multimodel_callback(update, SimpleNamespace(bot=fake_bot))

            session = store.get_multimodel_session(session_id)
            self.assertEqual(session["options"]["x-ai/grok-4.7"]["text"], "grok-4.7\n\noriginal prompt answer")
            self.assertEqual({edit["message_id"] for edit in fake_bot.markup_edits}, {20, 1002})
            self.assertTrue(all(edit["reply_markup"].inline_keyboard[0][0].callback_data == "vote"
                                for edit in fake_bot.markup_edits))

    async def test_vote_callback_records_vote_and_prints_stats(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = StateStore(Path(tmpdir) / "state.json")
            session_id = store.register_multimodel_option(
                123,
                20,
                "x-ai/grok-4.7",
                "answer",
                [{"role": "user", "content": "entry"}],
            )
            store.register_multimodel_option(
                123, 21, "anthropic/claude-opus-5", "other answer",
                [{"role": "user", "content": "entry"}], session_id=session_id,
            )
            fake_message = SimpleNamespace(chat_id=123, message_id=20, reply_text=AsyncMock())
            query = SimpleNamespace(
                message=fake_message,
                from_user=SimpleNamespace(id=7),
                answer=AsyncMock(),
            )
            update = SimpleNamespace(callback_query=query, effective_user=query.from_user)

            fake_bot = FakeRoastBot()
            with patch.object(bot, "state_store", store):
                await bot.vote_callback(update, SimpleNamespace(bot=fake_bot))
                text = fake_message.reply_text.await_args.args[0]
                await bot.vote_callback(update, SimpleNamespace(bot=fake_bot))

            session = store.get_multimodel_session(session_id)
            self.assertEqual(session["votes"], {"7": "x-ai/grok-4.7"})
            self.assertIn("Vote saved.", text)
            self.assertIn("grok-4.7: 1", text)
            self.assertEqual(len(fake_bot.markup_edits), 2)
            self.assertTrue(all(edit["reply_markup"] is None for edit in fake_bot.markup_edits))
            self.assertIn("already voted", fake_message.reply_text.await_args.args[0])

    async def test_multimodel_failure_keeps_multi_action(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = StateStore(Path(tmpdir) / "state.json")
            store.register_multimodel_option(
                123, 20, "anthropic/claude-opus-5", "main",
                [{"role": "user", "content": "entry"}],
            )
            fake_bot = FakeRoastBot()
            message = SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot)
            update = SimpleNamespace(callback_query=SimpleNamespace(message=message, answer=AsyncMock()))
            with patch.object(bot, "state_store", store), \
                    patch.object(bot.settings, "openrouter_roast_models", ["x-ai/grok-4.7"]), \
                    patch.object(roast, "is_multimodel_configured", return_value=True), \
                    patch.object(roast, "roast_with_openrouter_model", new=AsyncMock(side_effect=RuntimeError("failed"))), \
                    patch.object(bot.logger, "exception"):
                await bot.multimodel_callback(update, SimpleNamespace(bot=fake_bot))
            self.assertEqual(fake_bot.markup_edits, [])


class FakeSendBot:
    def __init__(self):
        self.sent_messages = []
        self.edits = []
        self.username = "diary_bot"

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)

    async def send_message(self, **kwargs):
        self.sent_messages.append(kwargs)
        return SimpleNamespace(
            chat_id=kwargs["chat_id"],
            message_id=999,
            get_bot=lambda: self,
        )


class FakeEditBot:
    def __init__(self):
        self.edits = []
        self.username = "diary_bot"

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return SimpleNamespace(
            chat_id=kwargs["chat_id"],
            message_id=kwargs["message_id"],
            get_bot=lambda: self,
        )


class FakeQuery:
    def __init__(self, data=None):
        self.edits = []
        self.data = data
        self.message = SimpleNamespace(chat_id=123, message_id=20, reply_text=AsyncMock())

    async def answer(self):
        pass

    async def edit_message_text(self, text, **kwargs):
        self.edits.append({"text": text, **kwargs})

    async def edit_message_reply_markup(self, reply_markup=None):
        self.edits.append({"reply_markup": reply_markup})


class FakeApplication:
    def __init__(self, close_coroutines=False):
        self.created_tasks = []
        self.close_coroutines = close_coroutines

    def create_task(self, coroutine, **kwargs):
        self.created_tasks.append((coroutine, kwargs))
        if self.close_coroutines:
            coroutine.close()


class FakePollingApplication:
    def __init__(self):
        self.handlers = []
        self.job_queue = FakeJobQueue()
        self.polling_started = False

    def add_handler(self, handler):
        self.handlers.append(handler)

    def run_polling(self):
        self.polling_started = True


class FakeJobQueue:
    def __init__(self):
        self.daily_jobs = []

    def run_daily(self, *args, **kwargs):
        self.daily_jobs.append((args, kwargs))


class FakeApplicationBuilder:
    def __init__(self, app):
        self.app = app
        self.token_value = None
        self.defaults_value = None
        self.concurrent_updates_value = None
        self.post_init_callback = None

    def token(self, value):
        self.token_value = value
        return self

    def defaults(self, value):
        self.defaults_value = value
        return self

    def concurrent_updates(self, value):
        self.concurrent_updates_value = value
        return self

    def post_init(self, callback):
        self.post_init_callback = callback
        return self

    def build(self):
        return self.app


class FakeStateStore:
    def __init__(self):
        self.messages = {}
        self.voice_retries = {}
        self.saved_drafts = []
        self.marked_processing = []
        self.marked_failed = []
        self.marked_drafted = []
        self.marked_cancelled = []
        self.marked_duplicate_pending = []
        self.marked_duplicate_confirmed = []
        self.marked_saved = []
        self.removed_drafts = []
        self.duplicate_voice = None

    def save_voice_retry(self, key, payload):
        self.voice_retries[key] = dict(payload)

    def get_voice_retry(self, key):
        return self.voice_retries.get(key)

    def clear_voice_retry(self, key):
        self.voice_retries.pop(key, None)

    def record_voice(
        self,
        chat_id,
        message_id,
        file_id,
        date,
        file_unique_id=None,
        duration=None,
        file_size=None,
        source_message_url=None,
        language=None,
    ):
        key = f"{chat_id}:{message_id}"
        self.messages[key] = {
            "key": key,
            "kind": "voice",
            "chat_id": chat_id,
            "message_id": message_id,
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "duration": duration,
            "file_size": file_size,
            "source_message_url": source_message_url,
            "date": date,
            "language": language,
        }
        return key

    def get_saved_language(self):
        return None

    def get_language(self):
        return "en"

    def set_language(self, language):
        pass

    def find_duplicate_voice(self, file_unique_id, duration=None, file_size=None, exclude_key=None):
        return self.duplicate_voice

    def get_message(self, key):
        return self.messages.get(key)

    def save_draft(self, draft):
        self.saved_drafts.append(dict(draft))

    def get_draft(self, entry_id):
        return None

    def mark_message_processing(self, key):
        self.marked_processing.append(key)
        self.messages[key]["status"] = "processing"

    def mark_message_failed(self, key, error):
        self.marked_failed.append((key, error))
        self.messages[key]["status"] = "failed"
        self.messages[key]["error"] = error

    def mark_message_drafted(self, key, entry_id):
        self.marked_drafted.append((key, entry_id))

    def mark_message_duplicate_pending(self, key, duplicate_key):
        self.marked_duplicate_pending.append((key, duplicate_key))

    def mark_message_duplicate_confirmed(self, key):
        self.marked_duplicate_confirmed.append(key)
        self.messages[key]["allow_duplicate"] = True

    def mark_message_saved(self, key):
        self.marked_saved.append(key)

    def mark_message_cancelled(self, key):
        self.marked_cancelled.append(key)

    def remove_draft(self, entry_id):
        self.removed_drafts.append(entry_id)

    def prune_saved_drafts(self, limit):
        return []

    def get_rules(self):
        return getattr(self, "rules", [])

    def set_rules(self, rules):
        self.rules = list(rules)

    def get_mode(self, chat_id):
        return bot.MODE_DIARY

    def set_mode(self, chat_id, mode):
        pass


class FakeRoastBot:
    def __init__(self):
        self.sent = []
        self.edits = []
        self.markup_edits = []
        self.username = "diary_bot"
        self._counter = 1000

    async def send_message(self, **kwargs):
        self._counter += 1
        self.sent.append(kwargs)
        return SimpleNamespace(
            chat_id=kwargs["chat_id"],
            message_id=self._counter,
            get_bot=lambda: self,
        )

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return SimpleNamespace(
            chat_id=kwargs["chat_id"],
            message_id=kwargs["message_id"],
            get_bot=lambda: self,
        )

    async def edit_message_reply_markup(self, **kwargs):
        self.markup_edits.append(kwargs)

    async def delete_message(self, chat_id, message_id):
        pass


class MemoryNoteTests(unittest.TestCase):
    def test_note_carries_every_block(self):
        note = bot._render_memory_note(
            (bot.PROFILE_BLOCK_LABEL, ["+ играет в пинг-понг"]),
            (bot.CHRONOLOGY_BLOCK_LABEL, ["+ 2026-09-15 — переехал в Лиссабон"]),
            (bot.RULES_BLOCK_LABEL, ["+ пиши коротко", "− будь мягче"]),
        )
        self.assertEqual(note, (
            "🧠 Memory updated\n"
            "About you:\n+ играет в пинг-понг\n"
            "Chronology:\n+ 2026-09-15 — переехал в Лиссабон\n"
            "Rules:\n+ пиши коротко\n− будь мягче"
        ))

    def test_empty_block_is_dropped(self):
        note = bot._render_memory_note(
            (bot.PROFILE_BLOCK_LABEL, []),
            (bot.CHRONOLOGY_BLOCK_LABEL, []),
            (bot.RULES_BLOCK_LABEL, ["+ пиши коротко"]),
        )
        self.assertEqual(note, "🧠 Memory updated\nRules:\n+ пиши коротко")

    def test_nothing_changed_means_no_note(self):
        self.assertIsNone(
            bot._render_memory_note(
                (bot.PROFILE_BLOCK_LABEL, []),
                (bot.CHRONOLOGY_BLOCK_LABEL, []),
                (bot.RULES_BLOCK_LABEL, []),
            )
        )

    def test_diff_lines_read_a_rewrite_as_gained_and_lost(self):
        lines = bot._memory_diff_lines(
            _items("любит кофе", "живёт в Лиссабоне"),
            _items("живёт в Паттайе", "любит кофе"),
        )
        self.assertEqual(lines, ["+ живёт в Паттайе", "− живёт в Лиссабоне"])


class SplitMessageTests(unittest.TestCase):
    def test_short_text_is_a_single_chunk(self):
        self.assertEqual(bot._split_message("short"), ["short"])

    def test_long_text_splits_into_chunks_within_limit(self):
        text = "x" * (bot.TELEGRAM_MESSAGE_LIMIT * 2 + 10)
        chunks = bot._split_message(text)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= bot.TELEGRAM_MESSAGE_LIMIT for chunk in chunks))
        self.assertEqual("".join(chunks), text)

    def test_prefers_newline_then_space_boundaries(self):
        first = "a" * (bot.TELEGRAM_MESSAGE_LIMIT - 5)
        text = f"{first}\nsecond part"
        chunks = bot._split_message(text)

        self.assertEqual(chunks[0], first)
        self.assertEqual(chunks[1], "second part")


class RoastKeyboardTests(unittest.TestCase):
    def test_roast_button_appears_just_before_save_when_configured(self):
        with patch.object(bot.roast, "is_configured", lambda: True):
            keyboard = bot._preview_keyboard("entry-1", entry_date=bot._default_entry_date())
        callback_data = [b.callback_data for row in keyboard.inline_keyboard for b in row]

        self.assertIn("roast:entry-1", callback_data)
        self.assertEqual(callback_data.index("roast:entry-1"), callback_data.index("save:entry-1") - 1)

    def test_roast_button_hidden_when_not_configured(self):
        with patch.object(bot.roast, "is_configured", lambda: False):
            keyboard = bot._preview_keyboard("entry-1", entry_date=bot._default_entry_date())
        callback_data = [b.callback_data for row in keyboard.inline_keyboard for b in row]

        self.assertNotIn("roast:entry-1", callback_data)


SAVED = SimpleNamespace(created=True, page_id="page-1")


def _items(*texts):
    """Stored memory as the bot holds it: text plus the id the model addresses."""
    return [bot.memory.MemoryItem(str(index), text) for index, text in enumerate(texts, 1)]


def _roast_reply(text, rules_ops=None):
    return bot.roast.RoastReply(text, rules_ops)


class RulesCommandTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, rules):
        reply_text = AsyncMock()
        update = SimpleNamespace(effective_message=SimpleNamespace(reply_text=reply_text))
        with (
            patch.object(bot.state_store, "get_rules", return_value=rules),
            patch.object(bot, "_sync_bot_memory", new=AsyncMock()),
        ):
            await bot.handle_rules(update, SimpleNamespace())
        return reply_text.await_args.args[0]

    async def test_rules_command_numbers_the_stored_rules(self):
        text = await self._run(_items("не задавай вопросов", "пиши коротко"))
        self.assertEqual(text, "🧠 Rules\n1. не задавай вопросов\n2. пиши коротко")

    async def test_rules_command_explains_an_empty_list(self):
        self.assertIn("No rules yet", await self._run([]))


class RoastFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bot._roast_chains.clear()

    def tearDown(self):
        bot._roast_chains.clear()

    async def test_failed_roast_has_retry_button_and_callback_reuses_draft(self):
        fake_bot = FakeRoastBot()
        query = FakeQuery(data="retry_roast:entry-1")
        query.message.get_bot = lambda: fake_bot
        context = SimpleNamespace(bot=fake_bot, user_data={"drafts": {}})
        draft = {"id": "entry-1", "text": "original draft", "chat_id": 123}
        failure = RuntimeError("rate limited")
        with (
            patch.object(bot.roast, "is_configured", return_value=True),
            patch.object(bot.roast, "roast", new=AsyncMock(side_effect=failure)) as roast_call,
            patch.object(bot.state_store, "get_draft", return_value=draft),
            patch.object(bot.state_store, "get_profile_points", return_value=[]),
            patch.object(bot.state_store, "get_rules", return_value=[]),
            patch.object(bot.state_store, "get_chronology", return_value=[]),
            patch.object(bot, "_sync_memory", new=AsyncMock()),
            patch.object(bot.logger, "exception"),
        ):
            await bot._roast_draft(query.message, context, draft)
            keyboard = fake_bot.edits[-1]["reply_markup"]
            self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "retry_roast:entry-1")
            await bot.retry_roast_callback(SimpleNamespace(callback_query=query), context)

        self.assertEqual(query.edits[0]["text"], "Retrying...")
        self.assertEqual(roast_call.await_count, 2)
        self.assertEqual(fake_bot.edits[-1]["reply_markup"].inline_keyboard[0][0].callback_data,
                         "retry_roast:entry-1")

    async def test_roast_button_sends_reply_and_stores_chain(self):
        fake_bot = FakeRoastBot()
        query = SimpleNamespace(
            message=SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot, reply_text=AsyncMock()),
        )
        context = SimpleNamespace(bot=fake_bot, user_data={})
        draft = {"id": "entry-1", "text": "got nothing done today", "chat_id": 123}

        captured = []
        captured_points = []
        captured_rules = []

        async def fake_roast(messages, points=None, rules=None, chronology=None):
            captured.append([dict(m) for m in messages])
            captured_points.append(points)
            captured_rules.append(rules)
            return _roast_reply("Roast ready.")

        with patch.object(bot.roast, "is_configured", lambda: True), \
                patch.object(bot.roast, "roast", new=fake_roast), \
                patch.object(bot.state_store, "get_profile_points", return_value=_items("knows guitar")), \
                patch.object(bot.state_store, "get_rules", return_value=_items("будь короче")), \
                patch.object(bot.state_store, "set_rules") as save_rules, \
                patch.object(bot, "_sync_memory", new=AsyncMock()) as pulled, \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as fake_update:
            await bot._roast_draft(query.message, context, draft)

        # Memory is pulled from Notion before it is read, so a hand-edited page
        # steers the very next roast.
        pulled.assert_awaited_once()
        # Stored profile points ride along as context; roast no longer triggers a profile refresh
        # (extraction happens once at message ingestion).
        self.assertEqual(captured_points, [_items("knows guitar")])
        # Behavior rules ride along too, and an answer without ops saves nothing.
        self.assertEqual(captured_rules, [_items("будь короче")])
        save_rules.assert_not_called()
        fake_update.assert_not_awaited()
        self.assertEqual(captured, [[{"role": "user", "content": "got nothing done today"}]])
        # Status message (id 1001) was edited into the answer.
        self.assertEqual(fake_bot.edits[-1]["text"], "Roast ready.")
        stored = bot._roast_chains["123:1001"]
        self.assertEqual(stored, [
            {"role": "user", "content": "got nothing done today"},
            {"role": "assistant", "content": "Roast ready."},
        ])

    async def _roast_with_ops(self, ops, stored_rules, save_rules):
        fake_bot = FakeRoastBot()
        query = SimpleNamespace(
            message=SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot, reply_text=AsyncMock()),
        )
        context = SimpleNamespace(bot=fake_bot, user_data={})

        with patch.object(bot.roast, "is_configured", lambda: True), \
                patch.object(bot.roast, "roast", new=AsyncMock(return_value=_roast_reply("Roast ready.", ops))), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=stored_rules), \
                patch.object(bot.state_store, "set_rules", save_rules), \
                patch.object(bot, "_sync_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_bot_memory", new=AsyncMock()) as self.mirror, \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()):
            await bot._roast_draft(query.message, context, {"id": "e", "text": "entry", "chat_id": 123})
        return fake_bot

    async def test_rule_ops_in_a_reply_are_applied_saved_and_announced(self):
        save_rules = MagicMock()
        ops = [
            {"action": "delete", "id": "1"},
            {"action": "create", "text": "не задавай вопросов"},
        ]

        fake_bot = await self._roast_with_ops(ops, _items("будь мягче", "пиши коротко"), save_rules)

        # The surviving rule keeps its id; the new one gets a fresh one.
        save_rules.assert_called_once_with([
            bot.memory.MemoryItem("2", "пиши коротко"),
            bot.memory.MemoryItem("3", "не задавай вопросов"),
        ])
        # A saved change is mirrored to the Notion rules page.
        self.mirror.assert_awaited_once()
        note = fake_bot.sent[-1]["text"]
        self.assertEqual(
            note,
            "🧠 Memory updated\nRules:\n+ не задавай вопросов\n− будь мягче",
        )
        # The roast text itself stays clean of protocol chatter.
        self.assertEqual(fake_bot.edits[-1]["text"], "Roast ready.")

    async def test_reply_without_rule_ops_never_rewrites_the_list(self):
        save_rules = MagicMock()

        fake_bot = await self._roast_with_ops(None, _items("пиши коротко"), save_rules)

        save_rules.assert_not_called()
        self.mirror.assert_not_awaited()
        self.assertEqual(len(fake_bot.sent), 1)  # status message only, no note

    async def test_ops_that_change_nothing_never_rewrite_the_list(self):
        # A redundant create, or one aimed at an id that does not exist, must not
        # touch stored rules.
        for ops in ([{"action": "create", "text": "пиши коротко"}],
                    [{"action": "delete", "id": "99"}],
                    [{"action": "modify", "id": "99", "text": "orphan"}]):
            with self.subTest(ops=ops):
                save_rules = MagicMock()
                fake_bot = await self._roast_with_ops(ops, _items("пиши коротко"), save_rules)
                save_rules.assert_not_called()
                self.assertEqual(len(fake_bot.sent), 1)

    async def test_rules_note_keeps_the_conversation_replyable(self):
        save_rules = MagicMock()

        await self._roast_with_ops([{"action": "create", "text": "будь резче"}], [], save_rules)

        # Note is sent as message 1002 after the status edit (1001); replying to
        # either continues the same chain.
        self.assertEqual(bot._roast_chains["123:1002"], bot._roast_chains["123:1001"])

    async def test_failure_to_save_rules_never_breaks_the_roast(self):
        save_rules = MagicMock(side_effect=RuntimeError("disk on fire"))

        fake_bot = await self._roast_with_ops(
            [{"action": "create", "text": "будь резче"}], [], save_rules
        )

        self.assertEqual(fake_bot.edits[-1]["text"], "Roast ready.")

    async def test_roast_button_warns_when_not_configured(self):
        reply_text = AsyncMock()
        query = SimpleNamespace(message=SimpleNamespace(reply_text=reply_text))
        context = SimpleNamespace(bot=FakeRoastBot(), user_data={})

        with patch.object(bot.roast, "is_configured", lambda: False):
            await bot._roast_draft(query.message, context, {"id": "e", "text": "x", "chat_id": 1})

        reply_text.assert_awaited_once()
        self.assertIn("ANTHROPIC_API_KEY", reply_text.await_args.args[0])

    async def test_update_memory_and_chronology_extracts_persists_and_mirrors(self):
        with patch.object(bot.state_store, "get_profile_points", return_value=_items("old fact")), \
                patch.object(bot.state_store, "get_chronology", return_value=_items("2026-01-01 — начал проект")), \
                patch.object(bot.roast, "extract_memory", new=AsyncMock(return_value=roast.ExtractedMemory(
                    _items("fresh fact"), _items("2026-09-15 — переехал"),
                ))) as extract, \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()) as pull_author, \
                patch.object(bot, "_sync_chronology_memory", new=AsyncMock()) as pull_chrono, \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as push_author, \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()) as push_chrono, \
                patch.object(bot.state_store, "set_profile_points") as save_points, \
                patch.object(bot.state_store, "set_chronology") as save_events:
            await bot._update_memory_and_chronology("today's entry")

        extract.assert_awaited_once_with(
            "today's entry",
            existing_points=_items("old fact"),
            existing_events=_items("2026-01-01 — начал проект"),
        )
        save_points.assert_called_once_with(_items("fresh fact"))
        save_events.assert_called_once_with(_items("2026-09-15 — переехал"))
        pull_author.assert_awaited_once()
        pull_chrono.assert_awaited_once()
        push_author.assert_awaited_once()
        push_chrono.assert_awaited_once()

    async def test_a_profile_moved_while_extracting_drops_profile_update(self):
        moved = [_items("old fact"), _items("typed by hand")]

        with patch.object(bot.state_store, "get_profile_points", side_effect=moved), \
                patch.object(bot.state_store, "get_chronology", return_value=_items("2026-01-01 — начал проект")), \
                patch.object(bot.roast, "extract_memory", new=AsyncMock(return_value=roast.ExtractedMemory(
                    _items("fresh fact"), _items("2026-09-15 — переехал"),
                ))), \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as push_author, \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()) as push_chrono, \
                patch.object(bot.state_store, "set_profile_points") as save_points, \
                patch.object(bot.state_store, "set_chronology") as save_events:
            await bot._update_memory_and_chronology("today's entry")

        save_points.assert_not_called()
        push_author.assert_not_awaited()
        save_events.assert_called_once_with(_items("2026-09-15 — переехал"))
        push_chrono.assert_awaited_once()

    async def test_a_chronology_moved_while_extracting_drops_chronology_update(self):
        moved = [_items("2026-01-01 — начал проект"), _items("typed by hand")]

        with patch.object(bot.state_store, "get_profile_points", return_value=_items("old fact")), \
                patch.object(bot.state_store, "get_chronology", side_effect=moved), \
                patch.object(bot.roast, "extract_memory", new=AsyncMock(return_value=roast.ExtractedMemory(
                    _items("fresh fact"), _items("2026-09-15 — переехал"),
                ))), \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as push_author, \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()) as push_chrono, \
                patch.object(bot.state_store, "set_profile_points") as save_points, \
                patch.object(bot.state_store, "set_chronology") as save_events:
            await bot._update_memory_and_chronology("today's entry")

        save_events.assert_not_called()
        push_chrono.assert_not_awaited()
        save_points.assert_called_once_with(_items("fresh fact"))
        push_author.assert_awaited_once()

    async def _extract_with_note(self, before_points, after_points, before_events=None, after_events=None):
        fake_bot = FakeRoastBot()
        target = SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot)
        b_events = before_events or []
        a_events = after_events if after_events is not None else b_events

        with patch.object(bot.state_store, "get_profile_points", return_value=before_points), \
                patch.object(bot.state_store, "get_chronology", return_value=b_events), \
                patch.object(bot.roast, "extract_memory", new=AsyncMock(return_value=roast.ExtractedMemory(after_points, a_events))), \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()), \
                patch.object(bot.state_store, "set_profile_points"), \
                patch.object(bot.state_store, "set_chronology"):
            await bot._update_memory_and_chronology("today's entry", target)
        return fake_bot

    async def test_new_facts_are_announced(self):
        fake_bot = await self._extract_with_note(
            _items("любит кофе"), _items("любит кофе", "играет в пинг-понг")
        )

        self.assertEqual(
            fake_bot.sent[-1]["text"],
            "🧠 Memory updated\nAbout you:\n+ играет в пинг-понг",
        )

    async def test_new_facts_and_events_are_announced_together(self):
        fake_bot = await self._extract_with_note(
            _items("любит кофе"),
            _items("любит кофе", "играет в пинг-понг"),
            before_events=_items("2026-01-01 — старт"),
            after_events=_items("2026-01-01 — старт", "2026-09-15 — переехал в Лиссабон"),
        )

        expected = (
            "🧠 Memory updated\n"
            "About you:\n"
            "+ играет в пинг-понг\n"
            "Chronology:\n"
            "+ 2026-09-15 — переехал в Лиссабон"
        )
        self.assertEqual(fake_bot.sent[-1]["text"], expected)

    async def test_profile_note_starts_a_replyable_conversation(self):
        fake_bot = await self._extract_with_note(
            _items("любит кофе"), _items("любит кофе", "играет в пинг-понг")
        )

        self.assertEqual(bot._roast_chains["123:1001"], [
            {"role": "user", "content": "today's entry"},
            {"role": "assistant", "content": "🧠 Memory updated\nAbout you:\n+ играет в пинг-понг"},
        ])

    async def test_reply_to_profile_note_continues_its_conversation(self):
        fake_bot = await self._extract_with_note(
            _items("любит кофе"), _items("любит кофе", "играет в пинг-понг")
        )
        user_msg = SimpleNamespace(
            text="that needs an edit",
            reply_to_message=SimpleNamespace(message_id=1001),
            chat_id=123,
            message_id=30,
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(effective_message=user_msg, effective_chat=SimpleNamespace(id=123))
        context = SimpleNamespace(bot=fake_bot, user_data={})
        captured = []

        async def fake_roast(messages, points=None, rules=None, chronology=None):
            captured.append([dict(message) for message in messages])
            return _roast_reply("updated")

        with patch.object(bot.roast, "roast", new=fake_roast), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot, "_sync_memory", new=AsyncMock()) as sync_memory:
            await bot.receive_edit_reply(update, context)

        sync_memory.assert_awaited_once()
        self.assertEqual(captured, [[
            {"role": "user", "content": "today's entry"},
            {"role": "assistant", "content": "🧠 Memory updated\nAbout you:\n+ играет в пинг-понг"},
            {"role": "user", "content": "that needs an edit"},
        ]])

    async def test_reply_to_memory_note_schedules_memory_update_with_context(self):
        fake_bot = FakeRoastBot()
        note = "🧠 Memory updated\nAbout you:\n+ играет в пинг-понг"
        bot._roast_chains["123:1001"] = [
            {"role": "user", "content": "today's entry"},
            {"role": "assistant", "content": note},
        ]
        user_msg = SimpleNamespace(
            text="that needs an edit",
            reply_to_message=SimpleNamespace(message_id=1001),
            chat_id=123,
            message_id=30,
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(effective_message=user_msg, effective_chat=SimpleNamespace(id=123))
        created_tasks = []
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.roast, "roast", return_value=_roast_reply("updated")), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot, "_sync_memory", new=AsyncMock()), \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.receive_edit_reply(update, context)

        self.assertEqual(len(created_tasks), 1)
        await created_tasks[0]
        mock_memory.assert_awaited_once()
        called_args, called_kwargs = mock_memory.await_args
        self.assertIn("today's entry", called_args[0])
        self.assertIn(note, called_args[0])
        self.assertIn("that needs an edit", called_args[0])
        self.assertEqual(called_kwargs.get("reply_target"), user_msg)

    async def test_long_profile_note_maps_every_chunk_to_its_full_context(self):
        long_fact = "x" * (bot.TELEGRAM_MESSAGE_LIMIT + 100)
        fake_bot = await self._extract_with_note([], _items(long_fact))

        expected = [
            {"role": "user", "content": "today's entry"},
            {"role": "assistant", "content": f"🧠 Memory updated\nAbout you:\n+ {long_fact}"},
        ]
        self.assertEqual(bot._roast_chains["123:1001"], expected)
        self.assertEqual(bot._roast_chains["123:1002"], expected)

    async def test_an_entry_that_taught_nothing_sends_nothing(self):
        fake_bot = await self._extract_with_note(_items("любит кофе"), _items("любит кофе"))

        self.assertEqual(fake_bot.sent, [])
        self.assertEqual(bot._roast_chains, {})

    async def test_chronology_note_lists_gained_and_lost_events(self):
        before = _items("2026-01-01 — начал проект", "2026-02-01 — ошибочное событие")
        after = _items("2026-01-01 — начал проект", "2026-09-15 — переехал в Лиссабон")
        fake_bot = await self._extract_with_note([], [], before_events=before, after_events=after)

        note = (
            "🧠 Memory updated\nChronology:\n"
            "+ 2026-09-15 — переехал в Лиссабон\n− 2026-02-01 — ошибочное событие"
        )
        self.assertEqual(fake_bot.sent[-1]["text"], note)
        self.assertEqual(bot._roast_chains["123:1001"], [
            {"role": "user", "content": "today's entry"},
            {"role": "assistant", "content": note},
        ])

    async def test_roast_passes_stored_chronology_to_the_model(self):
        fake_bot = FakeRoastBot()
        query = SimpleNamespace(
            message=SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot, reply_text=AsyncMock()),
        )
        context = SimpleNamespace(bot=fake_bot, user_data={})
        captured = []

        async def fake_roast(messages, points=None, rules=None, chronology=None):
            captured.append(chronology)
            return _roast_reply("Roast ready.")

        with patch.object(bot.roast, "is_configured", lambda: True), \
                patch.object(bot.roast, "roast", new=fake_roast), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot.state_store, "get_chronology", return_value=_items("2026-09-15 — переехал")), \
                patch.object(bot, "_sync_memory", new=AsyncMock()), \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()):
            await bot._roast_draft(query.message, context, {"id": "e", "text": "entry", "chat_id": 123})

        self.assertEqual(captured, [_items("2026-09-15 — переехал")])

    async def test_update_memory_and_chronology_swallows_failures(self):
        with patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_chronology", return_value=[]), \
                patch.object(bot.roast, "extract_memory", new=AsyncMock(side_effect=RuntimeError("boom"))), \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory", new=AsyncMock()), \
                patch.object(bot.state_store, "set_profile_points") as save_points, \
                patch.object(bot.state_store, "set_chronology") as save_events:
            await bot._update_memory_and_chronology("entry")

        save_points.assert_not_called()
        save_events.assert_not_called()


    async def test_reply_to_roast_message_continues_conversation(self):
        fake_bot = FakeRoastBot()
        bot._roast_chains["123:50"] = [
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
        ]
        user_msg = SimpleNamespace(
            text="why is that?",
            reply_to_message=SimpleNamespace(message_id=50),
            chat_id=123,
            message_id=60,
            get_bot=lambda: fake_bot,
            reply_text=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )
        context = SimpleNamespace(bot=fake_bot, user_data={})

        captured = []

        async def fake_roast(messages, points=None, rules=None, chronology=None):
            captured.append([dict(m) for m in messages])
            return _roast_reply("answer to the question")

        with patch.object(bot.roast, "roast", new=fake_roast), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot, "_sync_memory", new=AsyncMock()) as sync_memory, \
                patch.object(bot, "handle_text", new=AsyncMock()) as fake_handle_text:
            await bot.receive_edit_reply(update, context)

        sync_memory.assert_awaited_once()
        fake_handle_text.assert_not_awaited()
        self.assertEqual(captured, [[
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
            {"role": "user", "content": "why is that?"},
        ]])
        # New assistant turn appended and stored under the freshly sent message id.
        self.assertEqual(bot._roast_chains["123:1001"], [
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
            {"role": "user", "content": "why is that?"},
            {"role": "assistant", "content": "answer to the question"},
        ])

    async def test_long_roast_answer_splits_and_maps_every_chunk_to_chain(self):
        fake_bot = FakeRoastBot()
        query = SimpleNamespace(
            message=SimpleNamespace(chat_id=123, message_id=20, get_bot=lambda: fake_bot, reply_text=AsyncMock()),
        )
        context = SimpleNamespace(bot=fake_bot, user_data={})
        draft = {"id": "entry-1", "text": "a reason", "chat_id": 123}
        long_answer = "a" * (bot.TELEGRAM_MESSAGE_LIMIT + 500)

        with patch.object(bot.roast, "is_configured", lambda: True), \
                patch.object(bot.roast, "roast", new=AsyncMock(return_value=_roast_reply(long_answer))), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot, "_sync_memory", new=AsyncMock()) as sync_memory, \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()):
            await bot._roast_draft(query.message, context, draft)

        sync_memory.assert_awaited_once()
        # Answer split into 2 chunks: status edit (id 1001) + one new reply (id 1002).
        self.assertEqual(len(fake_bot.edits), 1)
        self.assertEqual(len(fake_bot.sent), 2)  # status reply + second chunk
        expected_chain = [
            {"role": "user", "content": "a reason"},
            {"role": "assistant", "content": long_answer},
        ]
        self.assertEqual(bot._roast_chains["123:1001"], expected_chain)
        self.assertEqual(bot._roast_chains["123:1002"], expected_chain)

    async def test_reply_to_unrelated_message_falls_through_to_handle_text(self):
        user_msg = SimpleNamespace(
            text="just a normal note",
            reply_to_message=SimpleNamespace(message_id=999),
            chat_id=123,
            message_id=60,
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )
        context = SimpleNamespace(bot=FakeRoastBot(), user_data={})

        with patch.object(bot, "handle_text", new=AsyncMock()) as fake_handle_text:
            await bot.receive_edit_reply(update, context)

        fake_handle_text.assert_awaited_once()

    @staticmethod
    def _voice_reply_update(fake_bot, replied_to=50):
        user_msg = SimpleNamespace(
            voice=SimpleNamespace(file_id="voice-file-1"),
            reply_to_message=SimpleNamespace(message_id=replied_to),
            chat_id=123,
            message_id=60,
            get_bot=lambda: fake_bot,
            reply_text=AsyncMock(),
        )
        return SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )

    async def test_voice_reply_to_roast_message_continues_conversation(self):
        fake_bot = FakeRoastBot()
        bot._roast_chains["123:50"] = [
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
        ]
        update = self._voice_reply_update(fake_bot)
        context = SimpleNamespace(bot=fake_bot, user_data={})

        captured = []

        async def fake_roast(messages, points=None, rules=None, chronology=None):
            captured.append([dict(m) for m in messages])
            return _roast_reply("answer to the spoken question")

        with patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="why is that?")) as fake_transcribe, \
                patch.object(bot.roast, "roast", new=fake_roast), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "get_rules", return_value=[]), \
                patch.object(bot, "_sync_memory", new=AsyncMock()) as sync_memory, \
                patch.object(bot.state_store, "record_voice") as record_voice:
            await bot.handle_voice(update, context)

        # Voice reply never enters the diary flow.
        record_voice.assert_not_called()
        fake_transcribe.assert_awaited_once_with(context, "voice-file-1")
        sync_memory.assert_awaited_once()
        self.assertEqual(captured, [[
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
            {"role": "user", "content": "why is that?"},
        ]])
        self.assertEqual(bot._roast_chains["123:1001"], [
            {"role": "user", "content": "original entry"},
            {"role": "assistant", "content": "first roast"},
            {"role": "user", "content": "why is that?"},
            {"role": "assistant", "content": "answer to the spoken question"},
        ])

    async def test_voice_reply_with_empty_transcription_reports_and_stops(self):
        fake_bot = FakeRoastBot()
        bot._roast_chains["123:50"] = [{"role": "assistant", "content": "first roast"}]
        update = self._voice_reply_update(fake_bot)
        context = SimpleNamespace(bot=fake_bot, user_data={})

        with patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="")), \
                patch.object(bot.roast, "roast", new=AsyncMock()) as fake_roast:
            await bot.handle_voice(update, context)

        fake_roast.assert_not_awaited()
        self.assertIn("did not recognize any speech", fake_bot.edits[-1]["text"])

    async def test_voice_reply_transcription_failure_reports_error(self):
        fake_bot = FakeRoastBot()
        bot._roast_chains["123:50"] = [{"role": "assistant", "content": "first roast"}]
        update = self._voice_reply_update(fake_bot)
        context = SimpleNamespace(bot=fake_bot, user_data={})

        with patch.object(bot, "_transcribe_voice_file", new=AsyncMock(side_effect=RuntimeError("boom"))), \
                patch.object(bot.roast, "roast", new=AsyncMock()) as fake_roast:
            await bot.handle_voice(update, context)

        fake_roast.assert_not_awaited()
        self.assertEqual(fake_bot.edits[-1]["text"], "Error: boom")

    async def test_voice_reply_to_unrelated_message_stays_in_diary_flow(self):
        fake_bot = FakeRoastBot()
        update = self._voice_reply_update(fake_bot, replied_to=999)
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda coro, update=None: coro.close()),
        )

        with patch.object(bot.state_store, "record_voice", return_value="key-1") as record_voice, \
                patch.object(bot.state_store, "find_duplicate_voice", return_value=None), \
                patch.object(bot, "_transcribe_voice_file", new=AsyncMock()) as fake_transcribe:
            await bot.handle_voice(update, context)

        record_voice.assert_called_once()
        fake_transcribe.assert_not_awaited()


class TranscribeVoiceFileTests(unittest.IsolatedAsyncioTestCase):
    async def test_downloads_transcribes_and_removes_temp_file(self):
        downloaded = []

        async def fake_download(path):
            downloaded.append(path)

        fake_bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(download_to_drive=fake_download)),
        )
        context = SimpleNamespace(bot=fake_bot)

        with patch.object(bot, "transcribe", new=AsyncMock(return_value="  spoken words  ")):
            result = await bot._transcribe_voice_file(context, "file-9")

        self.assertEqual(result, "spoken words")
        fake_bot.get_file.assert_awaited_once_with("file-9")
        self.assertEqual(len(downloaded), 1)
        self.assertFalse(os.path.exists(downloaded[0]))

    async def test_removes_temp_file_when_transcription_fails(self):
        downloaded = []

        async def fake_download(path):
            downloaded.append(path)

        fake_bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(download_to_drive=fake_download)),
        )
        context = SimpleNamespace(bot=fake_bot)

        with patch.object(bot, "transcribe", new=AsyncMock(side_effect=RuntimeError("nope"))):
            with self.assertRaises(RuntimeError):
                await bot._transcribe_voice_file(context, "file-9")

        self.assertFalse(os.path.exists(downloaded[0]))


def _memory_progress(handled, total, points, skipped=0, failed=0, aborted_reason=None):
    return bot.profile_rebuild.RebuildProgress(
        total=total,
        processed=handled - skipped - failed,
        skipped=skipped,
        failed=failed,
        points=list(points),
        aborted_reason=aborted_reason,
    )


class MemoryCommandTests(unittest.IsolatedAsyncioTestCase):
    def _update(self, fake_bot, text="/memory"):
        message = SimpleNamespace(
            text=text,
            chat_id=123,
            message_id=50,
            reply_text=AsyncMock(return_value=SimpleNamespace(chat_id=123, message_id=51)),
        )
        return SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=123),
        ), message

    async def test_command_asks_for_focus_and_registers_the_prompt(self):
        context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        update, message = self._update(context.bot)

        with patch.object(bot.roast, "is_configured", return_value=True), \
                patch.object(bot.state_store, "get_profile_points", return_value=["known fact"]), \
                patch.object(bot.profile_rebuild, "is_running", return_value=False):
            await bot.handle_memory(update, context)

        kwargs = message.reply_text.await_args.kwargs
        text = message.reply_text.await_args.args[0]
        self.assertIn("Long-term memory rebuild", text)
        self.assertIn("1 fact(s)", text)
        self.assertIn("Send - to rebuild without extra focus", text)
        self.assertIsInstance(kwargs["reply_markup"], bot.ForceReply)
        # The prompt is registered so the reply is treated as focus, not as a note.
        self.assertEqual(bot._memory_prompts(context), {"123:51": True})

    async def test_command_says_profile_is_empty_when_nothing_is_stored(self):
        context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        update, message = self._update(context.bot)

        with patch.object(bot.roast, "is_configured", return_value=True), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.profile_rebuild, "is_running", return_value=False):
            await bot.handle_memory(update, context)

        self.assertIn("built from scratch", message.reply_text.await_args.args[0])

    async def test_command_refuses_without_a_configured_provider(self):
        context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        update, message = self._update(context.bot)

        with patch.object(bot.roast, "is_configured", return_value=False):
            await bot.handle_memory(update, context)

        message.reply_text.assert_awaited_once_with("AI provider API key is not configured.")
        self.assertEqual(bot._memory_prompts(context), {})

    async def test_command_refuses_while_a_rebuild_is_running(self):
        context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        update, message = self._update(context.bot)

        with patch.object(bot.roast, "is_configured", return_value=True), \
                patch.object(bot.profile_rebuild, "is_running", return_value=True):
            await bot.handle_memory(update, context)

        self.assertIn("already running", message.reply_text.await_args.args[0])
        self.assertEqual(bot._memory_prompts(context), {})


class MemoryFocusReplyTests(unittest.IsolatedAsyncioTestCase):
    def _reply_update(self, text):
        user_msg = SimpleNamespace(
            text=text,
            reply_to_message=SimpleNamespace(message_id=51),
            chat_id=123,
            message_id=60,
            reply_text=AsyncMock(),
        )
        return SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        ), user_msg

    def _context(self):
        return SimpleNamespace(
            bot=FakeEditBot(),
            user_data={bot.MEMORY_PROMPTS_KEY: {"123:51": True}},
        )

    async def test_focus_reply_shows_confirmation_and_never_becomes_a_note(self):
        context = self._context()
        update, user_msg = self._reply_update("  focus on   work and health  ")

        with patch.object(bot.state_store, "get_profile_points", return_value=["a", "b"]), \
                patch.object(bot, "handle_text", new=AsyncMock()) as fake_handle_text:
            await bot.receive_edit_reply(update, context)

        fake_handle_text.assert_not_awaited()
        text = user_msg.reply_text.await_args.args[0]
        self.assertIn("Ready to rebuild", text)
        self.assertIn("Focus: focus on work and health", text)
        self.assertIn("2 fact(s)", text)

        keyboard = user_msg.reply_text.await_args.kwargs["reply_markup"]
        confirm, cancel = keyboard.inline_keyboard[0]
        request_id = confirm.callback_data.removeprefix("memory_confirm:")
        self.assertEqual(cancel.callback_data, f"memory_cancel:{request_id}")
        self.assertEqual(
            bot._memory_requests(context)[request_id],
            {"focus": "focus on work and health"},
        )
        # The prompt is consumed, so a later unrelated reply is not read as focus.
        self.assertEqual(bot._memory_prompts(context), {})

    async def test_skip_tokens_mean_no_focus(self):
        for token in ["-", "  SKIP ", "none", "—"]:
            with self.subTest(token=token):
                context = self._context()
                update, user_msg = self._reply_update(token)

                with patch.object(bot.state_store, "get_profile_points", return_value=[]):
                    await bot.receive_edit_reply(update, context)

                self.assertIn("Focus: none", user_msg.reply_text.await_args.args[0])
                request = next(iter(bot._memory_requests(context).values()))
                self.assertEqual(request, {"focus": ""})

    async def test_unrelated_reply_still_falls_through_to_handle_text(self):
        context = self._context()
        update, _ = self._reply_update("just a normal note")
        update.effective_message.reply_to_message = SimpleNamespace(message_id=999)

        with patch.object(bot, "handle_text", new=AsyncMock()) as fake_handle_text:
            await bot.receive_edit_reply(update, context)

        fake_handle_text.assert_awaited_once()
        self.assertEqual(bot._memory_prompts(context), {"123:51": True})

    async def test_voice_reply_is_transcribed_into_focus_and_never_saved(self):
        fake_bot = FakeRoastBot()
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={bot.MEMORY_PROMPTS_KEY: {"123:51": True}},
        )
        user_msg = SimpleNamespace(
            voice=SimpleNamespace(file_id="voice-file-1"),
            reply_to_message=SimpleNamespace(message_id=51),
            chat_id=123,
            message_id=60,
            reply_text=AsyncMock(),
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )

        with patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="keep the work stuff")), \
                patch.object(bot.state_store, "get_profile_points", return_value=[]), \
                patch.object(bot.state_store, "record_voice") as record_voice:
            await bot.handle_voice(update, context)

        record_voice.assert_not_called()
        self.assertIn("keep the work stuff", fake_bot.edits[-1]["text"])
        request = next(iter(bot._memory_requests(context).values()))
        self.assertEqual(request, {"focus": "keep the work stuff"})

    async def test_voice_reply_without_speech_reports_and_starts_no_request(self):
        fake_bot = FakeRoastBot()
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={bot.MEMORY_PROMPTS_KEY: {"123:51": True}},
        )
        user_msg = SimpleNamespace(
            voice=SimpleNamespace(file_id="voice-file-1"),
            reply_to_message=SimpleNamespace(message_id=51),
            chat_id=123,
            message_id=60,
            get_bot=lambda: fake_bot,
        )
        update = SimpleNamespace(
            effective_message=user_msg,
            effective_chat=SimpleNamespace(id=123),
        )

        with patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="")), \
                patch.object(bot.state_store, "record_voice") as record_voice:
            await bot.handle_voice(update, context)

        record_voice.assert_not_called()
        self.assertIn("did not recognize any speech", fake_bot.edits[-1]["text"])
        self.assertEqual(bot._memory_requests(context), {})


class MemoryCallbackTests(unittest.IsolatedAsyncioTestCase):
    def _context(self, requests):
        return SimpleNamespace(
            bot=FakeEditBot(),
            application=FakeApplication(close_coroutines=True),
            user_data={bot.MEMORY_REQUESTS_KEY: requests},
        )

    async def test_confirm_starts_the_rebuild_task(self):
        context = self._context({"req-1": {"focus": "work"}})
        query = FakeQuery(data="memory_confirm:req-1")
        update = SimpleNamespace(callback_query=query)

        with patch.object(bot.profile_rebuild, "is_running", return_value=False):
            await bot.memory_callback(update, context)

        self.assertIn("Starting the long-term memory rebuild", query.edits[0]["text"])
        self.assertEqual(len(context.application.created_tasks), 1)
        # The request is consumed, so the same button cannot start a second pass.
        self.assertEqual(bot._memory_requests(context), {})

    async def test_cancel_drops_the_request_without_running(self):
        context = self._context({"req-1": {"focus": "work"}})
        query = FakeQuery(data="memory_cancel:req-1")
        update = SimpleNamespace(callback_query=query)

        await bot.memory_callback(update, context)

        self.assertEqual(query.edits[0]["text"], "Memory rebuild cancelled.")
        self.assertEqual(context.application.created_tasks, [])
        self.assertEqual(bot._memory_requests(context), {})

    async def test_stale_request_is_reported(self):
        context = self._context({})
        query = FakeQuery(data="memory_confirm:gone")
        update = SimpleNamespace(callback_query=query)

        await bot.memory_callback(update, context)

        self.assertIn("no longer available", query.edits[0]["text"])
        self.assertEqual(context.application.created_tasks, [])

    async def test_confirm_refuses_while_another_pass_is_running(self):
        context = self._context({"req-1": {"focus": ""}})
        query = FakeQuery(data="memory_confirm:req-1")
        update = SimpleNamespace(callback_query=query)

        with patch.object(bot.profile_rebuild, "is_running", return_value=True):
            await bot.memory_callback(update, context)

        self.assertIn("already running", query.edits[0]["text"])
        self.assertEqual(context.application.created_tasks, [])


class MemoryRebuildRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = SimpleNamespace(bot=FakeEditBot(), user_data={})
        self.status_message = SimpleNamespace(chat_id=123, message_id=20)

    async def _run(self, fake_rebuild, before=None):
        with patch.object(bot.state_store, "get_profile_points", return_value=_items(*(before or []))), \
                patch.object(bot.state_store, "set_profile_points") as saved, \
                patch.object(bot, "_sync_author_memory", new=AsyncMock()) as self.mirror, \
                patch.object(bot.profile_rebuild, "rebuild_profile", new=fake_rebuild):
            await bot._run_memory_rebuild(self.context, self.status_message, "work")
        return saved

    async def test_progress_is_persisted_per_note_and_edits_are_throttled(self):
        async def fake_rebuild(focus, existing, on_progress):
            self.assertEqual(focus, "work")
            self.assertEqual(existing, _items("old"))
            for handled in range(7):
                await on_progress(_memory_progress(handled, 6, _items("old", *(f"f{i}" for i in range(handled)))))
            return _memory_progress(6, 6, _items("old", *(f"f{i}" for i in range(6))))

        saved = await self._run(fake_rebuild, before=["old"])

        # Every note persists, so an abort or a restart never loses the pass.
        self.assertEqual(saved.call_count, 7)
        self.assertEqual(saved.call_args_list[3].args[0], _items("old", "f0", "f1", "f2"))

        # One pull before the pass and one write after it, not one per note.
        self.assertEqual(self.mirror.await_count, 2)

        # Only every 5th note refreshes the message, plus the final result.
        progress_edits = [edit["text"] for edit in self.context.bot.edits[:-1]]
        self.assertEqual(len(progress_edits), 2)
        self.assertIn("0/6 notes", progress_edits[0])
        self.assertIn("5/6 notes", progress_edits[1])
        for text in progress_edits:
            self.assertIn("Rebuilding long-term memory", text)
            self.assertIn("Focus: work", text)

    async def test_final_message_reports_the_delta(self):
        async def fake_rebuild(focus, existing, on_progress):
            return _memory_progress(5, 5, ["a", "b", "c"], skipped=1, failed=1)

        await self._run(fake_rebuild, before=["a"])

        text = self.context.bot.edits[-1]["text"]
        self.assertIn("✅ Long-term memory rebuilt", text)
        self.assertIn("Notes read: 3", text)
        self.assertIn("Empty notes skipped: 1", text)
        self.assertIn("Notes failed: 1", text)
        self.assertIn("Facts: 1 → 3", text)
        self.assertIn("100%", text)

    async def test_aborted_pass_is_reported_as_stopped_early(self):
        async def fake_rebuild(focus, existing, on_progress):
            return _memory_progress(3, 40, ["a"], failed=3, aborted_reason="3 notes in a row failed at note 3/40")

        await self._run(fake_rebuild)

        text = self.context.bot.edits[-1]["text"]
        self.assertIn("stopped early", text)
        self.assertIn("3 notes in a row failed", text)
        self.assertIn("Everything processed so far is saved", text)

    async def test_empty_database_is_reported_without_a_delta(self):
        async def fake_rebuild(focus, existing, on_progress):
            return _memory_progress(0, 0, [])

        await self._run(fake_rebuild)

        self.assertIn("No saved notes found", self.context.bot.edits[-1]["text"])

    async def test_rebuild_failure_is_reported_and_swallowed(self):
        fake_rebuild = AsyncMock(side_effect=RuntimeError("notion down"))

        with patch.object(bot.logger, "exception"):
            await self._run(fake_rebuild)

        self.assertIn("Memory rebuild failed: notion down", self.context.bot.edits[-1]["text"])
        # Only the pull before the pass: a pass that never ran has nothing to write.
        self.assertEqual(self.mirror.await_count, 1)

    async def test_concurrent_pass_is_reported_without_a_traceback(self):
        fake_rebuild = AsyncMock(
            side_effect=bot.profile_rebuild.RebuildAlreadyRunning("already running")
        )

        await self._run(fake_rebuild)

        self.assertIn("already running", self.context.bot.edits[-1]["text"])


class MemorySyncTests(unittest.IsolatedAsyncioTestCase):
    """Local state and the Notion memory pages, kept together in both directions."""

    def setUp(self):
        # Never pulled. A zero would throttle on a host booted under a minute ago.
        bot._last_memory_pull = None

    def _sync(self, adopted: bool, items: list[str], failure: Exception | None = None):
        return AsyncMock(
            side_effect=failure,
            return_value=bot.notion_memory.MemorySync(items, adopted),
        )

    async def test_author_profile_edited_in_notion_replaces_local_state(self):
        # The page carries plain text: an untouched bullet keeps its id, a
        # reworded one becomes a new entry.
        sync = self._sync(adopted=True, items=["stored fact", "typed by hand"])
        with patch.object(bot.state_store, "get_profile_points", return_value=_items("stored fact")), \
                patch.object(bot.state_store, "get_notion_mirror", return_value=["stored fact"]), \
                patch.object(bot.notion_memory, "sync_author_memory", new=sync), \
                patch.object(bot.state_store, "set_profile_points") as save, \
                patch.object(bot.state_store, "set_notion_mirror") as remember:
            await bot._sync_author_memory()

        sync.assert_awaited_once_with(["stored fact"], ["stored fact"])
        save.assert_called_once_with(_items("stored fact", "typed by hand"))
        remember.assert_called_once_with(bot.PROFILE_SECTION, ["stored fact", "typed by hand"])

    async def test_rules_edited_in_notion_replace_local_state(self):
        sync = self._sync(adopted=True, items=["typed by hand"])
        with patch.object(bot.state_store, "get_rules", return_value=_items("stored rule")), \
                patch.object(bot.state_store, "get_notion_mirror", return_value=["stored rule"]), \
                patch.object(bot.notion_memory, "sync_bot_memory", new=sync), \
                patch.object(bot.state_store, "set_rules") as save, \
                patch.object(bot.state_store, "set_notion_mirror") as remember:
            await bot._sync_bot_memory()

        # The stored rule was reworded, so it is a different rule with a new id.
        save.assert_called_once_with([bot.memory.MemoryItem("2", "typed by hand")])
        remember.assert_called_once_with(bot.RULES_SECTION, ["typed by hand"])

    async def test_an_untouched_page_leaves_local_state_alone(self):
        sync = self._sync(adopted=False, items=["stored rule"])
        with patch.object(bot.state_store, "get_rules", return_value=_items("stored rule")), \
                patch.object(bot.state_store, "get_notion_mirror", return_value=[]), \
                patch.object(bot.notion_memory, "sync_bot_memory", new=sync), \
                patch.object(bot.state_store, "set_rules") as save, \
                patch.object(bot.state_store, "set_notion_mirror") as remember:
            await bot._sync_bot_memory()

        save.assert_not_called()
        # The mirror still moves: the page is now known to list these rules.
        remember.assert_called_once_with(bot.RULES_SECTION, ["stored rule"])

    async def test_a_failing_sync_is_swallowed_and_changes_nothing(self):
        sync = self._sync(adopted=True, items=["x"], failure=RuntimeError("notion down"))
        with patch.object(bot.state_store, "get_profile_points", return_value=_items("fact")), \
                patch.object(bot.state_store, "get_notion_mirror", return_value=["fact"]), \
                patch.object(bot.notion_memory, "sync_author_memory", new=sync), \
                patch.object(bot.state_store, "set_profile_points") as save, \
                patch.object(bot.state_store, "set_notion_mirror") as remember:
            await bot._sync_author_memory()

        save.assert_not_called()
        remember.assert_not_called()

    async def test_rules_command_pulls_hand_edits_before_printing(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message)

        with patch.object(bot, "_sync_bot_memory", new=AsyncMock()) as sync, \
                patch.object(bot.state_store, "get_rules", return_value=_items("typed by hand")):
            await bot.handle_rules(update, SimpleNamespace())

        sync.assert_awaited_once()
        self.assertIn("typed by hand", message.reply_text.await_args.args[0])

    async def test_startup_pulls_every_page(self):
        application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))

        with patch.object(bot.notion_memory, "ensure_memory_pages", new=AsyncMock()), \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as author, \
                patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()) as rules, \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()) as chronology, \
                patch.object(bot, "replay_unprocessed_messages", new=AsyncMock()):
            await bot.post_init(application)

        author.assert_awaited_once()
        rules.assert_awaited_once()
        chronology.assert_awaited_once()

    async def test_a_second_pull_inside_the_window_reuses_the_first(self):
        with patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as author, \
                patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()):
            await bot._sync_memory()
            await bot._sync_memory()

        # A roast follow-up seconds later must not cost two more Notion reads.
        author.assert_awaited_once()

    async def test_a_freshly_booted_host_still_pulls(self):
        # `monotonic()` counts from boot: right after one, every timestamp is a
        # small number and must not read as a pull that just happened.
        with patch.object(bot, "monotonic", return_value=1.0), \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as author, \
                patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()):
            await bot._sync_memory()

        author.assert_awaited_once()

    async def test_an_expired_window_pulls_again(self):
        with patch.object(bot, "_sync_author_memory_held", new=AsyncMock()) as author, \
                patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()):
            await bot._sync_memory()
            bot._last_memory_pull -= bot.MEMORY_PULL_TTL_SECONDS
            await bot._sync_memory()

        self.assertEqual(author.await_count, 2)

    async def test_explicit_reads_ignore_the_window(self):
        # /rules and /memory ask for the current list, so they always pull.
        with patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()) as rules, \
                patch.object(bot, "_sync_author_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()):
            await bot._sync_memory()
            await bot._sync_bot_memory()

        self.assertEqual(rules.await_count, 2)

    async def test_memory_is_touched_by_one_coroutine_at_a_time(self):
        running = 0
        peak = 0

        async def slow_sync():
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0)
            running -= 1

        with patch.object(bot, "_sync_author_memory_held", new=slow_sync), \
                patch.object(bot, "_sync_bot_memory_held", new=AsyncMock()), \
                patch.object(bot, "_sync_chronology_memory_held", new=AsyncMock()):
            await asyncio.gather(
                bot._sync_author_memory(),
                bot._sync_author_memory(),
                bot._sync_author_memory(),
            )

        self.assertEqual(peak, 1)


class ModeSwitchTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_and_help_include_main_keyboard(self):
        replies = []

        class Message:
            chat_id = 42
            message_id = 1

            async def reply_text(self, text, **kwargs):
                replies.append((text, kwargs))

        update = SimpleNamespace(effective_message=Message(), args=[])
        context = SimpleNamespace(bot=SimpleNamespace())

        await bot.handle_start(update, context)
        self.assertIn("reply_markup", replies[-1][1])
        self.assertIsInstance(replies[-1][1]["reply_markup"], bot.ReplyKeyboardMarkup)

        await bot.handle_help(update, context)
        self.assertIn("reply_markup", replies[-1][1])
        self.assertIsInstance(replies[-1][1]["reply_markup"], bot.ReplyKeyboardMarkup)

    async def test_mode_switch_commands_and_buttons(self):
        replies = []

        class Message:
            chat_id = 42
            message_id = 1
            text = ""

            async def reply_text(self, text, **kwargs):
                replies.append((text, kwargs))

        msg = Message()
        update = SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id=42))
        context = SimpleNamespace(bot=SimpleNamespace())

        with patch.object(bot.state_store, "set_mode") as mock_set_mode:
            await bot.handle_chat_mode(update, context)
            mock_set_mode.assert_called_with(42, "chat")
            self.assertIn("Chat mode enabled", replies[-1][0])
            self.assertEqual(replies[-1][1]["reply_markup"].keyboard[0][0].text, "📖 Switch to Diary")

            await bot.handle_diary_mode(update, context)
            mock_set_mode.assert_called_with(42, "diary")
            self.assertIn("Diary mode enabled", replies[-1][0])
            self.assertEqual(replies[-1][1]["reply_markup"].keyboard[0][0].text, "🔥 Switch to Chat")

            with patch.object(bot.state_store, "get_saved_language", return_value="ru"):
                await bot.handle_chat_mode(update, context)
                self.assertIn("Режим пиздежа", replies[-1][0])
                self.assertEqual(replies[-1][1]["reply_markup"].keyboard[0][0].text, bot.KEYBOARD_TO_DIARY_BUTTON)

                await bot.handle_diary_mode(update, context)
                self.assertIn("Режим дневника", replies[-1][0])
                self.assertEqual(replies[-1][1]["reply_markup"].keyboard[0][0].text, bot.KEYBOARD_TO_CHAT_BUTTON)

        with patch.object(bot, "handle_chat_mode", new=AsyncMock()) as mock_chat, \
                patch.object(bot, "handle_diary_mode", new=AsyncMock()) as mock_diary:
            for text in ["🔥 Chat", "chat", "пиздеж", "🔥 пиздёж", "/chat", "🔥 Roast", "🔥 Включить пиздеж"]:
                msg.text = text
                await bot.handle_text(update, context)
            self.assertEqual(mock_chat.await_count, 7)

            for text in ["📖 Diary", "diary", "дневник", "📖 дневник", "/diary", "📖 Включить дневник"]:
                msg.text = text
                await bot.handle_text(update, context)
            self.assertEqual(mock_diary.await_count, 6)


class ChatModeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_mode_text_triggers_roast_without_draft_or_notion(self):
        created_tasks = []
        fake_bot = FakeRoastBot()
        bot._chat_mode_chains.clear()

        class Message:
            chat_id = 42
            message_id = 1
            text = "my thoughts today"

            def get_bot(self):
                return fake_bot

        msg = Message()
        update = SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id=42))
        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot.state_store, "record_text") as mock_record, \
                patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast, \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.handle_text(update, context)

            mock_record.assert_not_called()
            mock_roast.assert_awaited_once()
            args = mock_roast.await_args[0]
            self.assertEqual(args[1], [{"role": "user", "content": "my thoughts today"}])
            self.assertEqual(len(created_tasks), 1)

    async def test_chat_mode_voice_transcribes_and_roasts_without_draft(self):
        created_tasks = []
        fake_bot = FakeRoastBot()
        bot._chat_mode_chains.clear()

        class Message:
            chat_id = 42
            message_id = 1
            voice = SimpleNamespace(file_id="voice-id")

            def get_bot(self):
                return fake_bot

        msg = Message()
        update = SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id=42))
        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot.state_store, "record_voice") as mock_record, \
                patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="spoken thoughts")), \
                patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast, \
                patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.handle_voice(update, context)

            mock_record.assert_not_called()
            mock_roast.assert_awaited_once()
            args = mock_roast.await_args[0]
            self.assertEqual(args[1], [{"role": "user", "content": "spoken thoughts"}])
            self.assertEqual(len(created_tasks), 1)

    async def test_chat_mode_accumulates_history_and_summarizes_at_limit(self):
        fake_bot = FakeRoastBot()

        class Message:
            chat_id = 100
            message_id = 1
            text = "message"

            def get_bot(self):
                return fake_bot

        msg = Message()
        update = SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id=100))
        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        bot._chat_mode_chains.clear()

        # Fill 29 turns
        bot._chat_mode_chains[100] = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"}
            for i in range(29)
        ]

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot.roast, "summarize_conversation", new=AsyncMock(return_value="Recap of dialogue")) as mock_sum, \
                patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast:
            msg.text = "message 30"
            await bot.handle_text(update, context)

            mock_sum.assert_awaited_once()
            chain_passed = mock_roast.await_args[0][1]
            self.assertEqual(chain_passed[0]["role"], "system")
            self.assertIn("Recap of dialogue", chain_passed[0]["content"])
            # Recap + 10 retained tail messages
            self.assertEqual(len(chain_passed), 11)
            self.assertEqual(chain_passed[-1]["content"], "message 30")

    async def test_chat_mode_processes_messages_sequentially(self):
        fake_bot = FakeRoastBot()
        execution_order = []

        class Message:
            def __init__(self, text):
                self.chat_id = 200
                self.message_id = len(execution_order) + 1
                self.text = text

            def get_bot(self):
                return fake_bot

        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        async def slow_roast(target, chain, context, status_message=None, failure_markup=None):
            msg_text = chain[-1]["content"]
            execution_order.append(f"start {msg_text}")
            await asyncio.sleep(0.05)
            execution_order.append(f"end {msg_text}")

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot, "_run_roast", new=slow_roast):
            task1 = asyncio.create_task(bot.handle_text(SimpleNamespace(effective_message=Message("first")), context))
            task2 = asyncio.create_task(bot.handle_text(SimpleNamespace(effective_message=Message("second")), context))
            await asyncio.gather(task1, task2)

        self.assertEqual(
            execution_order,
            ["start first", "end first", "start second", "end second"],
        )
        self.assertEqual(len(bot._chat_mode_chains[200]), 2)
        self.assertEqual(bot._chat_mode_chains[200][0]["content"], "first")
        self.assertEqual(bot._chat_mode_chains[200][1]["content"], "second")

    async def test_chat_mode_voice_queues_and_updates_status_while_previous_is_processing(self):
        fake_bot = FakeRoastBot()
        execution_order = []
        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        class VoiceMessage:
            def __init__(self, message_id, file_id):
                self.chat_id = 200
                self.message_id = message_id
                self.voice = SimpleNamespace(file_id=file_id)

            def get_bot(self):
                return fake_bot

        async def fake_transcribe(context, file_id):
            if file_id == "v1":
                await asyncio.sleep(0.01)
                return "voice one"
            elif file_id == "v2":
                await asyncio.sleep(0.02)
                return "voice two"
            return "voice"

        async def slow_roast(target, chain, context, status_message=None, failure_markup=None):
            msg_text = chain[-1]["content"]
            execution_order.append(f"start {msg_text}")
            await asyncio.sleep(0.05)
            execution_order.append(f"end {msg_text}")

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot, "_transcribe_voice_file", new=fake_transcribe), \
                patch.object(bot, "_run_roast", new=slow_roast):
            task1 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(1, "v1")), context))
            task2 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(2, "v2")), context))
            await asyncio.gather(task1, task2)

        self.assertEqual(
            execution_order,
            ["start voice one", "end voice one", "start voice two", "end voice two"],
        )
        edited_texts = [edit["text"] for edit in fake_bot.edits]
        self.assertIn("⏳ In queue...", edited_texts)
        self.assertIn("🔥 Thinking...", edited_texts)
        self.assertEqual(bot._chat_mode_chains[200][0]["content"], "voice one")
        self.assertEqual(bot._chat_mode_chains[200][1]["content"], "voice two")

    async def test_chat_mode_voice_preserves_order_when_second_transcribes_faster(self):
        fake_bot = FakeRoastBot()
        execution_order = []
        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        class VoiceMessage:
            def __init__(self, message_id, file_id):
                self.chat_id = 200
                self.message_id = message_id
                self.voice = SimpleNamespace(file_id=file_id)

            def get_bot(self):
                return fake_bot

        async def fake_transcribe(context, file_id):
            if file_id == "v1":
                await asyncio.sleep(0.05)
                return "first voice"
            elif file_id == "v2":
                await asyncio.sleep(0.01)
                return "second voice"
            return "voice"

        async def slow_roast(target, chain, context, status_message=None, failure_markup=None):
            msg_text = chain[-1]["content"]
            execution_order.append(f"start {msg_text}")
            await asyncio.sleep(0.02)
            execution_order.append(f"end {msg_text}")

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot, "_transcribe_voice_file", new=fake_transcribe), \
                patch.object(bot, "_run_roast", new=slow_roast):
            task1 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(1, "v1")), context))
            task2 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(2, "v2")), context))
            await asyncio.gather(task1, task2)

        self.assertEqual(
            execution_order,
            ["start first voice", "end first voice", "start second voice", "end second voice"],
        )
        self.assertEqual(bot._chat_mode_chains[200][0]["content"], "first voice")
        self.assertEqual(bot._chat_mode_chains[200][1]["content"], "second voice")

    async def test_chat_mode_voice_unblocks_if_previous_transcription_fails(self):
        fake_bot = FakeRoastBot()
        execution_order = []
        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        class VoiceMessage:
            def __init__(self, message_id, file_id):
                self.chat_id = 200
                self.message_id = message_id
                self.voice = SimpleNamespace(file_id=file_id)

            def get_bot(self):
                return fake_bot

        async def fake_transcribe(context, file_id):
            if file_id == "v1":
                raise RuntimeError("whisper failed")
            return "second voice"

        async def fake_roast(target, chain, context, status_message=None, failure_markup=None):
            msg_text = chain[-1]["content"]
            execution_order.append(msg_text)

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot, "_transcribe_voice_file", new=fake_transcribe), \
                patch.object(bot, "_run_roast", new=fake_roast):
            task1 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(1, "v1")), context))
            task2 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(2, "v2")), context))
            await asyncio.gather(task1, task2)

        self.assertEqual(execution_order, ["second voice"])
        self.assertEqual(len(bot._chat_mode_chains[200]), 1)
        self.assertEqual(bot._chat_mode_chains[200][0]["content"], "second voice")

    async def test_chat_mode_text_shows_queued_status_when_waiting_for_voice(self):
        fake_bot = FakeRoastBot()
        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        class VoiceMessage:
            def __init__(self):
                self.chat_id = 200
                self.message_id = 1
                self.voice = SimpleNamespace(file_id="v1")

            def get_bot(self):
                return fake_bot

        class TextMessage:
            def __init__(self):
                self.chat_id = 200
                self.message_id = 2
                self.text = "text message"

            def get_bot(self):
                return fake_bot

        async def slow_roast(target, chain, context, status_message=None, failure_markup=None):
            await asyncio.sleep(0.04)

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="voice msg")), \
                patch.object(bot, "_run_roast", new=slow_roast):
            task1 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage()), context))
            await asyncio.sleep(0.01)
            task2 = asyncio.create_task(bot.handle_text(SimpleNamespace(effective_message=TextMessage()), context))
            await asyncio.gather(task1, task2)

        sent_texts = [s["text"] for s in fake_bot.sent]
        self.assertIn("⏳ In queue...", sent_texts)

    async def test_chat_mode_voice_russian_language_statuses(self):
        fake_bot = FakeRoastBot()
        bot._chat_mode_chains.clear()
        bot._chat_mode_locks.clear()
        bot._chat_mode_tails.clear()

        class VoiceMessage:
            def __init__(self, message_id, file_id):
                self.chat_id = 200
                self.message_id = message_id
                self.voice = SimpleNamespace(file_id=file_id)

            def get_bot(self):
                return fake_bot

        async def slow_roast(target, chain, context, status_message=None, failure_markup=None):
            await asyncio.sleep(0.04)

        context = SimpleNamespace(
            bot=fake_bot,
            application=SimpleNamespace(create_task=lambda task, **kwargs: None),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"), \
                patch.object(bot.state_store, "get_saved_language", return_value="ru"), \
                patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="голос")), \
                patch.object(bot, "_run_roast", new=slow_roast):
            task1 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(1, "v1")), context))
            await asyncio.sleep(0.01)
            task2 = asyncio.create_task(bot.handle_voice(SimpleNamespace(effective_message=VoiceMessage(2, "v2")), context))
            await asyncio.gather(task1, task2)

        edited_texts = [edit["text"] for edit in fake_bot.edits]
        self.assertIn("⏳ В очереди...", edited_texts)
        self.assertIn("🔥 Думаю...", edited_texts)

    async def test_chat_mode_reply_to_memory_note_updates_chain_and_schedules_memory_update(self):
        fake_bot = FakeRoastBot()
        created_tasks = []
        bot._chat_mode_chains[500] = [
            {"role": "user", "content": "yesterday I moved"},
            {"role": "assistant", "content": "cool move"},
        ]
        note = "🧠 Memory updated\nChronology:\n+ 2026-09-20 — moved"
        bot._roast_chains["500:1001"] = [
            {"role": "user", "content": "yesterday I moved"},
            {"role": "assistant", "content": note},
        ]

        class Message:
            chat_id = 500
            message_id = 50
            text = "didn't move, just visited"
            reply_to_message = SimpleNamespace(message_id=1001)

            def get_bot(self):
                return fake_bot

        update = SimpleNamespace(effective_message=Message(), effective_chat=SimpleNamespace(id=500))
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"),                 patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast,                 patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.receive_edit_reply(update, context)

            mock_roast.assert_awaited_once()
            chain_passed = mock_roast.await_args[0][1]
            self.assertEqual(chain_passed[0]["content"], "yesterday I moved")
            self.assertEqual(chain_passed[1]["content"], "cool move")
            self.assertEqual(chain_passed[2]["content"], note)
            self.assertEqual(chain_passed[3]["content"], "didn't move, just visited")
            self.assertEqual(bot._chat_mode_chains[500], chain_passed)

            self.assertEqual(len(created_tasks), 1)
            await created_tasks[0]
            mock_memory.assert_awaited_once()
            called_args, called_kwargs = mock_memory.await_args
            self.assertIn("yesterday I moved", called_args[0])
            self.assertIn(note, called_args[0])
            self.assertIn("didn't move, just visited", called_args[0])
            self.assertEqual(called_kwargs.get("reply_target"), update.effective_message)

    async def test_chat_mode_voice_reply_to_memory_note_updates_chain_and_schedules_memory_update(self):
        fake_bot = FakeRoastBot()
        created_tasks = []
        bot._chat_mode_chains[500] = [
            {"role": "user", "content": "bought a car"},
            {"role": "assistant", "content": "nice ride"},
        ]
        note = "🧠 Memory updated\nChronology:\n+ 2026-09-21 — bought a car"
        bot._roast_chains["500:2001"] = [
            {"role": "user", "content": "bought a car"},
            {"role": "assistant", "content": note},
        ]

        class VoiceMessage:
            chat_id = 500
            message_id = 60
            voice = SimpleNamespace(file_id="voice-reply-id")
            reply_to_message = SimpleNamespace(message_id=2001)

            def get_bot(self):
                return fake_bot

        update = SimpleNamespace(effective_message=VoiceMessage(), effective_chat=SimpleNamespace(id=500))
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"),                 patch.object(bot, "_transcribe_voice_file", new=AsyncMock(return_value="rented, not bought")),                 patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast,                 patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.handle_voice(update, context)

            mock_roast.assert_awaited_once()
            chain_passed = mock_roast.await_args[0][1]
            self.assertEqual(chain_passed[2]["content"], note)
            self.assertEqual(chain_passed[3]["content"], "rented, not bought")
            self.assertEqual(bot._chat_mode_chains[500], chain_passed)

            self.assertEqual(len(created_tasks), 1)
            await created_tasks[0]
            mock_memory.assert_awaited_once()
            called_args, called_kwargs = mock_memory.await_args
            self.assertIn("bought a car", called_args[0])
            self.assertIn(note, called_args[0])
            self.assertIn("rented, not bought", called_args[0])
            self.assertEqual(called_kwargs.get("reply_target"), update.effective_message)

    async def test_chat_mode_reply_to_roast_message_updates_chain_and_schedules_memory_update(self):
        fake_bot = FakeRoastBot()
        created_tasks = []
        bot._chat_mode_chains[500] = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hey there"},
        ]
        bot._roast_chains["500:3001"] = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hey there"},
        ]

        class Message:
            chat_id = 500
            message_id = 70
            text = "going to dentist tomorrow"
            reply_to_message = SimpleNamespace(message_id=3001)

            def get_bot(self):
                return fake_bot

        update = SimpleNamespace(effective_message=Message(), effective_chat=SimpleNamespace(id=500))
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="chat"),                 patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast,                 patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.receive_edit_reply(update, context)

            mock_roast.assert_awaited_once()
            chain_passed = mock_roast.await_args[0][1]
            self.assertEqual(chain_passed[-1]["content"], "going to dentist tomorrow")
            self.assertEqual(bot._chat_mode_chains[500], chain_passed)

            self.assertEqual(len(created_tasks), 1)
            await created_tasks[0]
            mock_memory.assert_awaited_once()
            called_args, called_kwargs = mock_memory.await_args
            self.assertEqual(called_args[0], "going to dentist tomorrow")
            self.assertEqual(called_kwargs.get("reply_target"), update.effective_message)

    async def test_diary_mode_reply_to_roast_message_does_not_schedule_memory_update(self):
        fake_bot = FakeRoastBot()
        created_tasks = []
        bot._roast_chains["500:4001"] = [
            {"role": "user", "content": "draft text"},
            {"role": "assistant", "content": "roast text"},
        ]

        class Message:
            chat_id = 500
            message_id = 80
            text = "just banter"
            reply_to_message = SimpleNamespace(message_id=4001)

            def get_bot(self):
                return fake_bot

        update = SimpleNamespace(effective_message=Message(), effective_chat=SimpleNamespace(id=500))
        context = SimpleNamespace(
            bot=fake_bot,
            user_data={},
            application=SimpleNamespace(create_task=lambda task, **kwargs: created_tasks.append(task)),
        )

        with patch.object(bot.state_store, "get_mode", return_value="diary"),                 patch.object(bot, "_run_roast", new=AsyncMock()) as mock_roast,                 patch.object(bot, "_update_memory_and_chronology", new=AsyncMock()) as mock_memory:
            await bot.receive_edit_reply(update, context)

            mock_roast.assert_awaited_once()
            self.assertEqual(len(created_tasks), 0)
            mock_memory.assert_not_called()
