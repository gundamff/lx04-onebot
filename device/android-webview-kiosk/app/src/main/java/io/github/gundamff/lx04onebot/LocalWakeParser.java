package io.github.gundamff.lx04onebot;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Pure-Java logcat line classifier for on-device wake, arbitration, official alarm,
 * ScrollText, and official ASR final detection on LX04 / SP5.5.
 *
 * Zero Android imports so every pattern and multi-device / alarm guardrail can be
 * exercised directly on a desktop JVM.
 */
final class LocalWakeParser {
    enum EventType {
        NONE,
        OFFICIAL_ALARM,
        VPM_LOCAL_WAKE,
        ARBITRATION_WON,
        ARBITRATION_CANCEL,
        SCROLL_TEXT,
        ASR_FINAL
    }

    static final class ParsedEvent {
        static final ParsedEvent NONE = new ParsedEvent(EventType.NONE, "", "");

        final EventType type;
        final String logcatTs;
        final String detail;

        ParsedEvent(EventType type, String logcatTs, String detail) {
            this.type = type != null ? type : EventType.NONE;
            this.logcatTs = logcatTs != null ? logcatTs : "";
            this.detail = detail != null ? detail : "";
        }
    }

    private static final Pattern LOGCAT_TS_RE = Pattern.compile(
            "^(\\d{2}-\\d{2}\\s+\\d{2}:\\d{2}:\\d{2}\\.\\d{3})\\b"
    );

    // Exact parity with scripts/device_wake_bridge.py OFFICIAL_ALARM_DENY_RE & OFFICIAL_ALARM_RE.
    private static final Pattern OFFICIAL_ALARM_DENY_RE = Pattern.compile(
            "(?:\\b(?:"
                    + "storeAlerts?|saveAlerts?|loadAlerts?|getAlerts?|syncAlerts?|queryAlerts?|fetchAlerts?"
                    + "|updateAlerts?|deleteAlerts?|removeAlerts?|clearAlerts?|parseAlerts?|cacheAlerts?"
                    + "|refreshToken|accessToken|authToken|tokenRefresh"
                    + "|SetAlert|DeleteAlert|StopAlert"
                    + ")(?:\\b|(?=com\\.xiaomi\\.|Alerts\\$))"
                    + "|Alerts\\$StoreAlerts\\b)",
            Pattern.CASE_INSENSITIVE
    );

    private static final Pattern OFFICIAL_ALARM_RE = Pattern.compile(
            "(?:"
                    + "(?:Alarm|Timer|Reminder|CountDown)Boom(?:Activity)?"
                    + "|\\bAlarmRingActivity\\b"
                    + "|com\\.xiaomi\\.micolauncher/[^\\s}]*(?:Alarm|Timer|Reminder|Alert)[^\\s}]*Activity"
                    + "|\\bMICO\\.(?:alarm|reminder|alert)\\b.*?\\b(?:boom|alarmboom|ring|ringing|startalert|start_alert|play_?alarm|play_?ring|play_?bell|play\\s+(?:alarm|ring|bell|sound)|fire|firing|trigger|triggered|bell)\\b"
                    + "|\"namespace\"\\s*:\\s*\"Alerts\".*?\"name\"\\s*:\\s*\"(?:StartAlert|Ring|AlertRing)\""
                    + "|\\bAlerts\\.(?:StartAlert|Ring|AlertRing)\\b"
                    + "|com\\.xiaomi\\.micolauncher.*?USAGE_ALARM"
                    + "|USAGE_ALARM.*?com\\.xiaomi\\.micolauncher"
                    + ")",
            Pattern.CASE_INSENSITIVE
    );

    // Multi-device arbitration WINNER (MDSPPECH WAKEUP_NORMAL).
    private static final Pattern ARB_WON_RE = Pattern.compile(
            "from\\(1\\)\\s*=\\s*MDSPPECH.*?WAKEUP_NORMAL|MDSPPECH.*?WAKEUP_NORMAL",
            Pattern.CASE_INSENSITIVE
    );

    // Local wake-word heard BEFORE nearby multi-device arbitration finishes.
    private static final Pattern VPM_LOCAL_WAKE_RE = Pattern.compile(
            "from\\(0\\)\\s*=\\s*VPM.*?WAKEUP_NORMAL",
            Pattern.CASE_INSENSITIVE
    );

    // Arbitration loser / cancelled wake (Nabu pq0.java parity).
    private static final Pattern ARB_CANCEL_RE = Pattern.compile(
            "MDSPPECH.*?WAKEUP_CANCEL|postEventFromNative\\.msg\\s*=\\s*5009",
            Pattern.CASE_INSENSITIVE
    );

