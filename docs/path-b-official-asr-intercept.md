# Path B: Official ASR Intercept + LaoAi Orb (`LX04_ASR_MODE=official_intercept`)

> **Design**: Reversible hybrid inspired by `Goldloli/xiaoai-deepseek-lx04` without cloning its on-device Go/Magisk stack.
> Runs on the host PC (X1) inside `scripts/device_wake_bridge.py`, keeps **MicoLauncher as HOME**, and **never installs Nabu**.

---

## 1. Feature Switch (`LX04_ASR_MODE`)

| Mode | Default? | How ASR works | WakeSpeechHelper AudioRecord |
| :--- | :---: | :--- | :--- |
| `audiorecord` (Path A) | **Yes** | `WakeSpeechHelper` records via `AudioRecord` -> `POST /api/asr/chat` | Enabled |
| `official_intercept` (Path B) | No | Official cloud ASR (`persist.mi.aivs.ip` cleared) -> host bridge intercepts logcat final text -> `POST /api/chat` -> device TTS | **Skipped** (`--es asr_mode official_intercept --ez skip_wake_speech true`) |

---

## 2. Step 0: Probe Your SP5.5 Box First (Reversible)

Before enabling Path B persistently, run the reversible probe on the host connected to LX04:

```powershell
python scripts/probe_sp55_official_asr.py --duration 35 --probe-audio-mute
```

What the probe does:
1. Snapshots `persist.mi.aivs.ip`, `micolauncher` AppOps (`PLAY_AUDIO`, `SYSTEM_ALERT_WINDOW`), and `HOME`.
2. Optionally probes Android 8.1 `IAudioService` mute/unmute (verifying stream volume & mic mute stay unchanged).
3. Temporarily clears `persist.mi.aivs.ip`, restarts `MicoLauncher`, and listens to `logcat` for:
   - `MDSPPECH ... WAKEUP_NORMAL`
   - `MICO.cap` -> `SpeechRecognizer.RecognizeResult` with `is_final=true`
   - `MICO.speech` -> `MSG_ASR_FINAL_RESULT`
   - `MICO.cap` -> `SpeechSynthesizer.Speak`
4. Always restores the previous `persist.mi.aivs.ip` in `finally` (unless `--keep-cleared` is passed).
5. If tags are absent on SP5.5, outputs `verdict: "MICO_ASR_TAGS_ABSENT"` plus any other observed `MICO.*` tags for inspection.

---

## 3. Enable / Run / Disable Path B

### Enable Path B on LX04 (reversible to Mode 2 takeover)
```powershell
.\scripts\mode2-path-b-enable.ps1 -Serial <device-serial>
```

### Start Host Wake Bridge in Path B Mode
```powershell
$env:LX04_ASR_MODE = "official_intercept"
python scripts/device_wake_bridge.py --asr-mode official_intercept
```

### Disable Path B (revert to Mode 2 takeover `aivs=127.0.0.1` / Path A)
```powershell
.\scripts\mode2-path-b-disable.ps1 -Serial <device-serial>
$env:LX04_ASR_MODE = "audiorecord"
```

### Full Rollback to Stock XiaoAI (Mode 1)
```powershell
.\scripts\mode1-restore.ps1 -Serial <device-serial>
```

---

## 4. Android 8.1 `IAudioService` Playback Mute Suppression (`scripts/lx04_audio_mute.py`)

Safety invariants:
- **Never** sets any stream volume to `0`.
- **Never** calls `setMicrophoneMute`.
- **Always** snapshots `dumpsys audio` before muting and only unmutes what this guard muted.
- **Always** arms a bounded watchdog timer (default `25s`, env `LX04_MUTE_WATCHDOG_SEC`) so playback cannot remain muted on errors.

AOSP Android 8.1 (API 27) `android.media.IAudioService` binder calls used by `AudioServiceMuteGuard`:

