HIGHLIGHT STUDIO
================
Makes a football highlights reel from a full match recording (e.g. XbotGo).
It listens for cheers, groans and things people shout on the sideline
("nice", "unlucky", "what a goal"...), lists those moments, and lets you pick
the ones you want.

FIRST TIME
----------
1. Unzip this folder somewhere permanent, e.g. Documents\Highlight Studio.
2. Double-click Setup.bat. If it installs Python or FFmpeg it will ask you to
   close the window and run it again - do that once more.
3. Tip: right-click "Highlight Studio.bat" > Show more options > Send to >
   Desktop (create shortcut).

EACH MATCH
----------
1. Copy the match video(s) from your phone to your PC. MP4, MOV, MKV and
   WebM all work, and you can mix them (e.g. half 1 MP4, half 2 WebM).
2. Open Highlight Studio and click "Add files...". If the match is in several
   files, add them all and use Move up/down so they're in order.
3. Click "Find highlights". The first run downloads the speech model
   (a few hundred MB, once). A full match takes a few minutes.
4. Go through the list:
     - Click a row to play its clip in the player on the right (click the
       picture or press Enter to pause; click the timeline to jump; the
       orange mark is the moment itself; "Full size" opens a big window)
     - Click the box in the Keep column to tick/untick a moment
     - Double-click a row to label it, e.g. "Goal - Sam" (shown on screen)
     - "2s earlier/later" moves a moment if the clip starts too late or early
     - "Add moment..." for anything it missed (type the time, e.g. 23:15)
5. Click "Build highlights reel" and choose where to save it. Pick
   "WebM video" as the type (or name it .webm) for a WebM reel. WebM is
   always encoded on the CPU, so it's slower than MP4.

Your list is saved automatically next to the video, so you can close the app
and carry on later - it offers to reload it when you add the same video.

KEYWORDS
--------
Click "Edit keywords..." to open YOUR keyword file, my_keywords.txt, in
Notepad. One word or phrase per line. Add player names, "keeper", your team's
chant - anything people shout. Save it and click "Find highlights" again.

my_keywords.txt is never included in downloads, so updating the app can't
overwrite it. The built-in list is in default_keywords.txt - updates replace
that one, so don't edit it. To switch off a built-in word, add it to
my_keywords.txt with a minus in front, e.g.  -nice

UPDATES
-------
Click "Check for updates" (top right). The app also checks quietly once a
day; the button changes to "Update available" when there is something new.
Updating keeps your my_keywords.txt, settings and saved highlights, keeps
the replaced files in previous_version\ and restarts the app.
While the GitHub repository is private, the first check asks for a token:
  Repository access: Only select repositories > HighlightStudio
  Permissions: Contents > Read-only
It is saved only on your PC (github_token.txt).

SETTINGS
--------
Moments: more/fewer  Changes the list instantly after a search - no need to
                    search again. Every moment is judged against the rest of
                    THAT match, so a quiet camera mic and a loud sideline both
                    work: far left keeps everything, the middle about the top
                    fifth, far right only the top 3% (the goals).
                    Longer cheers and keywords heard during them rank higher.
                    The list labels each one Big cheer (top 10% of the match),
                    Cheer (top 35%) or Crowd noise.
At most             Keep only the strongest 10, 15, 20... moments. Handy
                    when you want a reel of a set length.
                    Moments you removed stay removed; ones you added or
                    labelled stay, whatever you do with these two.
Ignore wind noise   On by default. Ignores gusts of wind on the microphone
                    (low rumble) and filters it out before listening for
                    keywords. The box at the bottom says how many it ignored.
Speech model        Accurate (default) catches more words; Fast is quicker.
Seconds before/after  How much of the build-up and celebration each clip keeps.
Wind noise          How the reel's sound handles wind on the microphone:
                    Keep = untouched, Reduce (default) = removes most of the
                    rumble while voices sound the same, Strong = removes more
                    but voices and cheers get slightly thinner. The player
                    uses the same setting, so you hear what you'll get.
Use GPU             Uses your NVIDIA card for speech and video. If it can't,
                    the app falls back to the CPU automatically.

TIPS
----
- If "Find highlights" says speech recognition isn't installed, click Yes
  and the app installs it for you (about 1 GB, a few minutes).
- A cheer drowned out by a big gust at the same moment can't be recovered.
  A small foam windshield on the phone helps a lot.
- Moments where nobody makes a noise (a quiet bit of skill, a save nobody
  cheered) can't be detected - add those with "Add moment...".
