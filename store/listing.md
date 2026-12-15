# Microsoft Store listing

Everything here is ready to paste into Partner Center. The limits in brackets are
Partner Center's.

## Product name

TS-Converter (reserved; Store ID 9P46DT0NLVWV). The package's display name must stay the
same (`packaging/AppxManifest.xml`). Store rules don't allow extra words such as "Free" in
the name.

## Category

Photo & video

## Short description [best under 270 characters]

Convert TV recordings and other videos to MP4 in seconds, right on your PC: no upload, no size limit, no ads, no subscription. Convert whole folders at once, use your graphics card, or extract just the audio.

## Description

Convert TV recordings and other videos to MP4 in seconds. Free, with no ads, no subscription and no upload.

TS to MP4 Converter is made for big files and big batches. Drop in a whole folder of recordings and it converts them all, several at a time, while you do something else.

Fast mode copies the video instead of re-encoding it: 100 to 500 times faster than playback, with nothing lost. Auto mode re-encodes the files that can't be copied, so broken recordings still convert, including .ts files with junk at the start. When it has to re-encode, it uses your NVIDIA, Intel or AMD graphics card.

Keep only the audio you want, such as one language of a TV recording, or extract the sound to MP3, M4A, WAV, FLAC or Opus. It also converts to MKV, MOV and WebM, and reads .ts, .m2ts, .mts, .mkv, .mp4, .mov, .avi, .flv, .webm, .wmv, .m4v, .mpg and .mpeg files.

Everything happens on your PC: your videos are never uploaded, and there's no file size limit.

Open source (MIT): https://github.com/tanumay-deb/TS-MP4-converter

## Product features [up to 20, 200 characters each; Partner Center adds the bullets]

Fast mode copies the video instead of re-encoding it: 100–500× realtime, nothing lost
Auto mode re-encodes when a copy fails, so broken recordings still convert
Handles .ts files with junk at the start of the file
GPU acceleration (NVIDIA NVENC, Intel Quick Sync, AMD AMF), detected automatically
Drop in files or whole folders, and convert up to 8 files at once
Sort the list, drag files, or move them to the front, even while converting
See the time left for the whole batch
Keep only the audio tracks you want, e.g. one language of a TV recording
Outputs MP4, MKV, MOV or WebM, or audio only: MP3, M4A, WAV, FLAC, Opus
Pause, resume or cancel any time, and retry failed files in one click
Every finished file is checked, so broken outputs are flagged
Warns before starting when the converted files may not fit on the drive
Sleep or shut down the PC when the batch is done
Thumbnails, previews and a thumbnail gallery of your files
Conversion history and statistics
Light and dark theme
Works offline: nothing is uploaded, and there's no size limit
Open source (MIT), with no ads and no subscription

## Search terms [7 at most, 40 characters each, 21 different words in total; no price words like "free"]

ts to mp4
convert ts
video converter
mkv to mp4
m2ts converter
tv recording
extract audio

## Screenshots [PNG, 1366 × 768 or larger] and captions [200 characters each]

1. `screenshots/1-converting.png`: Convert a whole batch at once, and see the time left for all of it.
2. `screenshots/2-audio-tracks.png`: Keep only the audio tracks you want, like one language of a TV recording.
3. `screenshots/3-whats-new.png`: See what changed after every update.

## Store logo

`logo-300x300.png` (1:1 app tile icon).

## Privacy policy URL

https://github.com/tanumay-deb/TS-MP4-converter/blob/main/PRIVACY.md

## Website and support

Website: https://github.com/tanumay-deb/TS-MP4-converter
Support: https://github.com/tanumay-deb/TS-MP4-converter/issues

## Copyright and trademark info

Copyright (c) 2026 Deb

## Additional license terms

This app is licensed under the MIT License: https://github.com/tanumay-deb/TS-MP4-converter/blob/main/LICENSE. It includes ffmpeg and ffprobe, which are licensed under the GPL v3; their source code is available from https://www.gyan.dev/ffmpeg/builds/.

## Restricted capability: runFullTrust (why the app needs it) [500 characters]

TS-Converter is a desktop (Win32) app packaged as MSIX, so it needs full trust to run like any desktop app. It starts the bundled ffmpeg and ffprobe programs (included in the package) to convert and check the video files the user picks, reads them from any folder, and saves the results next to them or in a folder the user chooses. If the user turns it on, it can sleep or shut down the PC when a batch finishes. It uses no elevation, drivers or services.

## Age rating

Fill in the questionnaire: no violence, no communication between users, no sharing of personal information or location, no purchases and no ads. It should come out as suitable for everyone.

## Notes for certification (Supplemental info → Additional Testing Information)

No account or sign-in is needed. To test: start the app, drag any video file (for example an .mp4 or .ts) into the window and click Start. The converted file appears next to the original.
