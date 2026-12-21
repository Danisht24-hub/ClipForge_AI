ClipForge AI v2.0.6 RC5 — PRIVATE BETA / DO NOT REDISTRIBUTE PUBLICLY

What it does
ClipForge uses local AI transcription and video editing to create short
vertical clips from video files you have permission to process. Account
passwords, media, workspaces and queues remain on your own device. The app
does not provide a hosted login account, online backup or cross-device sync.
This candidate only accepts local audiovisual input. Existing developer
installations and their remote-source workflows are separate from this beta.

Windows installation
1. Extract the provided source candidate ZIP into a new private folder, or run
   the unsigned ClipForge_Setup.exe built from that exact candidate.
2. Start Setup_ClipForge.cmd if it does not open automatically. If Python
   3.11 x64 with Tk or FFmpeg/ffprobe is missing, the prerequisite helper
   offers to install the missing dependency using Windows Package Manager.
   Review each prompt. If unavailable, install Python from python.org and
   FFmpeg from a trusted distribution listed at ffmpeg.org/download.html.
   Reopen the terminal after an installation so PATH is refreshed.
3. Setup installs the reviewed dependency versions into its own .venv,
   caches the free small Whisper model and runs local tests. Internet and
   disk space are needed for installation. No new paid service is required.
4. Open ClipForge.exe. Keep the application folder, not just the launcher.
5. Create a workspace with a 3–32 character name beginning with a lowercase
   letter, using lowercase letters, numbers, hyphens and underscores. Use
   a local password of at least 12 characters. The one-time code is displayed
   in the setup console. Keep that terminal open.
6. Select your workspace and sign in from its loopback browser page.
7. Add a test channel (use a channel you own). Review and acknowledge privacy
   controls. Open Creator Studio to import a local video. Confirm the rights
   prompt. No remote download or public upload is allowed by default.

Private YouTube test
Use a separate Google developer project and a disposable authorized channel
or test account. Never use another person's OAuth client or tokens. Connect
a valid Desktop OAuth client through the channel settings. Authorize only
the requested scopes, verify the connected channel ID and ensure private
visibility. Preview and approve one clip before explicitly resuming eligible
uploads. Check the result on YouTube Studio. Disconnect and check local
privacy/erasure controls. Do not use production channels for this test.

Local data and recovery
Workspaces and access tokens stay in OS-account-private local storage.
Keep at least 20 GiB free for processing. Do not copy working folders,
credentials, account files or tokens into release packages. Local account
isolation is not a security boundary against other software running as
the same OS user. Do not open dashboard ports to the network. Removing local
data does not delete remote videos or cancel confirmed remote schedules.
For local password recovery use the launcher and stop the workspace first.

Verification
Verify_ClipForge.cmd repeats disposable local login, session, channel, privacy
default, installation and encoding/decoding checks.
Verify_ClipForge_EndToEnd.cmd asks for a 20–180-second original video with
clear speech and runs the actual CPU Whisper and Creator Studio pipeline
inside a disposable workspace, with no uploads. Send the count-only JSON
result to the developer. On a worker failure a diagnostic log may be saved locally; do not share it without reviewing for private content. If normal highlight selection rejects the sample,
try a better speech sample, never weaken production quality checks.
The native installer self-test verifies extraction, not fresh-PC deployment.
No beta report alone certifies Google policy compliance.
