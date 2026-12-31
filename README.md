# tgrok — Grok-style AI Assistant for Telegram Groups

English | [简体中文](README.zh-CN.md)

Bring the X (Twitter) @grok experience to your Telegram groups: reply to any message,
mention the bot with a question like *"is this true?"*, and it answers based on the quoted
message — powered by your own local LLM or any OpenAI-compatible API.

## Features

- **Quote & ask**: reply to a message + mention the bot — it answers with the quoted content as context (the core @grok workflow)
- **Direct questions**: mention the bot anywhere in a group
- **Follow-ups**: reply to the bot's answers to continue the conversation with full context
- **Private chat**: just message the bot directly
- **Image understanding**: with a vision-capable model, ask about photos and stickers sent in the group. Replying to the bot with a sticker gets a reply even without vision (the model sees the sticker's emoji)
- **Videos and voice messages**: with `GEMINI_MEDIA_MODEL` set, Gemini watches videos, GIFs, round videos, voice messages, and audio and hands the main model a transcript and description (the main model needs no vision)
- **Web search**: the model can search the internet on its own via a `web_search` tool and answer with sources (Tavily / DuckDuckGo / SearXNG / Serper)
- **X posts**: for links to X (Twitter) posts, `open_url` reads the text, quoted post, article, and pictures through fxtwitter (pictures need `ENABLE_VISION`); with `GEMINI_MEDIA_MODEL`, `AUDIO_MODEL`, or `WHISPER_MODEL` it also watches videos up to 3 minutes
- **Calculator**: a built-in `calculate` tool lets the model check arithmetic, percentages, unit conversions, and date math instead of guessing (no setup needed)
- **Sending pictures**: when a picture helps (someone asks for one, or what something looks like), the model calls `send_image` with a direct image link (pages read with `open_url` list their images) or a search query; search results are checked by a vision model (with `IMAGE_CAPTION_MODEL` or `GEMINI_MEDIA_MODEL`) and the picture is sent right after the text reply. Downloads only follow public addresses (each redirect is re-checked), must really be an image, and are capped at 10 MB; at most 4 per reply
- **Drawing and editing pictures**: with `IMAGE_GEN_MODEL` set, the model uses `generate_image` to draw from a description or to edit images people attached, images in the group, and ones it sent earlier; reply to a picture from the bot with what to change to keep editing it
- **Reading files**: send the bot a PDF, Word (.docx), text, or source file, or reply to one and mention the bot; the model reads it with `read_file` before answering, in parts when it's long. Up to 20 MB per file; scanned or password-protected PDFs and old .doc files can't be read
- **Chat summaries**: ask "what was discussed today" or "what did I miss" and the model reads the whole period with `read_chat_log` before summarizing, at most 7 days at a time. What people say to each other is only stored for groups listed in `MEMORY_OBSERVE_CHATS`
- **Long-term memory**: per chat, curated entries (group notes and a profile per person) plus a searchable log of past messages, modeled on Hermes Agent and OpenClaw
- **Slang glossary**: once the bot figures out a meme or metaphor (or someone corrects it), it remembers the real meaning and uses it next time
- **Streaming replies**: answers appear progressively (typewriter style); while waiting, the progress line shows a running timer and the tool being run, and the chat shows "typing…"; long generations won't be cut off by gateway idle timeouts
- **Rich-text replies**: replies are sent as Telegram rich messages (`sendRichMessage`): short paragraphs, bold/italic/code, code blocks, links, spoilers, and long details folded into an expandable quote; the model writes a small whitelist of HTML tags, everything else is escaped, and if Telegram rejects the formatting the reply is resent as plain text
- **Access control**: admin-managed whitelist via bot commands; unauthorized users are silently ignored
- **Bilingual**: all bot messages and the setup wizard available in English and Chinese (`BOT_LANG`)
- **Four LLM protocols**: select OpenAI-compatible Chat Completions, the OpenAI Responses API, native Gemini, or native Claude with `LLM_PROTOCOL`; native Claude keeps Anthropic thinking and tool-use semantics
- Works with local servers, cloud gateways, official OpenAI, Google Gemini, and Anthropic APIs

## 1. Create a Telegram Bot

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`
2. Pick a name and a username (must end with `bot`, e.g. `my_local_ai_bot`)
3. Save the **bot token** (looks like `123456:ABC-xxxx`)
4. **Disable privacy mode** (important — otherwise the bot may not see mentions in groups):
   - Send `/setprivacy` to BotFather → select your bot → choose **Disable**
   - Warning: If the bot was already in a group before this change, **remove and re-add it** for the change to take effect

## 2. Start your LLM server

LM Studio example: open the **Developer / Local Server** page, load a model and start the
server (default `http://localhost:1234/v1`), note the model name shown on the page.

vLLM example:

```bash
vllm serve Qwen/Qwen2.5-14B-Instruct --port 8000
# endpoint: http://localhost:8000/v1, model name: Qwen/Qwen2.5-14B-Instruct
```

## 3. Configure and run

```bash
# install dependencies (a virtualenv is recommended)
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# interactive setup wizard: generates .env step by step
# validates the token online and lists available models for the primary and fallback
# models using each one's protocol (OpenAI-compatible / Claude / Gemini)
python configure.py

# (or configure manually: copy .env.example to .env and edit)

# run
python bot.py
```

Add the bot to a group, then reply to any message with `@your_bot_username is this true?`.

## Configuration (.env)

| Variable | Description | Default |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | token from BotFather | (required) |
| `BOT_LANG` | bot message language: `en` or `zh` | `zh` |
| `LLM_PROTOCOL` | reply-model protocol: `openai`, `responses`, `gemini`, or `claude` | `openai` |
| `LLM_BASE_URL` | OpenAI-compatible, Responses, or Claude endpoint; Claude accepts a root URL or a URL ending in `/v1` | `http://localhost:1234/v1` |
| `GEMINI_BASE_URL` | native Gemini endpoint for Gemini replies and grounding; empty = official Google endpoint | (empty) |
| `LLM_MODEL` | model name | `local-model` |
| `LLM_API_KEY` | API key; anything works for most local servers | `not-needed` |
| `LLM_USER_AGENT` | custom User-Agent (some cloud gateways validate it) | SDK default |
| `SYSTEM_PROMPT` | system prompt; keep it on one line and use `\n` for line breaks (double quotes recommended) | built-in default |
| `MAX_TOKENS` | max tokens per reply | `1024` |
| `LLM_TEMPERATURE` | sampling temperature; empty = backend default, auto-dropped if rejected | (empty) |
| `LLM_TOP_P` | nucleus sampling; empty = backend default, auto-dropped if rejected | (empty) |
| `LLM_EXTRA_BODY` | JSON object passed through by OpenAI-compatible, Responses, and native Claude requests; ignored by native Gemini | (empty) |
| `LLM_FALLBACK_MODEL` | fallback model, used for a reply when the primary model errors before producing text; empty = disabled | (empty) |
| `LLM_FALLBACK_PROTOCOL` / `LLM_FALLBACK_BASE_URL` / `LLM_FALLBACK_API_KEY` | fallback protocol, endpoint, and key; empty = same as the primary model | (empty) |
| `LLM_FALLBACK_EXTRA_BODY` | extra request params for the fallback model (not inherited from `LLM_EXTRA_BODY`) | (empty) |
| `MAX_HISTORY` | messages kept per conversation | `20` |
| `CONVERSATION_KEEP_DAYS` | replies to bot messages younger than this pick up their conversation, also after restarts | `7` |
| `MEMORY_DB` | SQLite database for memory, follow-up history, recent group chat, and usage stats | `memory.db` next to the whitelist file |
| `LOG_DIR` / `LOG_KEEP_DAYS` | daily log files and how many days to keep; `0` days = console only | `logs/` next to the whitelist file / `14` |
| `MEMORY_ENABLED` | per-chat long-term memory: curated entries plus a searchable chat log | `true` |
| `MEMORY_GROUP_CHARS` | character limit of a chat's group notes | `4500` |
| `MEMORY_PROFILE_CHARS` | character limit of each person's profile in a chat | `1500` |
| `MEMORY_ARCHIVE_DAYS` | days to keep the chat log | `90` |
| `MEMORY_CONSOLIDATE_INTERVAL` | minutes between background passes per chat | `60` |
| `MEMORY_CONSOLIDATE_MIN` | new log messages needed before a background pass (or a day passing) | `10` |
| `MEMORY_OBSERVE_CHATS` | comma-separated group chat ids whose non-mention messages also go into the chat log | (empty) |
| `SLANG_ENABLED` | slang glossary: the model saves memes it figured out with `remember_slang`; matching terms get their meaning attached | `true` |
| `SLANG_MAX_ENTRIES` | max glossary entries; the least recently used are dropped | `500` |
| `ENABLE_VISION` | image understanding (vision-capable models) | `false` |
| `GEMINI_MEDIA_MODEL` | Gemini model that watches videos and listens to voice messages; also views images when vision is off. Uses `GEMINI_BASE_URL` / `GEMINI_API_KEY` | (empty) |
| `AUDIO_MODEL` | for videos and voice messages without Gemini: a model that accepts audio through the Responses API (e.g. `gpt-6.3-astra`) listens to the sound, and `IMAGE_CAPTION_MODEL` looks at 8 frames. URL and key default to the fallback model's (`AUDIO_BASE_URL` / `_API_KEY` / `_EXTRA_BODY` override them) | (empty) |
| `WHISPER_MODEL` | used when neither of the above is set, or when `AUDIO_MODEL` fails: speech is transcribed on this machine with faster-whisper (e.g. `small`, about 0.7 GB of memory while running) and `IMAGE_CAPTION_MODEL` looks at 8 frames. The model is downloaded to `WHISPER_DIR` on first use | (empty) |
| `MEDIA_PREFETCH` | transcribe videos and voice messages in the background as soon as they appear | `true` |
| `IMAGE_CAPTION_MODEL` | cheap vision model that describes every group image in a sentence or two as it appears, so the recent chat says what each image is; the reply model opens the original with `view_image` when someone asks about it. Protocol, URL and key default to the fallback model's (`IMAGE_CAPTION_PROTOCOL` / `_BASE_URL` / `_API_KEY` / `_EXTRA_BODY` override them). Empty = no quick read (images still get a number for `view_image`) | (empty) |
| `IMAGE_GEN_MODEL` | model for generating images (e.g. `gpt-image-2`), called through the OpenAI `/images/generations` and `/images/edits` endpoints. URL and key default to the fallback model's, then the main model's (`IMAGE_GEN_BASE_URL` / `IMAGE_GEN_API_KEY` override them). Empty = off | (empty) |
| `IMAGE_GEN_DAILY` | pictures per person per day (from midnight in `BOT_TZ`); admins are exempt; `0` = no limit | `10` |
| `GEMINI_HELPER_MODEL` | Gemini model for memory consolidation; empty = reuse `GEMINI_MEDIA_MODEL` | (empty) |
| `RECENT_CHAT_COUNT` | recent group messages attached to a question; `0` = off | `15` |
| `RECENT_CHAT_MINUTES` / `RECENT_CHAT_KEEP` | each group keeps the last `RECENT_CHAT_KEEP` messages and everything from the last `RECENT_CHAT_MINUTES` minutes, whichever is more | `60` / `50` |
| `MAX_IMAGES` | images attached per request | `4` |
| `SEARCH_PROVIDER` | comma-separated providers: `tavily`, `duckduckgo`, `searxng`, `serper`; empty = off | (empty) |
| `TAVILY_API_KEY` | Tavily API key | (empty) |
| `SERPER_API_KEY` | Serper API key | (empty) |
| `SEARXNG_BASE_URL` | SearXNG instance URL | (empty) |
| `GEMINI_SEARCH_MODEL` | dedicated Gemini grounding model for hybrid search | (empty) |
| `GEMINI_API_KEY` | Gemini/grounding key; empty = reuse `LLM_API_KEY` | (empty) |
| `SEARCH_MAX_RESULTS` | search results fed back to the model per query | `5` |
| `FETCH_CHAR_LIMIT` | page-text characters fed back per `open_url` call | `10500` |
| `JINA_FALLBACK` | use Jina Reader when direct page extraction fails | `true` |
| `JINA_API_KEY` | optional Jina API key for higher rate limits | (empty) |
| `RESEARCH_MODELS` | omp model names (comma-separated) for the `research` tool; each becomes one researcher; empty = off | (empty) |
| `RESEARCH_FALLBACK_MODELS` | backup omp model per researcher (by position; one value = shared); a failed researcher is rerun once on it, unless it ran out of time | (empty) |
| `RESEARCH_TIMEOUT` | seconds each researcher may run; searching ends 60 s before that and the rest is for writing the report | `150` |
| `RESEARCH_SLOW_MODELS` | researcher models that write slowly (a few dozen tokens per second): they stop searching 30 s earlier and keep the report under 400 words; the others are not affected | (empty) |
| `RESEARCH_THINKING` | researcher thinking level (`omp --thinking`) | `low` |
| `RESEARCH_CONCURRENCY` | research tasks running at the same time | `2` |
| `RESEARCH_WARM` | keep one omp process per research model running (about 200 MB each) so a task starts at once instead of after a 10–15 s cold start | `true` |
| `OMP_BIN` | omp executable | `omp` |
| `ADMIN_USER_IDS` | super admin IDs (comma-separated) | (empty) |
| `ALLOWED_USER_IDS` | initial whitelist, first start only | (empty) |

## Access control

**Three modes:**

- `ADMIN_USER_IDS` and whitelist both empty: open mode — everyone can use the bot
- `ADMIN_USER_IDS` set: controlled mode — only **admins + whitelisted users**
- Unauthorized users are **silently ignored** (groups, private chat, `/start` — no feedback at all); attempts are logged

**Admin commands** (silently ignored for everyone else):

| Command | Description |
|---|---|
| `/adduser 123456789` | add user(s) to the whitelist (space-separated IDs) |
| `/deluser 123456789` | remove user(s) from the whitelist |
| `/listusers` | show the current whitelist |
| `/stats` | model calls and tokens for today and the last 7 days, by feature (replies, research, search, media, memory upkeep) and model |
| `/kv` | canned replies: `/kv word=reply` adds or overwrites (multi-line replies are fine; or reply to a message with `/kv word` to use its text), `/kv del word` deletes, `/kv` lists. Whenever anyone sends a message that is exactly that word (no @ needed), the bot posts the saved reply in the chat (not as a reply) without calling the model or remembering anything |
| `/memory` | show this chat's memory entries with their numbers (admins; anyone authorized in a private chat) |
| `/forget [numbers]` | delete the listed entries, or with no numbers clear this chat's memory and log (same permissions) |
| `/forgetme` | delete your profile and messages in every chat (authorized users) |
| `/learn term=meaning\|when` | teach a usage for this chat (the context part is optional); `/learn global ...` for all chats (authorized users) |
| `/slang` | list saved memes and expressions (admins; anyone authorized in a private chat) |
| `/unlearn term` | delete a saved expression (same permissions as `/slang`) |

Memory works in two layers, like Hermes Agent and OpenClaw, and is kept separately per chat in `memory.db` next to the whitelist file (`/data` in Docker):

- **Chat log.** Every exchange with the bot, plus every message in groups listed in `MEMORY_OBSERVE_CHATS`, is stored verbatim in SQLite with full-text search (trigram, so Chinese works; terms shorter than three characters fall back to a slower scan). The model searches it with the `recall` tool by keyword, person, or time, and gets the original messages with dates and speakers, so "who said X last week" gets a real answer instead of a guess. Messages older than `MEMORY_ARCHIVE_DAYS` are deleted.
- **Curated entries.** Group notes (agreements, long-running topics, what the group wants from the bot) and a profile per person (who they are, lasting preferences, what they asked the bot to remember), stored as separate numbered entries with character limits. The model edits them with the `memory` tool during a chat ("remember my birthday is May 3" is saved right then); when a store is full, the tool refuses and lists the entries so the model merges or deletes old ones instead of silently dropping anything. A background pass reads new log messages every `MEMORY_CONSOLIDATE_INTERVAL` minutes (once `MEMORY_CONSOLIDATE_MIN` have piled up, or after a day) and proposes adds, updates, and removals; entries it doesn't mention stay as they are, so memory doesn't drift through repeated rewriting. Passing matters get an expiry and stop being shown afterward.

New conversations start with the group notes, the asker's and the quoted person's profiles, and the last few questions, each marked with how long ago it was. Follow-ups reuse the same history, so this is injected once per conversation and the prompt cache still hits. The note tells the model to ignore it unless it's relevant. Venting, jokes, and passing moods ("I got liquidated, gonna jump off a roof") are not stored as entries. On first start an old `memory.json` is migrated (digest lines become group notes; recent Q&A goes into the log) and renamed to `memory.json.migrated`.

**Silent observation.** List group ids in `MEMORY_OBSERVE_CHATS` (`/memory` in a group shows its id) and the bot also stores messages there that don't mention it, without replying and without a model call per message. Telegram only delivers ordinary group messages to bots with privacy mode off: in BotFather run `/setprivacy` → Disable and re-add the bot to the group, or make the bot a group admin.

**Slang glossary.** Chinese memes, slang, puns, and metaphors rarely mean what they literally say, and the same word can mean different things in different sentences. So the glossary doesn't map a term to one fixed meaning: each term keeps up to three usages, each with when it carries that meaning and the message where it was used that way. When the model works out a usage, from a page that explains it or because someone corrected or explained it, it saves it with the `remember_slang` tool; a correction is added as the newest usage. Whenever a later message (or the message it quotes) contains a saved term, its usages are attached as a reference, with an explicit note to judge by the current context and that the word may well be meant literally. Only terms that actually appear are attached, at most 5; single-character memes such as 典 or 急 only count in short messages. General internet memes are shared by every chat; group in-jokes stay in the group where they were learned. People can teach usages with `/learn term=meaning|when it means this`. With web search on, the bot is also told how to look up memes properly: search "X 是什么梗 / 出处", open pages that explain that specific meme (Moegirl, Zhihu, Baidu Baike, Bilibili explainers) and read them instead of trusting snippets, then check which layer the message uses. The glossary is stored in `slang.json` next to the whitelist file.

In groups you can also **reply to someone's message** with `/adduser` / `/deluser` — no need
to look up their ID.

Whitelist changes apply immediately and persist to `allowed_users.json` across restarts.
`ALLOWED_USER_IDS` in `.env` is only used as a seed on first start.

To find your own user ID: message the bot `/start` (requires access), or use @userinfobot.
Set yourself as admin in `ADMIN_USER_IDS` before the first start.

## LLM protocols and cloud APIs

Set `LLM_PROTOCOL` to choose the wire protocol:

- `openai` (default): OpenAI-compatible `/chat/completions`, using `LLM_BASE_URL`.
- `responses`: OpenAI Responses API `/responses`, using `LLM_BASE_URL`. Use it for models that only support tool calling there, such as `gpt-6.1-sol` (Chat Completions accepts those models only without tools). The bot's tools keep working; set reasoning effort with `LLM_EXTRA_BODY={"reasoning":{"effort":"low"}}`.
- `gemini`: native Gemini through the google-genai SDK, using `GEMINI_BASE_URL` (empty means Google's official endpoint). Google Search and URL context run server-side, so the bot's own tool loop is bypassed.
- `claude`: native Anthropic Messages API, using `LLM_BASE_URL`. Native thinking blocks, signatures, and tool-use semantics are preserved, and the bot's own search tools remain available. With thinking enabled in `LLM_EXTRA_BODY`, the bot normally requires a thinking block first. It tries up to 6 times before switching to the fallback, since some gateways silently drop thinking and the model may expose reasoning or prompt fragments. For `thinking.type=adaptive`, set `CLAUDE_ALLOW_ADAPTIVE_SKIP=true` to accept direct replies and tool calls without a thinking block.

The old `GEMINI_NATIVE_SEARCH` and `CLAUDE_NATIVE` switches are no longer read: if they are still in `.env` without `LLM_PROTOCOL`, the bot refuses to start and says which value to use. Running `python configure.py` once rewrites them as `LLM_PROTOCOL`.

**Fallback model.** Set `LLM_FALLBACK_MODEL` (or use `python configure.py`, step 8.5) to add a backup. Every reply tries the primary model first. If it errors before any text has been streamed (HTTP errors, quota, timeouts, unknown model, and so on), the rest of that reply runs on the fallback model, the progress line says so while switching, and the reply ends with a note naming the fallback model. The note is display-only and is not stored in the follow-up history. If the primary already streamed text before failing, the partial answer is kept as before. The fallback can use a different protocol, endpoint, and key; empty fields reuse the primary model's.

For the official OpenAI API, set `LLM_BASE_URL` to `https://api.openai.com/v1` and use `LLM_PROTOCOL=openai`, or `LLM_PROTOCOL=responses` for models that need the Responses API for tool calling. The bot automatically handles newer models that require `max_completion_tokens`.

`LLM_TEMPERATURE` and `LLM_TOP_P` are optional. `LLM_EXTRA_BODY` is a JSON object for vendor-specific fields such as reasoning effort or thinking settings; it is passed through by OpenAI-compatible, Responses, and native Claude requests, but not native Gemini. If a backend explicitly rejects these optional fields, the adapter retries without them and keeps them disabled for the current process.

You don't have to write that JSON by hand: when `python configure.py` (step 8) sees a reasoning GPT model (o-series, GPT-5 and later), it offers a reasoning-effort menu, accepts a custom value, writes the field the chosen protocol expects (`reasoning.effort` for Responses, `reasoning_effort` for Chat Completions), raises a too-low `MAX_TOKENS` default to 4096, and skips temperature/top_p. Other extra params can be entered as `key=value` pairs, with dots for nested keys, e.g. `thinking.type=enabled, thinking.budget_tokens=1000`.

With a vision-capable model, set `ENABLE_VISION=true` (wizard step 6) to:

- reply to a photo and ask the bot: *"what is this?"*, *"is the claim in this image true?"*
- send a photo with a caption mentioning the bot
- up to 4 images per request; image files over 10MB are skipped

Note: with vision enabled, group images are sent to your configured LLM service — if that's
a cloud API, images leave your server.

**Videos and voice messages.** Main models usually can't watch video or hear audio (Claude doesn't accept video, and relays may not forward it), so Gemini does it for them: set `GEMINI_MEDIA_MODEL` (e.g. `gemini-2.5-flash`) and the bot gives the main model a `watch_media` tool. When someone mentions the bot, replies to it, or sends a private message involving a video, GIF, round video, voice message, or audio (including ones sent as files), the main model sees a note like "sent a voice message (8s), media_id=…" and calls the tool with a specific question (what is said, what happens, where this is) when it needs the content. Gemini downloads the file, watches picture and sound together, and returns a word-for-word transcript plus a description; the main model judges it and answers. The progress line shows "Viewing media: …". In follow-ups the same media can be viewed again with a new question. With `ENABLE_VISION` off, images go through the same path, so text-only models can see them too.

- uses the native Gemini API (`GEMINI_BASE_URL`, empty = Google; key `GEMINI_API_KEY`, empty = reuse `LLM_API_KEY`), shared with grounded search
- the official Bot API only lets bots download files up to 20 MB; larger ones are reported to the main model as too large to view
- with `LLM_PROTOCOL=gemini` there is no bot tool loop, so this doesn't apply
- without Gemini, set `AUDIO_MODEL=gpt-6.3-astra`: it hears speech, music, and sound effects (up to 20 minutes) and `IMAGE_CAPTION_MODEL` looks at 8 evenly spaced frames; motion between frames is lost
- `WHISPER_MODEL=small` works on its own or as a backup for `AUDIO_MODEL`: speech is transcribed on this machine (one at a time, at most 75 seconds of work; it says so when it didn't finish) and `IMAGE_CAPTION_MODEL` looks at 8 frames. Music, sound effects, and motion between frames are lost
- with none of these set, the main model is told plainly that it can't see or hear the media, so it doesn't make up the content
- media are sent to the Gemini or `AUDIO_MODEL` service; after a bot restart, media in old messages must be sent again to be viewed
- **Prefetch**: every video, voice message, etc. the bot receives (including group messages that don't mention it) is transcribed in the background right away, once per file and at most 4 at a time. When someone later quotes it or asks "what did he just say in that voice message", the transcript is already in the question and the main model needs no tool round; if it isn't ready yet, `watch_media` waits for that same job instead of asking again. Voice and video messages in observed groups are logged with their transcript

**Recent group chat.** People often ask the bot about what was just said. Every group message the bot receives (all of them once privacy mode is off) is stored per group, along with the bot's own replies; each group keeps its last `RECENT_CHAT_KEEP` messages and everything from the last `RECENT_CHAT_MINUTES` minutes, whichever is more, so a quiet group's last conversation is still there an hour later. A question gets the latest `RECENT_CHAT_COUNT` of them attached, each line as "time who replying to whom: text", with transcripts for voice and video and a quick description for images. Follow-ups to the bot only get the messages since that reply. Stored in `MEMORY_DB`, so a restart doesn't lose it.

**Keeping speakers straight.** When someone replies to another person's message and mentions the bot, the quoted message is labeled "[Quoted message] sent by: Li (not the person asking)" and the asker's words "[Question] Qiang replied to the message above and asks you: …"; the system prompt tells the model to attribute words to whoever actually said them ("I" in the quoted message means its author). Forwards name the original author (the forwarder only forwarded it), channel and anonymous-admin posts are labeled by the channel, a partial quote is shown, and quoting your own message is marked as such. In the chat log, the quoted words are stored as a separate line under their real author (deduplicated by Telegram message id) and the question only as "(replying to a message from Li) is this true", so later recall and memory consolidation don't pin someone else's words on the asker.

**Speed.** With `GEMINI_HELPER_MODEL` (or just `GEMINI_MEDIA_MODEL`) set, memory consolidation runs on the helper instead of the main model, falling back to the main model if it fails. Display updates never hold up generation: slow or rate-limited Telegram edits don't stall the model or tools, and a rate-limited placeholder is retried instead of dropping the reply.

## Web search

Language models have no internet access by themselves — asked about current events, they
either say so or hallucinate. With web search enabled, the bot attaches a `web_search` tool:
the model decides on its own when to search, the bot performs the search and feeds the results
back, and the model retells the findings in its own words, adding one or two key source links when useful (the message shows a search status while searching).

Set `SEARCH_PROVIDER` to pick a provider (or re-run `python configure.py`, wizard step 7):

| Provider | Extra config | Notes |
|---|---|---|
| `tavily` | `TAVILY_API_KEY` | hosted, LLM-optimized results, best quality; free tier ~1000 searches/mo ([tavily.com](https://tavily.com)) |
| `duckduckgo` | none | zero-config, no key (uses the `ddgs` package); less reliable, may get rate-limited |
| `searxng` | `SEARXNG_BASE_URL` | self-hosted metasearch, free and private; the instance must have JSON output enabled |
| `serper` | `SERPER_API_KEY` | hosted Google results; can be combined with other providers |

Notes:

- The model/backend must support **function calling** (tool calling). Mainstream cloud models
  and recent open models served by LM Studio / vLLM / llama.cpp (with `--jinja`) all do; if the
  backend rejects tools, the bot automatically falls back to plain chat.
- An answer uses at most 3 tool rounds (`SEARCH_MAX_ROUNDS`, shared by search and `calculate`),
  i.e. up to 4 model calls, so tool-assisted answers are a bit slower.

## Deep research (omp)

For questions that need real checking (memes and niche jargon, disputed claims, exact numbers and dates), the
model can call a `research` tool. The task goes to every model in `RESEARCH_MODELS` at once; each runs as a headless
[omp](https://omp.sh) process that may only search and read public web pages, reads the actual pages, and returns key
facts with the sources it read. All reports go back to the reply model, which compares them and decides what to
trust. One call takes about 30 s to 2 min; the reply model keeps using `web_search` for quick lookups. While
research runs, the progress bubble has a "Stop research, answer now" button (asker or admin): the researchers are
stopped at once and the model answers from what they have found so far.

Setup:

1. omp must be installed where the bot runs. The Docker image installs it (pinned by the `OMP_VERSION` build arg;
   `--build-arg OMP_VERSION=` skips it).
2. Give omp the models' endpoint and key. With Docker, `./omp` is mounted as omp's config directory; create
   `./omp/agent/models.yml`. Use each model's native protocol: `anthropic-messages` for Claude, `openai-responses` for
   GPT (base URL ending in `/v1`), and `google-generative-ai` for Gemini (base URL ending in `/v1beta`), rather than
   routing them through a Claude-format translation. For example:

   ```yaml
   providers:
     myclaude:
       baseUrl: https://your-claude-relay.example.com
       apiKey: LLM_API_KEY        # an environment variable name, read from .env; the key stays out of this file
       api: anthropic-messages
       auth: apiKey
       models:
         - id: claude-opus-5-5
     mygpt:
       baseUrl: https://your-openai-relay.example.com/v1
       apiKey: LLM_FALLBACK_API_KEY
       api: openai-responses
       models:
         - id: gpt-6.1-sol
           reasoning: true
   ```

3. Set `RESEARCH_MODELS=myclaude/claude-opus-5-5,mygpt/gpt-6.1-sol` ("provider/model", see `omp models`).
   For backup endpoints, add another set of providers and list them in `RESEARCH_FALLBACK_MODELS` by position: a
   researcher that fails is rerun once on its backup. A researcher whose endpoint returns an error fails right
   away: omp's own request retries are turned off (`tgrok/tools/research_omp.yml`), otherwise a dead endpoint
   holds the whole call until `RESEARCH_TIMEOUT`.
   If one endpoint blocks the server directly (e.g. a Cloudflare 403), set `PI_PROXY_<PROVIDER>=socks5://user:pass@host:port`
   in `.env` (e.g. `PI_PROXY_GROK`); only that provider's requests go through the proxy.

Safety: researchers only get omp's `web_search` and `read` tools, and a hook (`tgrok/tools/research_hook.ts`) blocks
`read` on anything but public http(s) pages, so prompt injection can't make them read local files, omp's own
credentials, or internal addresses. They run in an empty temporary directory and are killed on timeout or when the
reply is cancelled. Hostnames that resolve to private IPs (DNS rebinding) are not caught.

While research runs, the progress line shows one row per researcher with what it is doing right now and which step
it is on ("A claude-opus-5-5: reading reuters.com/… (step 5)"), when it switches to its backup endpoint, and whether it
handed in a report; there is no percentage, because nobody knows in advance how many steps a task takes.
On a server without local model engines, add `disabledProviders: [ollama, llama.cpp, lm-studio]` to
`./omp/agent/config.yml` so omp doesn't probe them at every start.

## Deployment (long-running)

The bot uses **long polling** (it pulls updates from Telegram), so no public IP or domain is
needed — running it at home on the same machine as LM Studio works fine.

### Docker (recommended for servers)

```bash
cp .env.example .env   # fill in your settings (or run configure.py)
docker compose up -d --build
docker compose logs -f # watch logs (also written to ./data/logs/bot.log, one file per day)
```

- `restart: unless-stopped` brings it back after crashes and server reboots
- the whitelist, memory database, and logs persist in `./data` across container rebuilds
- every request gets a number (`#12`) on all of its log lines, and ends with one summary line: time, model rounds, tools used, tokens, reply length
- to reach an LLM on the host from inside the container, use `http://host.docker.internal:port/v1`
  (`localhost` won't work inside Docker)

### systemd (bare-metal Linux alternative)

`/etc/systemd/system/tgbot.service`:

```ini
[Unit]
Description=Telegram LLM Bot
After=network-online.target

[Service]
WorkingDirectory=/opt/tgrok
ExecStart=/opt/tgrok/.venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now tgbot
journalctl -u tgbot -f
```

## FAQ

- **No reaction to mentions in groups**: check that privacy mode is disabled (step 4 above)
  and that the bot was re-added to the group afterwards.
- **The model says it can't access the internet**: by default it really can't. Set
  `SEARCH_PROVIDER` to enable web search (see "Web search" above).
- **"Failed to call the model"**: verify the model service is running and the selected protocol's address and model match it: `LLM_BASE_URL` for OpenAI/Claude, `GEMINI_BASE_URL` for native Gemini, plus `LLM_MODEL`.
- **Conversations forgotten after restart**: follow-up history is stored in `MEMORY_DB` for `CONVERSATION_KEEP_DAYS`
  days; older replies still work, with only the bot's answer as context. Images in stored history come back as "[image]".