| Operation | Default TX | ADB Shell Command | Env Override |
| :--- | :---: | :--- | :--- |
| Query master mute | `6` | `adb shell service call audio 6` | `LX04_AUDIO_TX_IS_MASTER_MUTE` |
| Master mute / unmute | `7` | `adb shell service call audio 7 i32 <1\|0> i32 0 s16 com.android.shell i32 0` | `LX04_AUDIO_TX_SET_MASTER_MUTE` |
| `STREAM_MUSIC` mute (`ADJUST_MUTE=-100`) | `2` | `adb shell service call audio 2 i32 3 i32 -100 i32 0 s16 com.android.shell` | `LX04_AUDIO_TX_ADJUST_STREAM` |
| `STREAM_MUSIC` unmute (`ADJUST_UNMUTE=100`) | `2` | `adb shell service call audio 2 i32 3 i32 100 i32 0 s16 com.android.shell` | `LX04_AUDIO_TX_ADJUST_STREAM` |

Behavior (`LX04_AUDIO_MUTE_BACKEND=auto`):
1. Tries `setMasterMute(true)` (with optional `su -c` if `LX04_AUDIO_USE_SU=1`), verifying via `dumpsys audio`.
2. If non-root `shell` receives `SecurityException` or `dumpsys audio` shows `mMasterMute` unchanged, falls back to `adjustStreamVolume(STREAM_MUSIC=3, ADJUST_MUTE=-100)` (toggles mute flag only, preserving volume index).
3. By default (`LX04_MUTE_HOLD_MODE=until_our_tts`), playback mute is held from ASR final until right before our own device TTS (`ACTION_PLAY_TTS`) starts, while `com.xiaomi.micolauncher PLAY_AUDIO ignore` remains active to suppress stock playback; `tts_play completed` and the 25s watchdog also guarantee idempotent release.

---

## 5. Risks if `MICO.cap` / `MICO.speech` Tags Are Missing on SP5.5

1. **Tag drift or stripped debug logs on SP5.5 ("2.99.99 dev")**: Goldloli verified `MICO.cap` and `MICO.speech` on stock FW `2.42.118`. If SP5.5 compiles out or renames those tags, `probe_sp55_official_asr.py` will report `MICO_ASR_TAGS_ABSENT` and Path B will not receive final text until patterns are calibrated (or fall back to Path A / Path C).
2. **`PLAY_AUDIO=ignore` interaction with AIVS**: `PLAY_AUDIO` is playback-only, separate from `RECORD_AUDIO`, so ASR should still run. If a specific SP5.5 build aborts ASR when `PLAY_AUDIO=ignore`, test with `probe_sp55_official_asr.py --test-default-play-audio` and `mode2-path-b-enable.ps1 -AllowMicoPlayAudio` (relying on `IAudioService` mute guard).
3. **Stock conversation UI flash**: With `aivs` cleared, MicoLauncher may briefly try to raise its native conversation UI after ASR final. Path B counters this with `micolauncher SYSTEM_ALERT_WINDOW ignore`, immediate `ACTION_RETURN_TO_ORB` on wake + ASR final, a `+0.4s` orb foreground re-assert, and clean hangup back to PhoneBox standby after TTS finishes.
4. **Vendor AIDL transaction code shift**: If Xiaomi's Android 8.1 `IAudioService.aidl` shifted method indices, `lx04_audio_mute.py --probe` detects it safely via `dumpsys audio` without corrupting volume, and exact indices can be set via `LX04_AUDIO_TX_*`.

## SP5.5 silent-probe note (2026-12-05, Asia/Shanghai)

Self-test on a community LX04 (<device-serial>) with reversible aivs clear (~20s), **no human wake**:

- Verdict: `MICO_ASR_TAGS_ABSENT` for Goldloli finals:
  - `MICO.cap` `RecognizeResult` `is_final=true` — not observed
  - `MICO.speech` `MSG_ASR_FINAL_RESULT` — not observed
  - `MDSPPECH` `WAKEUP_NORMAL` — not observed (expected without wake)
- Many `MICO.*` tags **do** exist on this build (including `MICO.speech`, `mdspeech`). Tag surface is alive; exact Goldloli final lines still need a **live wake** capture.
- `IAudioService` `setMasterMute` probe: **verified** on device; volume/mic preserved; recommended backend `master_mute`.
- Always rollback with `scripts/mode2-path-b-disable.ps1` (restore `persist.mi.aivs.ip=127.0.0.1`). Do not leave the speaker in Path B after tests.
- Acoustic tinyplay coupling is **not** used here (prior hangs); any future attempt must be hard-timeout + killable.

