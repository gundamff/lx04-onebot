# Path B single-channel (Goldloli-style) — 2026-12-05

## What changed
- **Device LocalAudioGate** (`service call audio 7`) mutes on orb / ACTION_AUDIO_MUTE inside the APK — no host dumpsys wait.
- Host bridge still `acquire_fast` as backup, but kicks device mute first on arb WON and ASR final.
- Chat starts immediately after mute kickoff; ScrollText dismiss is rate-limited (3s) and async.
- Reply still uses **STREAM_ALARM** MediaPlayer while mute holds stock Speak (Mina/MiTTS not wired — no Mi credentials). Single playback intent: stock silent, our ALARM audible.
- Dedup window 45s so late mico_speech after slow OneBot does not double-chat.

## Not in this build
- Mode-3 realtime
- Nabu / HOME change
- Xiaomi Mina official TTS (needs account); left as future if credentials appear

## Expect on next「讲个笑话」
- Hear: our joke via STREAM_ALARM (one voice)
- Should NOT hear: stock XiaoAI speaking first / overlapping
- Log: `device LocalAudioGate mute requested`, `Lx04AudioGate: muted`, `single_channel: device_mute+STREAM_ALARM`
