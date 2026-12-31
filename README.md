# Rit Downloader

Search YouTube (and other sites), load every video a person or channel has published, and download them one at a time or in bulk, as video or audio, in the quality you choose.

## Fixed in 1.11.1
- **Online videos that did not play.** YouTube only accepts a video's address a few seconds after giving it out. The player asked too early, so some videos stayed black. It now waits for the right moment, and no longer looks the same video up again and again.
- **"YouTube asked to confirm you're not a robot".** The video now plays in YouTube's own player, in the same place and with the same buttons. **Sign in to YouTube** in Accounts usually ends the check, and the player now uses that sign-in. The app also asks YouTube much less often.
- **The ▶ button** tries again when an item could not be opened.
- **Accounts: "Bad request".** **Repair this site** now removes everything the site saved. Before, one unusual cookie could stop the whole repair. The app then tries the site's other entrances by itself. **Details** shows what the site answered.
- **Open in its own window** (in Accounts, under ⋯): for sites that refuse to work or to sign in inside the app. Sign in there, close the window, and you stay signed in inside the app.

## New in 1.11
- **Lock and unlock files.** In **Tools > 🔐 Lock and unlock files**, put a password on any file, or open locked files when you know their password. Unlocking works for PDF, Word, Excel, PowerPoint, ZIP and 7z files. PDFs and modern Office files (DOCX, XLSX, PPTX) stay in their own format when locked. Everything else goes into a locked ZIP that 7-Zip, WinRAR and phone apps can open. Encryption is AES-256. Files are never cracked: without the password they can't be opened, and a lost password can't be recovered.
- **Show or hide a password** with the eye button on every password box.
- **Listen inside Tools.** Results of Separate music, Audio studio and the other tools play right there: pause, resume, back and forward 10 seconds, stop, previous and next, repeat, repeat a part (A-B), speed and volume. One button switches between the original and the result at the same moment.
- **Mixer.** Play the separated parts of a song together, set the volume of each one, mute or solo it, and save your own mix.
- **Accounts.** Google is there for searching the whole web. The row of sites has a scroll bar and arrows, and any site can fill the whole screen (Esc to go back). Zoom, sub-tabs, and saving a page as PDF or picture are new. Sites you have open refresh by themselves while you are not using them, and a badge shows when a site has something new.
- **"Bad request" errors in Accounts.** The app now tells sites the right browser version after Edge or Chrome updates itself, and repairs a site that answers with this error. **⋯ > Repair this site** does the same by hand. TikTok no longer stays on "Please wait…".
- **Player.** Everything you choose starts from the beginning. **↪ Continue from…** takes you to where you stopped, only if you press it. **⬇ Download** saves any item as audio (MP3, M4A, Opus, FLAC, WAV) or video, or saves a copy of the file. New sound presets: clear speech, more bass, night, louder.

## New in 1.10
- **Accounts open inside the app.** YouTube, Facebook, Instagram, TikTok, X, Threads, WhatsApp, Snapchat and Vimeo each open in their own tab inside Rit Downloader, with no outside browser window. Back, forward, reload and the address bar work. Videos play with sound, pop-ups open as sub-tabs, and files you upload or download work. Right-click a video link (or press **⬇ Download**) to download it as video or audio, or **▶ Play** to play it in the app's player. Each site stays open while you use the rest of the app.
- **Documents in Convert.** PDF to Word (DOCX) keeps the headings, fonts, colours, tables, lists and pictures, so you can edit the result. PDFs also become DOC, ODT, RTF, text, web pages, or one picture per page. Word, text, Markdown and web pages become PDF, DOCX, ODT, RTF, text or HTML. PowerPoint and Excel files become PDF and other formats. Pictures become PDF. Microsoft Office or LibreOffice is used when the computer has it, for the exact look. Otherwise the app converts on its own.
- **PDF tools.** Join PDFs and pictures into one PDF, in the order you choose. Split a PDF by pages ("1-3, 5, 8-"). Add a password (AES-256) or remove one. **Compress to a size** now makes PDFs smaller while the text stays sharp.
- **Separate music.** Split songs and videos into vocals and instrumental, instrumental only (karaoke), or 4 parts (vocals, drums, bass, other) or 6 parts (plus guitar and piano). It uses Demucs, an AI model made by Meta, on your own computer: nothing is uploaded. The music is read without loss and saved as FLAC 24-bit, WAV 32-bit float or MP3 320 kb/s. For videos it can also make a karaoke video. The engine is a free add-on of about 1.6 GB, installed once when you ask, in a folder you can choose, and removable at any time.
- **Audio studio.** Change the key (±12 semitones) or the speed (50–200%, the key stays the same) with the studio-grade Rubber Band engine. Make files equally loud (EBU R128: streaming −14, podcasts and sermons −16, radio −23 LUFS), measured first and then set exactly. Remove hiss, hum or strong background noise. Videos keep their picture.

