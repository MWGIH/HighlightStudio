# Highlight Studio

Make a football highlights reel from a full match recording (for example from an XbotGo camera) on your own Windows PC, without editing anything by hand.

Highlight Studio listens to the match for **cheers, groans and things people shout on the sideline** ("nice", "unlucky", "what a goal"...). It lists those moments so you can play each one, tick the ones you want and label them. Then it builds the reel.

Everything runs locally. Nothing is uploaded.

## Features

- **Two ways of finding moments:** crowd-noise spikes, and spoken keywords detected by speech recognition ([faster-whisper](https://github.com/SYSTRAN/faster-whisper)) running on your PC.
- **Wind filter:** gusts on the phone microphone are recognised by their low rumble and ignored. The rumble is also stripped out before listening for keywords.
- **Wind removed from the reel's sound:** choose *Reduce* (default) to cut wind rumble by about 17 dB with voices unchanged, *Strong* to cut about 25 dB, or *Keep*. The player previews with the same setting.
- **Built-in player:** click a moment to play its clip with sound. Click the timeline to jump. An orange mark shows where the moment happens. **Full size** opens the clip in your usual video player.
- **Your own keywords** go in `my_keywords.txt`. Add player names, chants or anything people shout. Turn off a built-in word with `-word`. Updates never touch this file.
- **Fewer / more slider and "At most" limit** change the list instantly after one search, from every little shout to just the goals, judged against each match so quiet camera audio works too.
- **Review tools:** tick or untick moments, label them (labels appear on screen in the reel), nudge a moment 2 s earlier or later, or add moments it missed.
- **Several files form one match:** add both halves in order, and MP4, MOV, MKV and WebM can be mixed.
- **Output** as MP4 (GPU-encoded on NVIDIA cards when available) or WebM.
- **Your list saves automatically** next to the video, so you can stop and carry on later.

## Install (Windows)

1. Click **Code → Download ZIP** above, and unzip it somewhere permanent (e.g. `Documents\Highlight Studio`).
2. Double-click **`Setup.bat`**. It finds or installs Python 3.12 and FFmpeg (via `winget`), then installs speech recognition. That's about 1 GB including the NVIDIA GPU libraries.
3. Double-click **`Highlight Studio.bat`** to start.

If speech recognition ever goes missing, the app offers to install it for you.

## Updates

Click **Check for updates** (top right). The app also checks quietly once a day, and the button changes to **⬇ Update available** when there's something new. Updating downloads the latest version from this repository, keeps your `my_keywords.txt`, settings and saved highlights, keeps the replaced files in `previous_version\`, and restarts. If an update changes `Setup.bat`, it tells you to run it once.

The repository is public, so no sign-in is needed. (If it's ever made private, the app asks once for a read-only GitHub token: *Repository access → Only select repositories → HighlightStudio*, *Permissions → Contents → Read-only*, saved only on your PC in `github_token.txt`.)

## Using it

1. **Add files...**: pick the match recording(s), in order.
2. **Find highlights.** The first run downloads the speech model once. A full match takes a few minutes.
3. Go through the list: click a row to play it, click ☐ to tick or untick it, and double-click to add a label such as `Goal - Sam`.
4. **Build highlights reel**: choose MP4 or WebM and where to save it.

See [`README.txt`](README.txt) for the full guide and settings.

## How detection works

| Signal | How |
| --- | --- |
| Crowd noise | Loudness in the voice range (800–3800 Hz) every 0.5 s, compared with the surrounding minute. Every rise of 4 dB or more is noted with its size and how long it lasts. |
| Wind | Loudness in the rumble range (40–250 Hz). A spike is ignored when the rumble jumps much more than the voices, or when the rumble is more than 8 dB louder than the voice range at that moment. |
| Keywords | Word-level timestamps from Whisper (`small.en` "Accurate" or `base.en` "Fast"), matched against `default_keywords.txt` + `my_keywords.txt`. Stretched sounds match (`ahhhh` = `ah`). |

The strongest reactions are placed first and each takes in the signals from 8 s before to 5 s after its loudest point; anything else becomes its own moment, so a long noisy spell can't swallow a quieter goal. Each clip runs from *before* to *after* the moment (default 10 s / 6 s).

**Fewer / more:** the search notes everything, then each moment is ranked against the rest of *that* match by crowd rise + 1.5 × seconds it lasts (up to 6 s) + 4 per different keyword. The slider (0–100) keeps a share of them, strongest first: all at 0, about the top fifth at 50, the top 3% at 100. Moments are labelled *Big cheer* (top 10%), *Cheer* (top 35%) or *Crowd noise*. **At most** caps the count. Moments you've labelled or added by hand always stay in the list.

**Reel sound:** *Reduce* removes the deepest rumble (high-pass at 90 Hz). It then squashes the low band (below 250 Hz) only when a gust hits, so normal low sounds like a ball being kicked survive, and lightly removes steady breeze. *Strong* does the same harder (150 Hz / 400 Hz).

**Limits:** moments where nobody makes a noise can't be detected, so add those by hand. A cheer drowned out by a big gust of wind at the same instant can't be recovered either.

## Files

| File | What it is |
| --- | --- |
| `highlight_studio.py` | The app (Python + Tkinter) |
| `default_keywords.txt` | Built-in keywords (replaced by updates) |
| `my_keywords.txt` | Your keywords (created on first edit; not in the repo) |
| `Setup.bat` | One-time installer |
| `Highlight Studio.bat` | Launcher |

## Requirements

Windows 10/11, Python 3.11–3.13 with Tkinter, FFmpeg (with `ffplay`), and `faster-whisper`. An NVIDIA GPU is optional and is used for speech recognition and MP4 encoding when available.
