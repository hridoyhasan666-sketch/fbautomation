# Sincerely Yours — How the Project Works

Sincerely Yours is an automated content engine for the Facebook Page of the same name. Every day it makes short reels, asks you to approve each one in Telegram, and schedules the approved ones on Facebook.

Everything runs on GitHub Actions, so no computer has to stay on. A free Cloudflare Worker makes the Telegram Approve / Reject buttons respond instantly, and a weekly job reads engagement and shifts the content mix toward what performs.

The current content is vibe reels: short on-screen text, read aloud by the page's narrator, over one to three no-face pictures and copyright-free music. Each reel has one of seven vibes, from Relatable & Chaotic Humor to Cozy & Calming, and the text, music, pictures and pace all match that vibe. Guess-the-quote photocards and the older written formats (then vs now, forgotten habits, short stories) can be switched back on in `config.yaml`.

```
generate (02:00 UTC) → vibe reel → R2 storage → Telegram (you tap Approve)
   → Cloudflare Worker → GitHub approve.yml → Facebook scheduled post
   → weekly: metrics → learning → better format mix
```

---

## Repository layout

| Path | What it does |
| --- | --- |
| `main.py` | Command-line entry point: `generate`, `deliver`, `poll`, `apply`, `schedule`, `metrics`, `learn`, `health`, `test-post`, `bot` |
| `config.yaml` | All settings: AI models, posting windows, enabled formats, topics, hashtags, quality rules |
| `generate/` | Makes posts: vibe reels (`reels.py`), quote picking (`quotes.py`), drafting, quality gates, AI judge, Gemini caller |
| `personas/` | Your writer voice: core rules plus three pillar voices (anthropologist, time traveler, observer) |
| `formats/`, `prompts/` | Briefs for each post format and the prompt templates for draft, judge and polish |
| `render/` | Draws the card images (`card.py`) and renders the quote reels (`quote_reel.py`) |
| `assets/` | Fonts, reel backgrounds sorted by mood (`backgrounds/<mood>/`, plus `GEMINI_PROMPTS.md`) and music sorted by vibe (`audio/<vibe>/`, with `SOURCES.md`) |
| `storage/r2.py` | Uploads reel videos to Cloudflare R2 and makes temporary download links |
| `bot/telegram_bot.py` | Sends posts to Telegram with Approve / Reject buttons and applies your taps |
| `worker/` | Cloudflare Worker that receives Telegram button taps instantly and triggers GitHub |
| `publish/schedule.py` | Schedules approved posts on the Facebook Page through the Meta Graph API |
| `ops/` | Health report (`health.py`) and engagement metrics from Facebook (`metrics.py`) |
| `learn/bandit.py` | Weekly learning: reweights formats by engagement and keeps the best posts as examples |
| `db/database.py` | SQLite database of posts, hooks, metrics and weights |
| `data/` | The database file, the quote library (`quotes.yaml`) and the rendered cards. Rendered reels are kept out of git |
| `.github/workflows/` | The four scheduled jobs that run everything |
| `docs/` | Privacy policy and data-deletion pages required by the Meta app |

---

## Step 1 – Content generation

Each daily run creates 3 posts (`generation.daily_count`). For each post, `generate/pipeline.py` first picks a format, weighted by the learned engagement scores, from the formats listed in `generation.enabled_formats`. Right now the seven reel vibes are enabled (`reel_humor`, `reel_reflective`, `reel_satisfying`, `reel_empowering`, `reel_aspirational`, `reel_energetic`, `reel_cozy`). Each vibe is its own format, so the weekly learning (Step 5) shifts the mix toward the vibes people engage with.

### Vibe reels (current)

`generate/reels.py` makes one reel per vibe picked. The vibes are defined in `config.yaml → reel_vibes`:

| Vibe | Text | Music (`assets/audio/<vibe>/`) | Pictures | Pace |
| --- | --- | --- | --- | --- |
| Relatable & Chaotic Humor | everyday modern-life humor with a punchline | Joplin ragtime | daylight, morning, golden | quick |
| Reflective & Honest | quiet honest truths, or a classic quote (half the time) | Debussy, Satie, Chopin | dusk, night, rain | slow |
| Satisfying | small things clicking into place | Bach preludes | daylight, golden, morning | medium |
| Empowering & Structured | short firm steps or rules | Grieg, Beethoven | morning, daylight | medium-quick |
| Aspirational & Playful | hopeful, light, a little cheeky | Grieg, Mozart | morning, golden, daylight | medium |
| Energetic & Curious | "wait, really?" then-and-now facts (general, never invented) | Mozart, Haydn | daylight, morning | quick |
| Cozy & Calming | warm, soft comfort, or a classic quote (40%) | Satie, Schumann | golden, snow, rain | slowest |