## Find a video from a picture
- In **Browse > 📷 Picture**, drop, paste (Ctrl+V) or choose a screenshot or photo of a video: its title, the player, or a post that shares it.
- The app reads the words in the picture on your computer, searches for them, and compares every result's picture with yours. The video that matches is put first and marked **✓ Match**.
- You can change the words and search again. **Search the whole web (Google Lens)** opens Google Lens with the picture in your browser. The picture is only sent to Google when you click it.

## Tools: convert, compress, resize
- **Convert** many videos, songs and pictures at once, to one or several formats (MP4, MKV, WebM, MOV, AVI, GIF, MP3, M4A, AAC, Opus, OGG, FLAC, WAV, JPG, PNG, WebP, AVIF, BMP, TIFF, ICO). When the new format can hold the original streams, they are copied unchanged: no quality is lost and it takes seconds. Otherwise the quality can't be told from the original (H.264 CRF 17, VP9, AAC 256 kb/s), or it is lossless (FLAC, WAV, PNG).
- **Compress to a size** you choose, such as 16 MB for WhatsApp or 25 MB for email, or to a share of the original size. Videos use two-pass encoding and are checked to really fit. Sound gets the exact bitrate. Pictures keep the highest quality that fits. Other files are zipped.
- **Resize pictures** by percentage, width, height, to fit or fill a box, or to an exact size, with presets for posts, stories and thumbnails. Lanczos resizing keeps them sharp, with their colours and photo details. iPhone photos (HEIC) work, and animated GIFs keep moving.
- **Take out the sound** of videos, copied unchanged when possible.
- Drop files on the Tools tab, choose them, or pick from your downloads. Originals are never changed. Results get their own names, next to the original or in a folder you choose.

## Accounts
- The **Accounts** tab has a tab for Google, YouTube, Facebook, Instagram, TikTok, X, Threads, WhatsApp, Snapchat and Vimeo, each with its logo and whether you are signed in.
- **Sign in** opens the site right inside the app, in its own private browser profile (Edge, Chrome or Brave runs hidden behind it). You type your password on the site itself. Rit Downloader never sees it, and your usual browser is not touched.
- Videos you can see when signed in (private, members-only, age-restricted) then download without any extra steps. Turn this off with **Use these sign-ins for downloads**. **Sign out** removes the sign-in from the app.

## Fixed in 1.9.1
- **Accounts:** "The browser could not be started" no longer happens. It came when the app was opened from the installer's last page: Edge restarted itself and was left running hidden. A browser left over from earlier is now reused or closed, and closes with the app even after a crash. **Sign out** now really signs you out of that one site.
- **Tools:** each tool has its own description, and the drop area says which files that tool takes. HEIC photos, resizing animated GIFs, WebM to MP4 (now plays on every phone and TV) and AAC output are fixed.

## More in 1.9
- **Part of a video from a link:** in **Paste a link**, fill in **from** and **to** to download only that part, as video or audio. Leave them empty for the whole video.
- **Watermark:** choose to remove it (download the clean video when the site offers one, for example TikTok) or keep it, in Paste a link or Settings > Video.
- **Threads** videos download from threads.com and threads.net post links.
- **Library > Files:** **Get audio** makes the sound of a downloaded video on your computer, without downloading again. **Get video** downloads the video of a recording you only have as audio.
- **Player > ☑ Select:** choose several items, then download them as video or audio, in the quality and format you choose. Files you already have are converted on your computer instead of downloaded again.
- **No unexpected downloads:** a copied channel or playlist link is only offered for opening in Browse, and a channel or playlist link sent to the download list is refused instead of downloading everything in it. Buttons no longer keep the keyboard focus after a click, so pressing Space or Enter later can't start a download again.

