# All-In-One Snapchat Downloader

A free desktop app for Windows, macOS, and Linux that turns your Snapchat data export into an organized photo and video library. It restores the original dates and locations, puts captions and stickers back on, and sorts everything into folders. It works for both Memories and media saved in chats.

![The app's first step, where you choose Memories or Chat media](images/wizard_step1_task.png)

> [!WARNING]
> **Experimental software: keep your original Snapchat export.**
>
> This is a free hobby project, and most of its code was written with AI assistance. It is tested against real exports, but it is not a verified archival tool, and Snapchat's export format keeps changing in ways that turn up new edge cases. **Do not delete your original `mydata~*.zip` files (or downloaded originals) after running it.** Keep them as your master copy so you can always re-process or recover anything this tool gets wrong.
>
> Some files are re-encoded along the way. See [What happens to your files](#what-happens-to-your-files).

**Contents**

- [Quick start](#quick-start)
- [What it does](#what-it-does)
- [Support](#support)
- [Get your Snapchat export](#get-your-snapchat-export)
- [If Windows or macOS blocks the app](#if-windows-or-macos-blocks-the-app)
- [Use the app](#use-the-app)
- [Memories](#memories)
- [Chat media](#chat-media)
- [What happens to your files](#what-happens-to-your-files)
- [FFmpeg](#ffmpeg)
- [Platform notes](#platform-notes): [macOS](#macos), [Linux](#linux)
- [Troubleshooting and FAQ](#troubleshooting-and-faq)
- [Development](#development)

## Quick start

Prefer video? Watch the [YouTube tutorial](https://www.youtube.com/watch?v=O32IF1Qxg2E).

1. **[Request your data from Snapchat](#get-your-snapchat-export)** and save every ZIP into one folder. Don't unzip them.
2. **Download the app** from the [latest release](https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader/releases/latest):

   | Your computer | File |
   |---|---|
   | Windows | `AllInOneSnapchatDownloader-Setup.exe` |
   | Mac with Apple Silicon (M1 or later) | `AllInOneSnapchatDownloader-macos-arm64.zip` |
   | Mac with Intel | `AllInOneSnapchatDownloader-macos-intel.zip` |
   | Linux (x86-64) | `AllInOneSnapchatDownloader-linux.tar.gz` |

   The macOS and Linux builds are in alpha and need testers. Windows or macOS may [block the app the first time you open it](#if-windows-or-macos-blocks-the-app).
3. **Open the app.** On Windows, run the setup file first; it doesn't need administrator rights. Everything the app needs is included.
4. **Follow the four steps**: choose a task, select your folder of ZIPs, choose where to save, and start.

## What it does

- **Reads Snapchat's ZIPs directly.** Select the folder of `mydata~*.zip` files and the app unzips and processes them all.
- **Restores dates and locations.** Capture dates and GPS coordinates are written into each photo and video, and file timestamps are set to match.
- **Merges captions and stickers** back onto photos and videos, including animated stickers.
- **Rejoins split videos.** Older recordings that Snapchat saved as a run of 10-second clips are joined into one new video. The original clips are kept.
- **Organizes the results.** Memories are sorted by year, month, and day. Chat media is sorted by conversation.
- **Keeps quality where it can.** Most photos and videos are not re-encoded.
- **Runs on your computer.** Your media is never uploaded anywhere.

## Support

If this tool helped you save your memories, consider supporting the project. It helps keep it maintained and free for everyone.

<table>
  <tr>
    <td align="center">
      <a href="https://venmo.com/u/ethan-c"><img src="images/venmo_qr.png" alt="Venmo QR code for @ethan-c" width="180"></a><br>
      <b>Venmo</b><br>
      <a href="https://venmo.com/u/ethan-c">@ethan-c</a>
    </td>
    <td align="center">
      <a href="https://cash.app/$ECollins19"><img src="images/cashapp_qr.png" alt="Cash App QR code for $ECollins19" width="180"></a><br>
      <b>Cash App</b><br>
      <a href="https://cash.app/$ECollins19">$ECollins19</a>
    </td>
  </tr>
</table>

Or [Buy Me a Coffee](https://buymeacoffee.com/ethancollins).

## Get your Snapchat export

1. Go to [accounts.snapchat.com](https://accounts.snapchat.com) → **My Data**. In the Snapchat mobile app, it's under your **profile icon** → **Settings** → **Privacy Controls** → **My Data**.
2. Under **Select data to include**, turn on what you need:

   | Toggle | For Memories | For chat media |
   |---|---|---|
   | **Export your Memories** | Required | |
   | **Export JSON Files** | Required | Needed for exact times and senders |
   | **Chat History** | | Needed for exact times and senders |
   | **Export Chat Media** | | Required |
   | **Export Shared Stories** | | Recommended; includes media shared through stories |

   You can leave the other toggles off. This example has both Memories and chat media selected, plus a few extras:

   ![Snapchat's data selection screen](images/options_to_select_for_export.png)

3. Choose a date range:

   ![Snapchat's date range selection](images/Date_range.png)

4. Tap **Submit Request**:

   ![Snapchat's submit button](images/download_export_button.png)

5. Wait for Snapchat's email, usually 24–48 hours.
6. Download **every** ZIP into one folder. Large exports are split into several `mydata~*.zip` files:

   ![Several export ZIPs listed on Snapchat's download page](images/snapchat%20export%20multiple%20zips.png)
   ![The export ZIPs saved together in one folder](images/zip_files_in_one_dir.png)

> [!NOTE]
> - Any download links inside the export expire after about 7 days, so download and process it promptly.
> - **My Eyes Only memories aren't included.** You need to [save those manually](#are-my-eyes-only-memories-included).

**Check your free disk space.** The app unzips your export into an `extracted/` folder next to the ZIPs, then writes the finished files to your save folder. Allow room for about two more copies of your export. You can delete `extracted/` when you're done, as long as you keep the ZIPs.

## If Windows or macOS blocks the app

The app isn't signed with a paid developer certificate, so your computer may refuse to open it (or its setup file) the first time. Before you allow it, make sure you downloaded it from this project's [releases page](https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader/releases/latest).

### Windows: "Windows protected your PC"

1. Click **More info**.
2. Click **Run anyway**.

If there's no **Run anyway** button, right-click the setup file → **Properties**, tick **Unblock** at the bottom of the **General** tab, click **OK**, and open it again.

If your browser blocks the download, open its downloads list and choose to keep the file.

### macOS: the app can't be opened or verified

You only need to do this once for each version you download:

1. Unzip the download and double-click the app. When macOS blocks it, close the message with **Done** or **Cancel**. Don't move the app to the Trash.
2. Open **Apple menu → System Settings → Privacy & Security**.
3. Scroll down to **Security**. Next to the message about `AllInOneSnapchatDownloader`, click **Open Anyway**.
4. Enter your password or use Touch ID if asked, then confirm with **Open Anyway** or **Open**.

**Open Anyway** only appears for about an hour after you try to open the app. If it's missing, double-click the app again and go back to the settings page.

This allows only this app, so you don't need to turn off your Mac's security for everything else. On macOS 14 and earlier, you can also right-click the app and choose **Open** twice. Apple removed that shortcut in macOS 15.

**Still blocked, or macOS says the app is damaged?** Download it again from the releases page first. If that doesn't help, open **Terminal** and remove the download flag that macOS adds, using the app's actual location:

```bash
xattr -dr com.apple.quarantine ~/Downloads/AllInOneSnapchatDownloader.app
```

This skips macOS's security check for the app, so only use it on a copy you downloaded from this project. If you see "This application is not supported on this Mac" instead, you have the [wrong build for your chip](#macos).

See also [Apple's guide to opening apps safely](https://support.apple.com/en-us/102445).

## Use the app

### 1. Task

Choose **Memories** or **Chat media**.

### 2. Source

Select the folder containing your `mydata~*.zip` files. For Memories, the app confirms how many it found and which years they cover.

![The Source step with a folder of export ZIPs selected](images/wizard_step2_source.png)

### 3. Options

Choose where to save the finished files and what to do with captions and stickers. Files go to a `Snapchat Memories` folder in your Pictures unless you change it. If OneDrive manages your Pictures folder, the default is your user folder instead, so your library isn't uploaded.

- **With overlay only** (default): merges captions and stickers onto your media
- **Original only**: saves the photo or video without them
- **Both versions**: saves one of each

![The Options step](images/wizard_step3_options.png)

The defaults under **Advanced options** suit most people:

| Option | Default | What it does |
|---|---|---|
| Skip already-processed files in the output folder | Off | Leaves finished files alone when you run again. Turn it on to [resume a stopped run](#stopping-and-resuming) |
| Join videos Snapchat split into 10-second clips | On | Saves the joined video as `..._joined` beside the original clips. Only for **Process your export files** |
| Sort into a folder per conversation / group chat | On | Chat media only |
| Use GPS coordinates to determine local timezone | On | Names and dates each memory in the local time of where it was taken. Without GPS, it uses your computer's time zone |
| Convert HEVC/H.265 videos to H.264 | On | Makes them play in more apps, with some quality loss |
| Make videos compatible with iCloud.com uploads | Off | Turn it on if the iCloud website rejects your videos with "file type not supported". Affected videos are re-encoded |

**Download from Snapchat** has a few options of its own: number of retries, concurrent downloads, **Skip existing files**, and re-converting existing videos.

### 4. Run

Review the summary and start. If the drive looks too full, the app warns you first. The log shows what happens to each file, and **Open save folder** takes you to the results.

![The Run step, ready to start](images/wizard_step4_run.png)

ZIPs are extracted first, then each file is processed:

![ZIPs being extracted](images/wizard_step4_extracting.png)
![Memories being processed](images/wizard_step4_processing.png)

### Stopping and resuming

Click **Stop** at any time. To continue, turn on **Skip already-processed files in the output folder** (or **Skip existing files** if you're downloading from Snapchat), then run the same task again with the same folders. Extraction always picks up where it left off, but without the skip option every file is processed again.

Split videos are joined at the end of a run, and only from clips processed in that run. If you resumed a stopped run and some recordings weren't joined, run again into a new, empty save folder.

## Memories

### Which method to choose

| Method | What it does | When to use it |
|---|---|---|
| **Process your export files** (recommended) | Uses the photos and videos inside your export | Almost always |
| **Download from Snapchat** | Fetches each memory using the links in `memories_history.json` | Only if your export has links but not the media itself |

Many exports contain no download links at all. If you select a `memories_history.json` without links, the app switches to **Process your export files** for you.

### Where files are saved

Memories go into Year / Month / Day folders and are named by the date and time they were taken:

```
2024/01 - January/2024-01-15/20240115_143022_17.jpg
```

The number at the end keeps names unique. Files fetched with **Download from Snapchat** normally don't have it.

### Using an export you already unzipped

Select any one of these on the Source step:

- A `memories/` folder
- The export folder that contains it
- A parent folder holding several exports, which are all processed in one run:

  ```
  snapchat/               ← select this
  ├── mydata~AAA123/
  │   └── memories/
  └── mydata~BBB456/
      └── memories/
  ```

Folder names and extra folder levels don't matter, so `memories 2` or a folder inside another folder is found too. If far fewer files are found than your export lists, the app warns you before it starts.

The app looks for `memories_history.json` automatically. If it can't find the file, it asks you to select it.

### How files are matched to dates and locations

The app pairs each file with its entry in `memories_history.json`, trying these in order:

1. **Memory ID** in the filename.
2. **Capture time**, compared with the file's timestamp.
3. **Same day**: if a day has as many files as entries, they're paired in order. If it has only one entry, that entry is used.

Files with no match are still processed using the date in their filename, but without an exact time or location.

## Chat media

Snapchat exports chat photos and videos with scrambled names and captions stored as separate images. This task puts them back together.

Make sure your export includes the [chat media toggles](#get-your-snapchat-export):

![The four toggles to turn on for a chat media export](images/toggles_for_chat_media_export.png)

On the **Task** step, choose **Chat media**, then select your folder of ZIPs. You can also select an already-extracted export folder or its `chat_media/` folder.

**Dates and times.** Files are matched to your chat and snap history, typically 98% or more of them. The rest use the video's embedded date, then the file's time in the export, then noon on the date in the filename. Chat media has no GPS data, so times use your computer's time zone.

**Folders.** Each conversation gets a folder named after the group or the other person's username. A snap sent to several conversations is copied into each one. Files that match no conversation go to `Unsorted/`. If your export has no `json/` folder, everything is saved to one folder.

**Captions.** When several snaps share a date, the app uses Snapchat's thumbnails to check which caption belongs to which snap. Captions it can't place confidently go to `unmatched_overlays/` rather than onto the wrong photo.

**Skipped files.** Some exports contain a few unreadable files, which are likely encrypted. They're listed in the log and skipped.

## What happens to your files

The app writes new copies and doesn't change the originals in your export. The copies are handled like this:

| File | What happens | Re-encoded? |
|---|---|---|
| JPEG photos | Date, time zone, and GPS are added. The image data is untouched | No |
| H.264 videos | Metadata is added. The video and audio streams are copied unchanged | Only with the iCloud option on |
| HEVC and other videos | Converted to H.264 | Yes. For HEVC, you can turn this off |
| Photos and videos with a merged caption or sticker | The overlay is drawn onto the media | Yes, once. Choose **Both versions** to also keep a copy without the overlay |
| Photos with an animated sticker | Saved as a looping video | Yes |

Some files can't be handled normally:

- **First-generation Spectacles overlays** can't be merged. The video is kept without its overlay, which is copied to `unsupported_overlays/`.
- **Videos that fail to convert** may be copied to a `failed_conversions/` folder.

Found a file that doesn't match your original? Please [open an issue](https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader/issues).

## FFmpeg

The app uses [FFmpeg](https://ffmpeg.org/), a free video tool, to merge captions onto videos, use animated stickers, and join split videos. It is included in every download, so there is nothing to install.

FFmpeg is a separate program under the GPL. Its licence and build details are in the app's `ffmpeg` folder. The builds come from [ffmpeg-static](https://github.com/eugeneware/ffmpeg-static).

## Platform notes

### macOS

- **Choose the build that matches your chip.** The wrong one says "This application is not supported on this Mac." Check under **Apple menu → About This Mac**.

### Linux

Extract the download and run it:

```bash
tar -xzf AllInOneSnapchatDownloader-linux.tar.gz
./AllInOneSnapchatDownloader/AllInOneSnapchatDownloader
```

**Supported Linux versions.** The app needs the same glibc version as the system it was built on, or newer. On an older system it fails with an error like `version 'GLIBC_2.42' not found`. Check yours with `ldd --version`.

| Release | Built on | Needs glibc | Runs on (examples) |
|---|---|---|---|
| v10.0.23 and later | Ubuntu 24.04 | 2.39 or newer | Ubuntu 24.04 LTS and newer, Debian 13, Fedora 40 and newer |
| v10.0.19 – v10.0.22 | Ubuntu 26.04 | 2.42 or newer | Ubuntu 25.10 and newer, Fedora 43 and newer |

On an older system such as Ubuntu 22.04, [run from source](#run-from-source) instead.

## Troubleshooting and FAQ

If something goes wrong, **Open log** on the Run step has the details. The log can contain file paths, usernames, and locations, so check it before attaching it to a [GitHub issue](https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader/issues).

### Getting your export

**Snapchat says "Security Restriction, try again after 72 hours".**
That's Snapchat's own limit on data requests. Wait and request again.

**How long do I have to process my export?**
The links inside it last about 7 days. Once you've downloaded ZIPs that include your media, you can process them at any time.

**Do I need to unzip anything first?**
No. Select the folder with the ZIPs in it.

#### Are My Eyes Only memories included?

No. Snapchat's data export doesn't support My Eyes Only, so this app can't process those memories. You'll need to save them manually: open **My Eyes Only** in the Snapchat app, enter your passcode, and save the photos and videos to your phone. Do this before you delete anything from Snapchat or close your account.

### Running the app

**Windows or Chrome says the download is dangerous. Is it safe?**
Unsigned apps packaged this way are often flagged by mistake. See [how to open it](#if-windows-or-macos-blocks-the-app). If you'd rather not run the download, you can [run it from source](#run-from-source) or [build it yourself](#build-the-app).

**It says there are no download links, or skips every file with "no download URL found".**
Your export has no links, or they've expired. Choose **Process your export files** on the Source step. If your ZIPs don't contain the media either, request a new export with **Export your Memories** turned on.

**It can't find my memories.**
Make sure you selected the folder containing the ZIPs, and that every ZIP from Snapchat is in it.

**It stopped partway through a large export.**
[Resume the run](#stopping-and-resuming). Very large exports, with tens of thousands of memories, can take several runs.

**Does it work on a phone or tablet?**
No, only on Windows, macOS, and Linux computers. You can copy the finished files to your phone afterward.

### Results

**A few files are off by a minute or two.**
When several memories were captured within seconds of each other, one can be matched to its neighbor's time. The date is still right.

**Some older memories won't open.**
Snapchat sometimes exports these in an old or encrypted format that the app can't decode. My Eyes Only memories [have to be saved manually](#are-my-eyes-only-memories-included).

**Will it find duplicates in my existing photo library?**
No. The skip options only check the app's own save folder.

**How do I uninstall the app?**
On Windows, use **Settings → Apps → Installed apps**. On macOS and Linux, delete the app. Your finished files stay where they are.

**I can't use the Windows installer. Is there another way?**
Yes. Download `AllInOneSnapchatDownloader-windows-portable.zip` from the same page, right-click it → **Extract All**, and open `AllInOneSnapchatDownloader.exe` in the extracted folder.

**Is my data sent anywhere?**
No. All processing happens on your computer. The app only goes online to fetch memories from Snapchat, if you choose that method.

## Development

### Run from source

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs the right Python version and all dependencies for you.

```bash
git clone https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader.git
cd All-In-One-Snapchat-Downloader
uv run download_snapchat_memories_gui.py
```

If FFmpeg isn't installed, the app offers to download it.

### Run the tests

```bash
uv run pytest
```

The tests use the FFmpeg version that ships in the app if you've run `uv run installer/build.py --fetch-ffmpeg`, and the one on your computer otherwise.

### Build the app

```bash
uv run installer/build.py
```

This downloads the pinned FFmpeg, builds the app, runs the finished app's self-test, and packages it into `dist/`. App contents are defined in `AllInOneSnapchatDownloader.spec`. On Windows, the setup file also needs [Inno Setup](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`); without it you only get the portable ZIP.

Build on the operating system you're targeting. A Linux build runs only on systems with the same glibc version or newer.

Pushing a version tag (`v*`) makes [GitHub Actions](.github/workflows/build.yml) build all the downloads and attach them to the release.

### Contributing

Bug reports, feature ideas, and pull requests are welcome. Start with a [GitHub issue](https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader/issues).

The bundled FFmpeg, the Windows installer, and the automated build come from [runarmod's fork](https://github.com/runarmod/All-In-One-Snapchat-Downloader).

This project is a rewrite of the original [Snapchat Memories Downloader GUI](https://github.com/ethanwheatthin/Snapchat_Memories_Downloader_GUI), which is now archived.

## License and disclaimer

This project is licensed under the [MIT License](LICENSE). You may use, change, and share it, as long as you keep the copyright and license notice. The bundled FFmpeg is a separate program with [its own license](#ffmpeg).

The app comes with no warranty. Use it responsibly and in accordance with Snapchat's Terms of Service.

It is not affiliated with, endorsed by, or connected to Snap Inc. or Snapchat. It is an independent tool that helps people work with their own data from Snapchat's official export.
