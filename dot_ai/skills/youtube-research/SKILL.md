---
name: youtube-research
description: Find YouTube videos and find out what they say and show, through ~/bin/ytread (search with upload-date filters, channel uploads, video details and chapters, transcripts from captions or free local transcription, comments with the creator's replies, still frames) and, for questions the transcript can't answer, YouTube's own "Ask" button in the user's browser. Use whenever research leads to YouTube, e.g. product comparisons, reviews, "has anyone tested X vs Y", what gear, settings or music a creator uses, what the comment section says, or when a YouTube page fetch, caption download or yt-dlp call fails (HTTP 429, "Sign in to confirm you're not a bot", n challenge warnings). Not for downloading videos to keep.
---

# YouTube research

Web search snippets and fetched watch pages say almost nothing about a video. `ytread` gets the details and the
transcript for free. Don't call bare `yt-dlp` or `uvx yt-dlp`: without a JS solver and impersonation it misses
formats, and its caption downloads get HTTP 429.

## Running ytread

- Run it as a command: `ytread ...`. It is a `uv` script, so never `python3 ytread` (that fails with "No module
  named yt_dlp").
- It needs network access. In a sandbox that blocks network or writes to `~/.cache`, request permission to run it
  outside the sandbox. If that isn't possible, tell the user YouTube couldn't be reached rather than answering from
  search snippets as if the videos had been checked.

## Steps

1. **Find candidates.** `ytread search "query" -n 15`. For "recent" videos use `--within year` (or no filter) and
   then check upload dates with `info`: a narrow `--within month` mostly returns tiny channels. Run a few phrasings,
   including the creators' own words ("vs", "worth upgrading", "long-term review"), and search in the languages of
   the market or community the question is about (Hindi for India, Japanese for a Japanese product, ...). Web search
   is a good second source. For one creator, list their uploads with `ytread channel <url|@handle>`.
2. **Triage.** `ytread info <id> <id> ...` gives channel, upload date, length, views, chapters and the full
   description. Chapter titles often state the findings, and descriptions often list gear. Drop off-topic videos.
   Gear lists often give only a role and a short link ("Main camera https://geni.us/..."). Don't guess the model
   from the label: follow the link (`curl -sIL <url> | grep -i '^location'`) and read the product from the final
   URL (an Amazon `/dp/` id or `keywords=` part), or read the product page with `webread`.
3. **Read what's said.** `ytread transcript <id> --timestamps`. Use `--max-chars` and `grep` on long videos. Fetch
   transcripts only for the videos that matter after triage, a few at a time: YouTube blocks caption requests from
   an IP for hours after a burst. When captions are blocked or missing, `transcript` downloads the audio and
   transcribes it on the Mac for free (about 30 s for a 15-minute video; it says "via local transcription"). Captions
   in other languages (Hindi auto-captions, for example) usually come through fine; the local models cover English,
   24 other European languages and Japanese (Japanese comes back without timestamps). If a video is spoken in
   another language and the English transcript reads like a machine translation (garbled names and prices), rerun
   with that language's code (`--lang hi`). `info`'s `lang` is set by the uploader and is sometimes wrong, so go by
   what the transcript looks like. Use the chapter times from `info` to cut long
   transcripts.
4. **Check the comments** when the description and transcript don't answer it, especially for questions about a
   creator's gear, settings, editing, music or locations: creators often answer those in replies and pinned
   "behind the scenes" comments, never in the video. `ytread comments <id> --grep "camera|lens|edit"` shows the
   matching threads with any creator reply under them, and counts how many people asked and how many got an
   answer. Look across the creator's recent uploads (`ytread channel` for the ids; `info` prints the channel link),
   with `--creator` to keep only threads the creator wrote or answered. It's free but slow (30–60 s a video, more
   for big threads), so start with 3–5 videos per call, or run larger batches in the background. The creator's own
   comments are printed in full; viewers' are cut at `--chars` (default 400). Comments from viewers are guesses unless the creator confirms them; say which.
5. **When none of that answers it** (it's only on screen, or local transcription isn't available, e.g. on the
   Linux servers), use YouTube's own "Ask" button in the user's browser (next section). It's free.

Most questions are settled at step 2 or 3; gear and workflow questions about a creator often at step 4.

## The browser route: YouTube's "Ask" button

Only when the agent has a tool that controls the user's browser (on the Mac). It runs in the user's signed-in
YouTube, at no API cost.

1. Open the watch page in a new tab. If an ad is playing, wait for it to end or skip it, then pause the main video
   (pressing `k` during an ad pauses the ad instead).
2. Click the "Ask" button under the video. A panel titled "Ask about this video" opens.
3. Type the question into "Ask a question..." inside that panel (not the "Search or ask a question" bar at the top
   of the page) and read the answer from the panel. Product names and timestamps show as links, which some page
   readers drop: if the text has gaps like "The () is noted for its ()", take a screenshot of the panel. Ask for timestamps, and keep each
   question short and specific ("In under 100 words: which tablet do they pick overall, and why? Give timestamps.").
4. For the transcript itself, use "Show transcript" in the description area instead.

If a blocker or extension page replaces the watch page (for example a focus blocker saying the site is blocked),
don't dismiss it or change its settings: tell the user, ask whether they want to allow YouTube for the task or ask
the question themselves, and meanwhile answer from transcripts.

Read only; don't like, subscribe, comment or change settings. The answer is YouTube's AI summary, and it gets
rankings wrong (it reversed a countdown list in testing) and attributes opinions the creator never gave. Check
every ranking, "X beats Y", price or number against the transcript at the timestamp it cites before reporting it;
if there's no transcript, say the claim is from YouTube's AI answer. Without a browser tool (e.g. Codex, or on the
Linux servers), say what couldn't be checked and offer the options below.

## Ask the user first

- **Paid API.** `ytread ask <id> "question" --paid` (the Gemini API watches the video) and `ytread transcript <id>
  --paid` (Gemini transcribes when nothing free worked) cost the user money. Never run them without asking the user
  in this conversation and getting a yes. Both refuse to run without `--paid`, and they need the key from
  `with-secret <purpose> -- ytread ...` (ask the user which purpose if none in `with-secret --list` clearly fits).
  Prefer the browser route.
- **Visual questions.** `ytread frames <id> 12:31 14:35 -o <dir> --sheet` saves stills from a few seconds around
  each timestamp (free, but every image costs the agent's attention).
  - When the user's question is itself about the picture (people's heights, what's on a desk) and the video is
    short (a Short, or a few minutes), that is the go-ahead: pull frames and answer.
  - Otherwise, if the answer is probably only on screen (gear shown but never named, what footage looks like),
    don't go digging on your own. Ask first, or answer from the words and say in the final reply where the visuals
    might hold more ("the bag at 12:31 isn't named; I can pull frames from that moment if you want").

## Commands

```bash
ytread search "pocket 4p vs action 6 d-log" -n 15 [--within week|month|year] [--json]
ytread channel @jaycielinh -n 30 [--json]          # a creator's uploads, newest first (/shorts, /streams too)
ytread info A4EzwHV_4Ow e9nYqQCU0dY [--desc-chars 0] [--json]
ytread comments mg6AvfQZGYY [more ids] [--grep "camera|lens"] [--creator] [--max 500] [--sort top|new] [--json]
ytread transcript A4EzwHV_4Ow [--timestamps] [--lang en] [--max-chars 20000] [--local]   # --local: skip captions
ytread frames siAbYy6OlxI 12:31 14:35 -o frames/ [--window 6] [--every 1] [--sheet]    # see "Visual questions" for when to ask
ytread ask A4EzwHV_4Ow "question" --paid [--start 6:17 --end 9:30] [--low]           # paid: only after the user agrees
```

- URLs or bare 11-character ids both work, including ids that start with `-`.
- Exit codes: 0 ok; 2 nothing available (no transcript by any free route, private or removed video); 64 a mistake in
  the command line (fix the command, don't treat it as a blocked video); 1 setup or other errors.
- Local transcription needs a one-time `ytread setup-local` on the Mac (builds FluidAudio's command-line tool, about
  4 minutes; the models are shared with the VoiceInk app). If `transcript` says it isn't built, run that.
- Captions get blocked per IP after a burst of requests and come back hours later. Don't loop retries; the local
  fallback takes over on its own.

## Reporting

Link each video, give its channel and date, and cite timestamps (`?t=377` or `6:17`). Say which claims came from
the creator's words, which from the description, and which from YouTube's AI answer.