## Sign-in for restricted videos ("Could not copy Chrome cookie database")
The easiest way is the **Accounts** tab (see above).
Public videos never need a sign-in, so keep **Settings > Sign-in** set to **Off** unless you download age-restricted, members-only or private videos.
- **On Windows, Chrome and Edge can't be used for sign-in.** They lock their sign-in data while open and encrypt it even when closed. That causes the error "Could not copy Chrome cookie database".
- **What works:** **Firefox** (signed in to YouTube), or a **cookies.txt file**. To get one, install the free browser extension "Get cookies.txt LOCALLY", open youtube.com while signed in, click Export, then choose the file in Settings > Sign-in.
- Click **Test sign-in** to check the source right away.
- If a sign-in can't be read, downloads **continue without it** and a banner explains what happened. Downloads no longer fail because of this.

## Built-in player
Open the **Player** tab to watch and listen to everything you have downloaded, and to stream videos from your searches without downloading them.
- **Every format plays.** Files the browser can't play directly (HEVC/H.265, MKV, AVI, WMV, FLV, MPEG, AC3, DTS, WMA…) are converted on the fly while they play, on the graphics card when there is one (NVIDIA, Intel, AMD or Apple). Seeking still works.
- **Play search results without downloading.** In Browse, hover a video and press ▶ to watch it, or 🎧 to listen to the sound only (uses less data). Use **▶ Play all** or **🎧 Listen to all** for everything shown. Streaming quality is in Settings > App, and **⬇ Download** in the player downloads what you're watching.
- **Smooth online streaming.** Online videos are fetched in pieces at full speed, about 20 times faster than before, so they no longer lag or stop. The next online item in Up next is prepared in the background, so it starts at once.
- **Repairs itself.** If playback stalls, a connection drops or an online link expires, the player reconnects and carries on from the same moment.
- **While streaming:** choose the quality (360p to 1080p) in the player, or switch to **Listen only** to save data and back to video, without losing your place. A small label shows how the item is playing (original file, converted, graphics card, streaming quality).
- **A-B repeat** loops a section, such as a verse, a song or a key point of a sermon. **📷 Snapshot** saves the current picture as an image.
- **All media** lists your audio and video. Search it, filter by channel or type, then click a file or **Play all**. **Up next** is your play queue; use ＋ to add an item to play next.
- Everything you choose **starts from the beginning**. If you stopped part-way last time, **↪ Continue from…** takes you there. The list shows how much of each file you have played.
- **Speed** from 0.5× to 2×, **sleep timer** (15–60 minutes, or at the end of an item), **shuffle**, **repeat** (all or one), **full screen** and **picture-in-picture** for video.
- A **mini-player** at the bottom keeps playing while you search, download or browse your library.
- **Keys:** Space play/pause, ← → 10 seconds, Shift+← → previous/next, 0–9 jump to 0–90%, < > speed, S snapshot, M mute, F full screen. Keyboard media keys work too.
- **Play** buttons appear in Downloads, in Library (per channel, and in each channel's Files window) and on downloaded videos in Browse.

## Software and any file
- Choose **Browse > Software & files**, or try one of the example programs shown there (VLC, 7-Zip, LibreOffice, OBS Studio, Audacity, GIMP, Python…). Then paste a direct download link (.exe, .msi, .zip, .7z, .dmg, .pkg, .apk, .iso, .pdf…) to download that file.
- Or paste a program's **download page** from any website. Rit Downloader lists every downloadable file on the page, labelled with its type (EXE, MSI, ZIP…). If a page only links to another page that holds the files, the app follows it.
- **GitHub projects:** paste any github.com project link to get the files of its latest release.
- A few websites block automatic downloads. For those, right-click the download button in your browser, choose "Copy link", and paste that link.
- Files download with **several connections at once** (Settings > Speed) and can be **paused and resumed**, even after a restart.
- Each finished file shows its **SHA-256** checksum. Click it to copy, then compare it with the checksum on the website to make sure the file is genuine.
- Programs are labelled **Program** and are never run automatically. On Windows they keep the "downloaded from the internet" mark, so SmartScreen still checks them.
- Files are saved in a **Software** folder inside your download folder. You can rename it in Settings.

## Play, delete and clear
- **Play** audio and video right inside the app (Downloads list and Library > Files).
- **Delete files** from Downloads ("Delete file"), from Browse (✕ on a downloaded video, or "Delete selected files") and from Library ("Files" for any channel: delete selected, delete all, or "Remove from library" to keep the files and forget the history).
- Deleted files go to the **Recycle Bin**, so you can get them back. Only files that Rit Downloader downloaded can be deleted.
- **Clear results** in Browse. Duplicate copies found by the library can be deleted with one click.
- **Optional:** turn on Settings > "Offer to download links I copy". When you copy a video or download link anywhere, the app offers to download it.

## Paste many links at once
Open **Browse > Many links** and paste a whole list: one link per line, or a message, email or web text with links in it.
- Mix anything: videos, channels, playlists, software pages and direct files.
- **Open a file** reads a text file, a CSV spreadsheet or saved browser bookmarks. You can also drop links or a file anywhere on the window.
- **Show as a list** lets you look first and choose. **Download all now** queues everything with the quality set in the bottom bar. **🕒** schedules the whole list.
- For channels and playlists, choose whether to take everything or only the first 5 to 100 videos.
- Take only a part, or set the format, by adding it after a link: `https://youtu.be/... 0:10:00-1:05:00 mp3`
- Repeated links and videos you already have are skipped. A report shows what happened to each link, and failed ones can be tried again or copied.
- **Copy links** does the reverse: it copies the links of the selected results, to share or save.
- Up to 1,000 links can be read at a time.

## Schedule downloads
- In Browse, select videos or files and click **🕒 Schedule**. With nothing selected, it schedules everything new that's shown. Each software file card and a channel's "new videos" bar also has a 🕒 button.
- Pick a time, or use **In 1 hour**, **Tonight at midnight**, **Tonight at 2:00**, **Tomorrow at 6:00** or **Saturday at 8:00**.
- Scheduled items wait in Downloads with their start time. Use **Start now**, **Change time** or **Remove**. Any waiting or paused item can be scheduled too.
- The app has to be running at that time. It can stay in the tray, and you can turn on "Start automatically when I sign in" in the installer.
- Settings > Speed also has **download hours**, which limits all downloads to a daily time window.

## Each Browse tab keeps its own search
Videos, Channels & people, Playlists, Paste a link, Many links and Software & files each remember their own search text, results, filters and Back history. A link pasted in Software & files never appears in the other tabs.

## The download list
- **What you ask for last downloads first.** A new request goes to the front of the queue, and older unfinished items wait behind it. Every waiting item shows its place ("Number 3 in line").
- **One row per channel** when several channels are in the list, each with **Download first**, **Pause**, **Resume** and **Remove**. Click a channel's name to show only that channel.
- **Download next** on any waiting item moves it to the front.
- **Clear finished**, **Clear failed** and **Clear all** empty the list. Clear all stops running downloads. Files already downloaded are never deleted.
- **No internet?** Downloads wait ("Waiting for internet connection") and continue by themselves when the connection is back. No attempts are wasted.

## Reliability and extra options
- **Clear errors.** Messages such as "private video", "members only", "age-restricted", "not available in your country", "live stream not started" or "disk full" explain what to do.
- **Live streams.** If a video is still live or has not started, the app waits and downloads the full recording when it ends. You can turn this off in Settings > Speed.
- **Continue after a restart.** Optionally, unfinished downloads continue by themselves when the app starts (Settings > Speed).
- **Automatic retries.** Network problems and YouTube rate limits are retried up to 3 times, with growing waits.
- **Disk guard.** Downloads pause before the disk fills up. You choose how much space to keep free.
- **Download hours.** Download only during set hours, such as cheap night-time data.
- **When finished.** Optionally put the computer to sleep or shut it down. You get 2 minutes to cancel, and the option resets after each use.
- **Notifications** when downloads finish, via the tray or menu-bar icon.
- **Part of a video.** Open a video's quality list and set "Only from … to …" to keep, for example, just the sermon. It works for video and audio, shows its progress, and every part is checked to its last second before it is marked as completed.
- **Even out the volume** of audio downloads, which helps with live-recorded sermons.
- **Proxy** support, plus a search box and filter in Downloads.
- **Skip short clips** when getting new videos from a channel (Library).

## No duplicates, and every channel keeps its own folder
- **Library**: Rit Downloader remembers every file you've downloaded, in any folder. Videos you already have are marked **Downloaded** with a green tick, and they're skipped automatically. They're never queued twice, even from the browser extension.
- **One folder per channel**: each channel's videos always go to that channel's folder. The folder stays the same even if you change the download folder later. You can move a channel's folder in **Library > Change folder**.
- **New videos only**: open a channel and click **Download new (N)**, or click **Check for new** in the **Library** tab. Turn on **Keep up to date** and new sermons download automatically into the channel's folder (every 6, 12 or 24 hours).
- **Existing downloads are recognised**: on first start, the app reads earlier skip lists and your download history, then scans your download folders. Use **Rescan folders** or **Add a folder** in Library for other locations.
- **Duplicate report**: if two copies of the same video exist, Library lists them with **Show in folder**. Nothing is ever deleted for you.
- **Want it again?** Click a video's ✓ button twice to download it again. In Library, "If I delete a downloaded file" decides whether deleted files come back.

## Languages and sign-in
- **13 languages**: English, Français, Español, Português, Deutsch, Bahasa Indonesia, Русский, Kiswahili, Hausa, Yorùbá, العربية (right-to-left), 中文 and हिन्दी. The app follows your computer's language, and you can change it with the selector in the top bar or on the sign-in screen.
- **App lock**: on first launch you create a username and password for this computer. You can choose "Keep me signed in", lock the app with the padlock button, set auto-lock after a period of inactivity, or turn the password off in **Settings > Account and security**. Downloads keep running while the app is locked.
- Forgot your password? Quit the app and delete `auth.json` in the app's data folder: `%LOCALAPPDATA%\RitDownloader` on Windows, `~/Library/Application Support/RitDownloader` on a Mac. Your downloads and settings are kept.
- To add or fix a translation, edit `app/static/i18n/<code>.json` (English text maps to the translation), then run `python packaging/i18n_keys.py` to check coverage.

## Start
Double-click **Rit Downloader** on the Desktop or in the Start menu. You can also run `Rit Downloader.bat`.
The app opens in its own window. Downloads keep running if you close the window. To stop everything, go to **Settings > Quit app**.

## Download all of a preacher's sermons
1. **Browse > Channels & people**, then type the name and click **Search**.
2. On the right channel, click **Load all videos**. This loads the channel's videos and its live-stream services.
3. Optional: filter by words in the title or by length (for example *Over 1 hour*), and sort by *Newest first*.
4. Choose **Video** (Best / 4K / 1080p / 720p / ..., MP4 / MKV / WebM / MOV / AVI) or **Audio** (MP3 / M4A / Opus / OGG / FLAC / WAV, Best to 64 kbps).
5. Click **Download all shown**, or select items (Shift+click selects a range) and click **Download selected**.

Run the same channel again later. Files you already downloaded are skipped automatically, so you get only the new ones.
To pick an exact stream, click the slider icon on any video to see every quality it offers.

## Other sites
- Keyword search: YouTube, SoundCloud, Bilibili, Niconico.
- **Paste a link** works for about 1,800 sites: Facebook, Instagram, TikTok, X, Vimeo, Rumble, Twitch, Dailymotion and more. It accepts playlist and profile links as well as single videos.
- Private, members-only or age-restricted videos, and sites that need a login: sign in with your browser, then turn on **Settings > Sign-in > Use cookies from a browser**.

## Browser extension (optional)
In Chrome or Edge, open `chrome://extensions` (or `edge://extensions`), turn on **Developer mode**, click **Load unpacked**, and choose the `extension` folder.
You then get a toolbar button and right-click options: *Open in Rit Downloader*, *Download video* and *Download audio (MP3)*. The app must be running.

## Maintenance
- If downloads start failing, go to **Settings > Update**. Sites change often and the engine (yt-dlp) needs to keep up.
- **Install.bat** repairs or reinstalls everything, including ffmpeg and the desktop shortcut.
- By default, files are saved to `F:\Rit Downloads`, on the drive with the most free space. You can change this in Settings.

## Files
- `app/engine.py`: search, listing, download queue (yt-dlp)
- `app/server.py`: local server, available only at http://127.0.0.1:8765
- `app/static/`: the user interface
- `bin/`: ffmpeg
- `data/`: settings and the download queue
- `extension/`: browser extension

Please download only content you have the right to keep, such as freely shared sermons or your own uploads, and respect each site's terms.
