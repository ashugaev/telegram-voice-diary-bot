# Usage

Commands live in Telegram's `/` menu (published on startup); `/help` prints the same list plus the preview buttons.

## How it works

1. You send a voice (or text) message to the bot.
2. Voice is transcribed with OpenAI Whisper.
3. The formatter generates a title, tags, and lightly cleaned text.
4. The bot shows the formatted preview. The original recognized text is stored in Notion as `Original Text`.
5. The bot saves it right away — the entry becomes its own row in your Notion database.

## Editing

The processing reply turns into a single note message you edit in place:

```
Generated title

Formatted text

Date: Today (YYYY-MM-DD)

Daily sport health

[        Date: Today (YYYY-MM-DD)        ]
[            🔥 Roast             ]
[  ✓ Saved · Open in Notion      ]
[            🗑 Delete            ]
```

- **Editing via reply** — reply to the note with text or voice instructions to adjust title, text, or tags (e.g. _"change title to X and add tag work"_). The Notion row's title, tags, and body are rewritten; manual Notion body and tag edits are overwritten. `Original Text` stays raw.
- **Date** — opens a 7-day picker and moves the Notion row. **Back to preview** keeps the date.
- **Delete** — asks for confirmation, then moves the row to Notion trash.

If saving fails, the message shows **Retry save** and **Cancel**. If the bot recognizes an already-saved entry, it warns you and offers **Add anyway**.

## Modes: Diary vs Chat (пиздеж)

The bot has two persistent modes, switchable via the single toggle button at the bottom of the screen (`🔥 Включить пиздеж` when in diary mode, `📖 Включить дневник` when in chat mode) or commands (`/diary` / `/chat`):

1. **📖 Diary (default)** — Voice or text messages are formatted, tagged, and saved to Notion automatically.
2. **🔥 Chat (пиздеж)** — Direct ongoing conversation with the roast persona. Messages are kept raw (unformatted), receive immediate roast responses, and do NOT create Notion drafts or entries. Memory updates (author profile and behavior rules) continue working as usual. The conversation accumulates across messages; at 30 messages it automatically summarizes the earlier dialogue into a compact recap and keeps the latest 10 messages. Switching to Diary mode resets the chat conversation history.

## 🔥 Roast mode (разъёб)

Each new text or voice entry gets an automatic roast when an AI provider is configured. Tap **🔥 Roast** to request another take. Roast sends the current draft to a high-reasoning model that plays a blunt-but-caring street-bro: honest, on your side, teasing where it helps, never sugar-coating. The take is posted as a new reply — your draft is never modified.

Reply to any roast message to keep the thread going; the bot sends the whole prior chain plus your reply back to the model. Voice replies work too — they're transcribed first and never become a new diary entry. These conversations live in RAM only and are discarded on restart.

The button is available whenever the active AI provider's API key is set (see [Configuration](configuration.md)). The persona is built in but can be replaced with `ROAST_SYSTEM_PROMPT`; set `ROAST_LANGUAGE` to force a reply language regardless of the entry's language.

When `OPENROUTER_ROAST_MODELS` is set, roast replies also get **Multi** and **Vote** buttons. **Multi** sends the same prompt snapshot to the configured OpenRouter models and posts their answers under the original roast. **Vote** marks the answer you preferred and shows the vote table for that prompt plus the all-time model totals. Votes persist in local state across restarts.

### Behavior rules — `/rules`

Separate from the profile, the bot keeps a short list of **behavior rules** — standing instructions on how it should act ("stop asking questions", "swear less", "be blunter about money"). They are injected at the end of the roast system prompt and **outrank the persona**: on conflict, the rules win.

There are two ways to change the list. Tell the bot in a roast reply how it should behave — or that it should forget a rule — and it edits the list itself. This works **in any turn**: the first roast, a follow-up, a voice reply. Each rule carries an id; the model appends operations addressing those ids (`create`, `modify`, `delete`) to the end of its answer behind an internal marker. The bot strips the marker, applies the operations locally, and posts a short `🧠 Memory updated` note with a `Rules:` block. When nothing should change the model sends no operations at all, so a normal reply costs nothing extra and **local state is never rewritten**. An unreadable block, or an operation aimed at an id that does not exist, is dropped and changes nothing.

Or edit the **`Memory — Bot rules`** page next to your diary database directly: add, reword, reorder, or delete a bullet and the bot adopts your version before its next roast — a page you touched by hand outranks what the bot stored. Emptying the page clears the rules.