For each reel:

1. **Text.** Gemini writes 2–5 short lines in your persona (`personas/core.md`) for the vibe, plus a short Facebook caption that ends with a question or a "tag someone" line. The text must pass the same style checks as other posts (no emojis, banned AI words, links or exact years) and must not echo recent reels. For Reflective and Cozy, some reels use a checked public-domain quote instead, ending on the author and book. If Gemini fails three times, the reel uses a calm classic quote instead: never filler.
2. **Pictures.** 1 picture for short text, 2 for medium, 3 for long, from the vibe's mood folders in `assets/backgrounds/`, least recently used first. No picture shows a face.
3. **Music.** A track from the vibe's folder, least recently used first. Every track is public domain or CC0 (`assets/audio/SOURCES.md`).
4. **Render.** The narrator (`render/voice.py`, a Gemini voice) reads the text in the vibe's mood (`voice_style`), and each line appears as a handwritten caption while it is spoken. The music drops while the voice speaks. If the voice fails or its daily free limit is used up, the reel is made with captions and music only, and the Telegram message says `voice: OFF`; pictures push in slowly and dissolve into each other. The music is levelled to the same loudness for every reel.
5. **Store.** The MP4 goes to Cloudflare R2 and the post is saved as `pending_approval` with `format = reel_<vibe>`. Telegram shows the vibe and the music track in the private "Details" line.

**Caption and hashtags (Facebook):** the caption line, whose first sentence names what the reel is about, then at most 5 hashtags: the vibe's own four and `#SincerelyYours`. Meta says captions with no more than five do best. The author is never named. Settings: `config.yaml` (`reels.caption` and `reel_vibes.<vibe>.hashtags`).

**YouTube title and description** (`generate/youtube_seo.py`): the title is a whole thought from the reel's own text plus one phrase people search for, for example `Love turns work into rest | Deep Quotes about Love`. Gemini picks both from the text and from the vibe's list in `youtube.search_phrases`; if it fails, the first phrase on the list is used. Letters become `A letter to the one who…`. The description holds the full text, the caption, the search phrase and 3 hashtags. Telegram shows the title before you approve. To retitle reels already on YouTube, see `docs/youtube_setup.md`.

### Guess-the-quote posts (switched off)

These use no AI. `generate/quotes.py` does the following:

1. Loads the quote library from `data/quotes.yaml` (58 quotes, all public domain and checked against the original books).
2. Picks a quote that hasn't been used yet. Rejected posts free their quote again. Once every quote is used, it reuses the one posted longest ago.
3. Decides whether to ask for the **writer** or the **book**, from the quote's `ask` field or at random.
4. Builds the caption: a random question ("Can you guess the writer?") plus the hashtags from `config.yaml → quotes.hashtags` and `#SincerelyYours`.
5. Renders the card image and saves the post as `pending_approval`. The answer (author, book, year) is stored only for your Telegram message, never in the caption.

### Written posts (older formats, switched off)

When formats such as `then_vs_now` or `short_story` are enabled, each post goes through an AI pipeline built on Gemini:

1. **Topic:** picks a topic from `config.yaml → pillars` that hasn't been used in the last 40 posts.
2. **Draft:** `generate/draft.py` combines your persona (`personas/core.md` plus the pillar's voice), the format brief and the topic into one prompt. Gemini returns 3 candidate posts.
3. **Quality gates:** `generate/gates.py` rejects any candidate that has the wrong length, emojis, links, exact years, banned AI words, more than one "!", or a hook too similar to a recent one.
4. **Judge:** Gemini scores the survivors against your persona and past top posts. Nothing scoring under 7.0 is used.
5. **Polish:** a light rewrite of the winner. If the polished version fails the gates, the original draft is kept.
6. **Caption and card:** hook, body and 3–5 hashtags are combined, a card image is drawn, and the post is saved as `pending_approval`.

`generate/llm.py` tries models in order (`gemini-3.1-flash-lite`, then the fallbacks in `config.yaml → models`) and retries when the API is busy. If every model fails, no post is made: the system never posts filler text.

---

## Step 2 – Images and reels

Every post gets a 1080 × 1350 portrait card, drawn in code with Pillow by `render/card.py`. No image AI is involved, so every card looks the same. Finished cards are saved as `data/rendered_cards/card_<post id>.png`.

- **Quote card** (`render_quote_card`): dark warm-black background, a gold kicker such as "GUESS THE WRITER" at the top, a large opening quote mark, the quote centred in a serif font that shrinks to fit, and a gold "— ?" where the author's name would be.
- **Written-post card** (`render_card`): the same dark background with a gold format label, the post's card text, and a footer with the page name.
- **Fonts:** Windows serif fonts locally, DejaVu or Liberation Serif on GitHub's Ubuntu runners.

**Reels** (`render/quote_reel.py`, through `render_text_reel()` for new text and `render_quote_reel()` for quotes) are 1080 × 1920 MP4s that follow Facebook's Reels specs: H.264, yuv420p, a steady 30 fps, a keyframe every 2 seconds, AAC audio at 48 kHz, 3 to 90 seconds. Each takes about 1–3 minutes to render. The narrator is switched on or off with `reels.render.narrate`; `reels.render.voice` is the Gemini voice ID, and each reel is one request (the free tier allows 10 a day per speech model). Hand-written reels can still be made from a YAML file with `python -m render.quote_reel reels/<name>.yaml`.

`render/reel.py` is an older placeholder and is not used.

---

## Step 3 – Approval in Telegram

Nothing reaches Facebook until you tap **Approve** in Telegram. A tap takes effect in about a minute, through a Cloudflare Worker and a GitHub Actions run.

1. **Delivery.** Right after generation, `python main.py deliver` (`bot/telegram_bot.py`) sends each new post to your private chat. You get the card image or the reel video (sent with `sendVideo`), the full caption, a locked answer line that only you see (for quote posts), the post id, and two buttons: ✅ Approve and ❌ Reject.
2. **The tap.** Telegram sends the button press to the Cloudflare Worker (`worker/worker.js`) through a webhook.
3. **Security checks.** The Worker accepts the tap only if Telegram's secret header matches `WEBHOOK_SECRET`, the tap came from your admin chat id, and the button data looks like `approve:post-xxxx` or `reject:post-xxxx`.
4. **Instant answer.** The Worker calls GitHub's `repository_dispatch` API with the action and post id. It then answers the tap in under a second and replaces the buttons with "STATUS: Approved" or "Rejected", so a post can't be tapped twice.
5. **Saving the decision.** The dispatch starts `approve.yml`, which runs `python main.py apply <action> <post id>`. A post changes only if it is still `pending_approval`: Approve sets it to `approved`, Reject sets it to `rejected`.
6. **Confirmation.** For an approved post, the same run schedules it on Facebook right away (Step 4). Telegram then confirms the time, for example "📅 post-1a2b3c4d is scheduled on Facebook for Fri 12 Dec, 13:42 UTC". If no slot is free yet, it tells you the post will be scheduled automatically later.

**Backup path:** if the Worker is switched off (the Telegram webhook is deleted), `schedule.yml` reads the taps every 10 minutes with `python main.py poll` instead.

---

## Step 4 – Publishing to Facebook

Approved posts are not posted immediately. `publish/schedule.py` hands each one to Facebook as a scheduled post at a random time, and Facebook publishes it.

1. **Find waiting posts.** The scheduler loads every post with status `approved` that has no Facebook time yet.
2. **Find taken slots.** It collects the publish times already used, both from its own database and from Facebook's list of scheduled posts for the Page. This way, repeated runs never stack two posts at the same time.
3. **Pick a slot.** `pick_slot` looks up to 3 days ahead (`schedule_days_ahead`) and applies the rules in `config.yaml → meta`:
    - at most 3 posts per UTC day
    - one post per window: 12:00–15:00, 16:00–19:00 and 20:00–23:00 UTC
    - a random minute inside the window, at least 2.5 hours from any other post
    - at least 20 minutes from now (Facebook needs 10)
4. **Send to Facebook.**
    - **Reels** use the three-step Reels upload on `/{page-id}/video_reels`: start a session, have Facebook fetch the MP4 from a temporary R2 link, then finish with `video_state=SCHEDULED` and the chosen `scheduled_publish_time`. The saved Facebook id is the video id.
    - **Cards** go to `/{page-id}/photos` (version v21.0) with `published=false` and the chosen `scheduled_publish_time`. If the card file is missing, it falls back to a text-only post on `/feed`.
5. **Record it.** On success, the post becomes `scheduled`, with its Facebook post id and time saved.

If all slots in the next 3 days are full, the remaining approved posts wait, and a later run schedules them. Scheduling runs right after every Approve tap, and again every 10 minutes from `schedule.yml` as a backup.

`python main.py test-post` publishes one immediate text post to check that the Page token works.

---

## Step 5 – Weekly learning

Every Sunday at 18:00 UTC, `learn.yml` measures how posts performed and adjusts what gets made next.

1. **Metrics** (`ops/metrics.py`): pulls reach, reactions, comments and shares from the Graph API for each published post and saves them in the `metrics` table. For reels it reads the video's reactions and comments, and reach and shares from `/{video-id}/video_insights`.
2. **Score** (`learn/bandit.py`): each post gets an engagement score: `(reactions × 1 + comments × 3 + shares × 5) ÷ (reach ÷ 1000)`. Comments and shares count more than likes.
3. **Reweight formats:** Thompson sampling compares wins and losses per format and sets new format weights, kept between 5% and 40%. `pick_format` in Step 1 uses these weights.
4. **Golden examples:** the top-performing posts are saved as examples that the AI judge compares new drafts against.
5. **Report:** a short weekly summary is printed in the workflow log.

Each reel vibe is a separate format, so this step learns which vibes your audience engages with and makes more of them (each vibe always keeps at least 5%).

---

## Automation: GitHub Actions

Four workflows in `.github/workflows/` run the whole system. They all share one SQLite database (`data/archive_stories.db`) that is committed back to the repo after each run. They use the same `concurrency` group (`fb-engine-db`), so two runs never edit the database at once; they queue instead.

| Workflow | When | Runs | Purpose |
| --- | --- | --- | --- |
| `generate.yml` | Daily, 02:00 UTC (or by hand) | `generate`, then `deliver` | Writes and renders 3 vibe reels, uploads them to R2 and sends them to Telegram |
| `approve.yml` | Instantly, on each Telegram tap | `apply <action> <post id>` | Saves your decision and schedules approved posts |
| `schedule.yml` | Every 10 minutes | `poll`, then `schedule` | Backup: reads taps and schedules anything still waiting |
| `learn.yml` | Sundays, 18:00 UTC | `metrics`, then `learn` | Pulls engagement and reweights formats |

Each run follows the same steps: check out `main`, install Python 3.11 and `requirements.txt`, run the command, then commit `data/` with a message ending in `[skip ci]` and push. `generate.yml` installs `requirements-reels.txt` instead (adds numpy and a bundled ffmpeg). Videos are never committed: only their R2 key is in the database.

---

## Configuration and secrets

**Settings** live in `config.yaml`. The ones you are most likely to change:

| Setting | What it controls |
| --- | --- |
| `generation.enabled_formats` | Which formats are made: the seven `reel_<vibe>` formats now. Remove a vibe to stop making it; use `["guess_quote"]` for photocards |
| `reel_vibes` | For each vibe: what Gemini writes, picture moods, pace, hashtags and how often it uses a classic quote |
| `reels.render` | Default caption timing, loudness and watermark (each vibe's `pace` overrides the timing) |
| `reels.caption` | Maximum number of hashtags, and any extra ones |
| `youtube.search_phrases` | The search phrases YouTube titles are built around, for each vibe |
| `generation.daily_count` | Posts made per day (3) |
| `meta.posts_per_day`, `daily_posting_windows_utc`, `min_gap_hours` | How many posts go out and when |
| `meta.schedule_days_ahead` | How far ahead posts are scheduled (3 days) |
| `quotes.hashtags` | Hashtags for writer and book questions |
| `caption.brand_hashtags` | Tags added to every post (`#SincerelyYours`) |
| `pillars` | Topics and the persona used for each written-post pillar |
| `gates` | Banned words, hook length, minimum judge score |
| `models` | Gemini models and fallbacks |

To add quotes, append them to `data/quotes.yaml` with a unique `id`, `text`, `author`, `book`, `year`, a `mood` list and optional `ask`.

To add reel pictures, put vertical JPEGs with no faces in the matching `assets/backgrounds/<mood>/` folder (see the README and `GEMINI_PROMPTS.md` there). To add music, put a public-domain or CC0 track in `assets/audio/<vibe>/` and list it in `assets/audio/SOURCES.md`.

**Secrets** are never in the code. Locally they come from a `.env` file (see `.env.example`). On GitHub they are set in *Settings → Secrets and variables → Actions*:

| Secret | Used for |
| --- | --- |
| `GEMINI_API_KEY` | Drafting and judging written posts |
| `META_PAGE_ID` | Your Facebook Page id |
| `META_PAGE_ACCESS_TOKEN` | Scheduling posts and reading metrics |
| `TELEGRAM_BOT_TOKEN` | Sending posts and buttons to Telegram |
| `TELEGRAM_ADMIN_CHAT_ID` | Your chat id; only taps from it are accepted |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | Storing reel videos in Cloudflare R2 (the bucket has a 7-day auto-delete rule) |

**R2 stays on the free tier.** The system must never go past R2's free tier (10 GB storage, 1 million Class A and 10 million Class B operations a month). `storage/r2.py` counts every billed operation per month in the `r2_usage` table. It refuses any call that would pass the budgets in `config.yaml → r2`: 5 GB, 100,000 Class A and 1,000,000 Class B, a tenth of the free tier or less. Normal use is about 0.3 GB, 200 Class A and 1,000 Class B a month. If a budget is reached, no reel is made and Telegram tells you why. Uploads are one plain request each, and automatic retries are off, so no call is billed without being counted.

The Cloudflare Worker has its own secrets, set with `wrangler secret put`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, `WEBHOOK_SECRET` and `GITHUB_TOKEN` (fine-grained, this repo only, Contents read and write). `GITHUB_REPO` is set in `worker/wrangler.toml`.

---

## Running, maintaining and troubleshooting

**Local commands** (run from the project folder after `pip install -r requirements.txt` and filling in `.env`):

```bash
python main.py health            # status and upcoming posts
python main.py generate --count 3
python main.py deliver           # send new posts to Telegram
python main.py poll              # apply Approve/Reject taps once
python main.py schedule          # schedule approved posts on Facebook
python main.py metrics           # pull engagement
python main.py learn             # reweight formats
python main.py test-post         # one immediate test post
python main.py bot               # continuous Telegram listener (optional)
```

**Post statuses:** `pending_approval` → `approved` or `rejected` → `scheduled`.

**Common problems:**

| Symptom | Likely cause and fix |
| --- | --- |
| No posts arrive in Telegram | Check the `generate.yml` run log. Make sure `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ADMIN_CHAT_ID` are set |
| Tapping a button does nothing | Worker problem: check its secrets and that the Telegram webhook is set. Taps are still picked up within 10 minutes by `schedule.yml` |
| "Could not reach GitHub" alert in Telegram | The Worker's `GITHUB_TOKEN` expired or lacks Contents write access. Make a new one |
| Approved, but "no free slot yet" | The next 3 days are full. The post is scheduled automatically when a slot opens |
| "Facebook rejected" in the log | The Page token expired or lost permissions. Run `test-post` to check, then replace `META_PAGE_ACCESS_TOKEN` |
| Written posts fail with "All models failed" | Gemini quota or model name problem. Check `GEMINI_API_KEY` and `config.yaml → models` |
| "R2 secrets are missing" in `generate.yml` | Add the four `R2_*` secrets |
| "No background images" | Add pictures to `assets/backgrounds/<mood>/` |
| "Facebook rejected reel" | Check the log message; the Page token needs `pages_manage_posts`. A reel left unapproved for over 7 days has lost its video in R2 |
| A workflow push fails | Another run pushed first. The next run catches up; re-run the job if needed |

**Switching off instant taps:** call Telegram's `deleteWebhook`. The system falls back to polling every 10 minutes.