    private static final Pattern SCROLL_TEXT_RE = Pattern.compile(
            "ScrollTextActivity",
            Pattern.CASE_INSENSITIVE
    );

    private static final Pattern MICO_SPEECH_FINAL_RE = Pattern.compile(
            "MSG_ASR_FINAL_RESULT\\s*[:=\\s]+\\S+"
    );

    private static final Pattern MICO_CAP_HINT_RE = Pattern.compile(
            "(?:MICO\\.cap\\b|SpeechRecognizer\\.RecognizeResult|\"RecognizeResult\")"
    );

    private static final Pattern IS_FINAL_TRUE_RE = Pattern.compile(
            "(?:\"is_final\"\\s*:\\s*true|\\bis_final\\s*=\\s*true)\\b",
            Pattern.CASE_INSENSITIVE
    );

    private static final Pattern IS_FINAL_FALSE_RE = Pattern.compile(
            "(?:\"is_final\"\\s*:\\s*false|\\bis_final\\s*=\\s*false)\\b",
            Pattern.CASE_INSENSITIVE
    );

    private LocalWakeParser() {
    }

    static String extractLogcatTs(String line) {
        if (line == null || line.isEmpty()) {
            return "";
        }
        Matcher m = LOGCAT_TS_RE.matcher(line);
        if (!m.find()) {
            return "";
        }
        String raw = m.group(1);
        if (raw == null) {
            return "";
        }
        return raw.trim().replaceAll("\\s+", "T");
    }

    static boolean isOfficialAlarmLine(String line) {
        if (line == null || line.isEmpty()) {
            return false;
        }
        if (OFFICIAL_ALARM_DENY_RE.matcher(line).find()) {
            return false;
        }
        return OFFICIAL_ALARM_RE.matcher(line).find();
    }

    static boolean isArbitrationWonLine(String line) {
        return line != null && !line.isEmpty() && ARB_WON_RE.matcher(line).find();
    }

    static boolean isVpmLocalWakeLine(String line) {
        return line != null && !line.isEmpty() && VPM_LOCAL_WAKE_RE.matcher(line).find();
    }

    static boolean isArbitrationCancelLine(String line) {
        return line != null && !line.isEmpty() && ARB_CANCEL_RE.matcher(line).find();
    }

    static boolean isScrollTextLine(String line) {
        return line != null && !line.isEmpty() && SCROLL_TEXT_RE.matcher(line).find();
    }

    static boolean isAsrFinalLine(String line) {
        if (line == null || line.isEmpty()) {
            return false;
        }
        if (MICO_SPEECH_FINAL_RE.matcher(line).find()) {
            return true;
        }
        if (MICO_CAP_HINT_RE.matcher(line).find() && line.contains("RecognizeResult")) {
            return !IS_FINAL_FALSE_RE.matcher(line).find() && IS_FINAL_TRUE_RE.matcher(line).find();
        }
        return false;
    }

    static ParsedEvent parse(String line) {
        if (line == null || line.isEmpty()) {
            return ParsedEvent.NONE;
        }
        String ts = extractLogcatTs(line);

        // Priority 1: Official alarm/reminder firing MUST NEVER be hijacked or muted.
        if (isOfficialAlarmLine(line)) {
            return new ParsedEvent(EventType.OFFICIAL_ALARM, ts, "official_alarm");
        }

        // Priority 2: Arbitration cancel (safety abort when single-device fast wake is opted in).
        if (isArbitrationCancelLine(line)) {
            String reason = line.contains("5009") ? "msg_5009" : "wakeup_cancel";
            return new ParsedEvent(EventType.ARBITRATION_CANCEL, ts, reason);
        }

        // Priority 3: Arbitration won (default multi-device safe trigger).
        if (isArbitrationWonLine(line)) {
            return new ParsedEvent(EventType.ARBITRATION_WON, ts, "mdsppech_won");
        }

        // Priority 4: Local VPM wake-word hit (latency marker by default; trigger only on explicit single-device opt-in).
        if (isVpmLocalWakeLine(line)) {
            return new ParsedEvent(EventType.VPM_LOCAL_WAKE, ts, "vpm_local");
        }

        // Priority 5: Official ScrollTextActivity stealing foreground during active call.
        if (isScrollTextLine(line)) {
            return new ParsedEvent(EventType.SCROLL_TEXT, ts, "scroll_text");
        }

        // Priority 6: Official ASR final (Path B turn-based wake-ack grace ends immediately).
        if (isAsrFinalLine(line)) {
            return new ParsedEvent(EventType.ASR_FINAL, ts, "asr_final");
        }

        return ParsedEvent.NONE;
    }
}