`/rules` prints the current numbered list, pulling from Notion first. Rules persist in local state, sync both ways with the page, and are fed into every roast — see [Configuration](configuration.md#memory-pages).

### Author profile

The bot keeps an **author profile** — short one-sentence facts about who you are — refreshed from **every diary message** (best-effort, in the background). It accumulates: the list is meant to grow and get more detailed over time. It covers durable, decision-shaping context across the board — long-term traits, biases and habitual reactions, values, drivers and fears, recurring behavior and decision patterns, key relationships, work, money and big goals, body and routine, skills, and your current life phase (medium-term, not day-to-day). One-off detail is not stored, but a durable pattern behind it is.

A fact is only ever removed when it stopped being true or when it folds into a duplicate — never for looking small, weak, or unrelated to today's note. Nothing has to be re-confirmed to survive.

Under the hood each fact carries an id, and the model answers with operations against those ids (`create`, `modify`, `delete`) — never the profile itself. So the request cost stays flat however large the profile grows, a fact the model does not mention cannot be dropped, and an operation aimed at an unknown id is skipped instead of hitting the wrong fact. An unusable response leaves the accumulated profile intact. Facts persist in local state and are fed back as background context on the next roast. Editing the Notion page by hand works too: a bullet whose text you left alone keeps its id, a reworded one becomes a new fact. Pick the model with `OPENAI_PROFILE_MODEL` (defaults to `OPENAI_SUMMARY_MODEL`).

What an entry taught is reported the same way as a rule change: a `🧠 Memory updated` note under the preview, with an `About you:` block listing the facts gained (`+`) and lost (`−`). A reworded fact shows as both. Reply to the note to discuss it — it continues as a normal roast thread. An entry that taught nothing sends nothing.

The profile also lives on a **`Memory — Author profile`** page sitting next to your diary database, so you can read what the bot knows in the same place as your notes — and correct it: edit the bullets and the bot adopts your version, same as with the rules page — see [Configuration](configuration.md#memory-pages).

### Chronology

Beside the profile, the bot keeps a **chronology** — a dated timeline of what happened to you, refreshed from **every message** the same way (best-effort, in the background). Each line starts with a `YYYY-MM-DD` date: `2026-09-15 — moved to Lisbon`. A note that names no date is dated today; a note that says "yesterday" or "in March" is dated from that.

Only events worth a timeline are stored — trips, moves, job and relationship and health milestones, project starts and ends, big decisions. Moods, meals, and ordinary day recaps are not. An event is removed only when it turned out false or folds into a duplicate.

The timeline is injected into **every** roast and chat request, together with today's date, so the bot can reason about how long ago something was. Changes come as a `🧠 Memory updated` note with a `Chronology:` block — extracted in the same pass as the profile, so an entry that moves both sends one consolidated note.

It lives on a **`Memory — Chronology`** page next to your diary database and syncs both ways like the other two — see [Configuration](configuration.md#memory-pages).

### Rebuilding the profile retrospectively — `/memory`

`/memory` walks your whole diary history and rebuilds the profile from it, in two steps:

1. **Focus** — the bot asks what should drive this pass (what matters most, what to keep, what to drop). Reply with text or a voice message; send `-` to rebuild without extra focus. The reply is only ever read as focus, never saved as a diary note.
2. **Confirm** — the bot echoes the focus and the current fact count, then waits for **✓ Confirm** or **✗ Cancel**. Nothing runs until you confirm.

`/memory` rebuilds the profile only — the chronology is built from new entries as they arrive.

On confirm the bot walks every Notion note **oldest-first, one at a time** — one AI request per note, each fed the profile accumulated so far, exactly like the per-message refresh. Existing facts seed the pass and get corrected as it goes; an empty profile is built from scratch. Focus steers what gets pulled out and how known facts are reframed, and is never stored as a fact itself.

The status message shows a live progress bar (throttled to stay inside Telegram's edit rate limits) and the running fact count, and the final message reports the fact delta plus any skipped or failed notes.

The pass is built to be dull and safe:

- **Sequential** — never concurrent, with a short pause between notes so Notion and the AI provider aren't hammered.
- **Single-flight** — a second `/memory` run is refused while one is in flight.
- **Fault-isolated** — a note that can't be read or extracted is counted and skipped; accumulated facts are untouched.
- **Circuit-broken** — the pass aborts once notes fail back-to-back instead of burning one doomed request per remaining note.
- **Incrementally saved** — facts are persisted after every note, so an abort or a restart never loses the pass.

## Tags

The `Daily` tag is always added. Additional tags can be:

- **Extracted by the formatter** — mention them naturally or define standing behavior rules (e.g. in `/rules` or roast).
- **Edited via reply** — reply to the preview message with instructions like `add tag sport` or `change tags to work, health`.

## Summaries

Every day at 21:00 (your timezone) the bot posts a summary of that day's entries, or a friendly reminder if there were none. Daily and weekly summaries include a small stats block (entry count, saved audio minutes, and the busiest day for weekly reports). Use `/weekly` to generate the weekly report on demand.

`/stat` shows total saved audio time, minutes for each of the last 7 days, and monthly totals for the last 6 months — computed from saved Notion rows with `Audio Duration` filled in.

Date-picker defaults and summaries respect `DIARY_DAY_START_HOUR`: with `DIARY_DAY_START_HOUR=4`, entries before 04:00 belong to the previous diary date.

## Language localization — `/lang`

The bot supports English (default) and Russian:
- `/start` welcomes you in English and offers inline buttons to choose your language.
- `/lang` shows your current language with buttons to switch.
- `/lang en` and `/lang ru` switch the language directly.
- The selection persists across restarts. All messages, buttons, menus, and prompts adapt to the chosen language.
