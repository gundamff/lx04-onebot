# Fix: realtime listening never clearly ends + stop button ineffective + visible listening state

## Context
Repo: D:\gits\lx04-onebot-src (currently at b064fc8)
Do NOT print secrets/API keys. Keep Jev default-off. Do NOT change HOME launcher (keep com.xiaomi.micolauncher). Do NOT uninstall Nabu. Call UI stays PhoneBox orb/pet (no opaque blue overlay). Do not expand scope to unrelated appearance/config.

## Real-device evidence (2026-12-13 17:26–17:30 HKT, bridge log bridge-b064fc8-aivs-20261213-172630.out.log)
User real wake epoch=45 at 17:27:36 → laoai-dsh-pet → device_native_duplex armed.
Conversation was fluent per user.
Session stayed `orb=listening` until `realtime stall watchdog: no activity 120s orb=listening` at 17:30:42, then hangup_to_standby.
**No user_stop / stop_btn / /api/orb/stop / bridge turn stopped appeared in the bridge log.**
Stop on screen did not end the call. Mic/session kept going until 120s stall.

## Root cause (confirmed by code + logs)
1. **Stop button path incomplete for device_native_duplex**
   - UI `stopTurn` POSTs `/api/orb/stop` → `Runtime.stop_active_turn()`.
   - That sets host orb idle and may interrupt host `_realtime_session` / TTS, but **does not stop on-device Doubao duplex** (`DoubaoSeeduplexNativeSession` / `WakeSpeechHelper.stopRealtimeNativeDuplex`) and **does not call** `scripts/device_wake_bridge.py:stop_active_turn_on_bridge()` which is the path that actually stops native duplex + mic uplink + session monitor.
   - So during Path B realtime duplex, tapping 停止 leaves device still recording; bridge keeps treating session as active until stall watchdog (120s when listening).

2. **Listening end judgment too weak / unclear**
   - Device has idle_timeout default 45s, but bridge stall is 120s listening / 300s busy; UI stayed on listening with no clear “when does listening stop” signal after a turn.
   - User cannot tell whether the device is still capturing.

3. **Listening must be a visible state on BOTH pet and orb**
   - Existing `listening` state/styles exist but were not obvious enough during realtime duplex; need a clear always-visible listening indicator on desk-pet page and expression-orb page (status text + visual cue). Do not redesign unrelated chrome; only make listening unmistakable.

## Required fixes
1. **Screen Stop must end listening + call**
   - `POST /api/orb/stop` (and double-tap / Shell.requestStopTurn) during active device_native_duplex / bridge realtime handoff must:
     - stop on-device duplex + mic uplink
     - stop host realtime session if any
     - end bridge realtime monitor / hangup_to_standby (or equivalent clean standby)
     - set orb/pet to non-listening idle/standby and push PhoneBox
   - Prefer wiring host stop → existing `stop_active_turn_on_bridge` / speaker HTTP stopNativeDuplex / documented bridge stop hook. Add a small host↔bridge hook if missing. Log reason=`stop_btn` / `user_stop` clearly.
   - Ensure PhoneBox-served pages (relative `/api/orb/stop` or BASE) actually hit the host that can stop the session (fix proxy/base if stop never reaches runtime).

2. **Optimize when listening is considered stopped**
   - After assistant reply finishes (or clear end-of-user-utterance / idle), transition out of “正在听/聆听中” into a distinct non-listening call state or end call per product-appropriate rules—do not leave UI stuck on listening until 120s stall.
   - Align device idle timeout, bridge stall, and UI state so user can predict when capture ends.
   - Keep continuous multi-turn realtime possible, but each listen phase must have clear start/stop.

3. **Visible listening state on desk-pet AND expression orb**
   - While mic/capture is active for the user turn, both pages must show an unmistakable listening state (label + visual: existing green listening accents / pet listening clip / pulse are fine—strengthen if needed so it is obvious at a glance).
   - When listening stops, the indicator must clear immediately.

## Constraints
- Prefer minimal, targeted changes; add/adjust tests for stop during native duplex and listening state visibility.
- Do not force-push. Do not commit secrets.
- After code changes: run relevant pytest; fix failures you introduced.
- Use `--dangerously-skip-permissions` is already authorized for this agy invocation by the user standing rule.

## Deliverable in your final reply
- What you changed (files + behavior)
- Test results
- Whether commit was made (hash) — only commit if tests you care about pass; push to origin main/current branch if that is the repo workflow (no force)
- Anything left unverified on device
