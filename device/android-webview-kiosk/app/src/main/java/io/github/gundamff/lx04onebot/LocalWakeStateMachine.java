package io.github.gundamff.lx04onebot;

/**
 * Pure-Java on-device wake state machine coordinating both Realtime (Doubao Seeduplex)
 * and Turn-based (Path B / Path A) wakeup flows directly on the speaker.
 *
 * Design invariants:
 * - Zero Android imports so it can be deterministically unit-tested on a desktop JVM.
 * - UI switching and voice startup have NO serial dependency and are dispatched in parallel.
 * - Multi-device safe by default: waits for {@code MDSPPECH WAKEUP_NORMAL} (arbitration_won)
 *   unless explicitly opted into {@code local_vpm_single_device}; even in single-device fast mode,
 *   receiving {@code WAKEUP_CANCEL} / {@code msg=5009} immediately aborts the starting session.
 * - Official alarms ALWAYS win: active duplex is stopped immediately, audio gate restored, and
 *   wakes/mutes suppressed for the 30s official alarm priority window.
 * - Never prints or logs API keys, access keys, or full system prompt text.
 */
final class LocalWakeStateMachine {
    static final long OFFICIAL_ALARM_PRIORITY_MS = 30_000L;
    static final long REALTIME_DEBOUNCE_MS = 1800L;
    static final long TURN_DEBOUNCE_MS = 1200L;
    static final long SINGLE_DEVICE_ARB_WINDOW_MS = 2500L;
    static final long DEFAULT_TURN_WAKE_ACK_GRACE_MS = 1500L;

    interface Cancellable {
        void cancel();
    }

    interface Clock {
        long nowMs();
    }

    interface Scheduler {
        Cancellable schedule(long delayMs, Runnable task);
    }

    interface Actions {
        boolean isDuplexActive();

        boolean isTurnSpeechActive();

        void startRealtimeDuplexAsync(
                SpeakerApiContract.SyncedDeviceConfig config,
                int epoch,
                Runnable onEnded
        );

        void stopRealtimeDuplexAsync(int epoch, String reason);

        void prepareTurnVoiceAsync(
                SpeakerApiContract.SyncedDeviceConfig config,
                int epoch
        );

        void triggerTurnWakeAckMute(int epoch, String reason);

        void restoreAudioGateAsync(String reason);

        void switchUiToWakePageAsync(
                SpeakerApiContract.SyncedDeviceConfig config,
                int epoch,
                String mode,
                String initialSubtitle
        );

        void returnUiToStandbyAsync(
                SpeakerApiContract.SyncedDeviceConfig config,
                int epoch,
                String reason
        );

        void reassertPhoneBoxOnDemand();

        void onEpochAllocated(int epoch);

        void logTimeline(int epoch, String event, String details);
    }

    private final Object lock = new Object();
    private final Actions actions;
    private final Scheduler scheduler;
    private final Clock clock;
    private final long turnWakeAckGraceMs;

    private SpeakerApiContract.SyncedDeviceConfig config;
    private int epochCounter = 0;
    private long officialAlarmUntilMs = 0L;
    private long lastWakeTriggerMs = 0L;
    private long lastVpmSeenMs = 0L;
    private long pendingSingleDeviceTriggerMs = 0L;
    private int pendingSingleDeviceEpoch = 0;
    private String pendingSingleDeviceMode = "";
    private int activeLocalRealtimeEpoch = 0;
    private int activeTurnEpoch = 0;
    private Cancellable pendingWakeAckMute;
    /** While true, logcat wake lines may be ignored (PC host offline handoff). */
    private boolean hostOfflineNativeHandoff = false;
    /**
     * When {@link #hostOfflineNativeHandoff} is true and this is true, stock MicoLauncher owns wake
     * (persist cleared or loopback relay listening). When false, local wake/duplex may answer.
     */
    private boolean hostOfflineNativeStockCloudExpected = true;

    LocalWakeStateMachine(
            SpeakerApiContract.SyncedDeviceConfig initialConfig,
            int initialEpoch,
            Actions actions,
            Scheduler scheduler
    ) {
        this(initialConfig, initialEpoch, actions, scheduler, null, DEFAULT_TURN_WAKE_ACK_GRACE_MS);
    }

    LocalWakeStateMachine(
            SpeakerApiContract.SyncedDeviceConfig initialConfig,
            int initialEpoch,
            Actions actions,
            Scheduler scheduler,
            long turnWakeAckGraceMs
    ) {
        this(initialConfig, initialEpoch, actions, scheduler, null, turnWakeAckGraceMs);
    }

    LocalWakeStateMachine(
            SpeakerApiContract.SyncedDeviceConfig initialConfig,
            int initialEpoch,
            Actions actions,
            Scheduler scheduler,
            Clock clock,
            long turnWakeAckGraceMs
    ) {
        this.config = initialConfig != null ? initialConfig : SpeakerApiContract.SyncedDeviceConfig.empty();
        this.epochCounter = Math.max(0, Math.max(initialEpoch, this.config.wakeEpochFloor));
        this.actions = actions;
        this.scheduler = scheduler;
        this.clock = clock != null ? clock : new Clock() {
            @Override
            public long nowMs() {
                return System.nanoTime() / 1_000_000L;
            }
        };
        this.turnWakeAckGraceMs = Math.max(0L, turnWakeAckGraceMs);
    }

    void updateConfig(SpeakerApiContract.SyncedDeviceConfig newConfig) {
        if (newConfig == null) {
            return;
        }
        synchronized (lock) {
            this.config = newConfig;
            if (newConfig.wakeEpochFloor > this.epochCounter) {
                this.epochCounter = newConfig.wakeEpochFloor;
            }
            if (!newConfig.isTurnModeReady()) {
                cancelPendingWakeAckMuteLocked();
            }
        }
    }

    SpeakerApiContract.SyncedDeviceConfig getConfig() {
        synchronized (lock) {
            return this.config;
        }
    }

    int getCurrentEpoch() {
        synchronized (lock) {
            return this.epochCounter;
        }
    }

    int bumpEpochAtLeast(int minEpoch) {
        synchronized (lock) {
            if (minEpoch > epochCounter) {
                epochCounter = minEpoch;
            }
            return epochCounter;
        }
    }

    boolean isOfficialAlarmActive(long nowMs) {
        synchronized (lock) {
            return nowMs < officialAlarmUntilMs;
        }
    }

    void cancelPendingWakeAckMute(String reason) {
        boolean had;
        synchronized (lock) {
            had = pendingWakeAckMute != null;
            cancelPendingWakeAckMuteLocked();
        }
        if (had) {
            actions.logTimeline(getCurrentEpoch(), "local_wake_ack_mute_cancelled", "reason=" + safeTok(reason));
        }
    }

    void enterHostOfflineNativeHandoff(String reason) {
        synchronized (lock) {
            hostOfflineNativeHandoff = true;
            hostOfflineNativeStockCloudExpected = true;
            activeLocalRealtimeEpoch = 0;
            activeTurnEpoch = 0;
            pendingSingleDeviceTriggerMs = 0L;
            pendingSingleDeviceEpoch = 0;
            pendingSingleDeviceMode = "";
            cancelPendingWakeAckMuteLocked();
        }
        actions.logTimeline(
                getCurrentEpoch(),
                "local_host_offline_handoff",
                "reason=" + safeTok(reason)
        );
    }

    void setHostOfflineNativeStockCloudExpected(boolean expected) {
        synchronized (lock) {
            hostOfflineNativeStockCloudExpected = expected;
        }
    }

    void exitHostOfflineNativeHandoff(String reason) {
        synchronized (lock) {
            hostOfflineNativeHandoff = false;
            hostOfflineNativeStockCloudExpected = true;
        }
        actions.logTimeline(
                getCurrentEpoch(),
                "local_host_offline_handoff_end",
                "reason=" + safeTok(reason)
        );
    }

    boolean isHostOfflineNativeHandoff() {
        synchronized (lock) {
            return hostOfflineNativeHandoff;
        }
    }

    void onLocalRealtimeStartFailed(int epoch) {
        synchronized (lock) {
            if (activeLocalRealtimeEpoch == epoch) {
                activeLocalRealtimeEpoch = 0;
            }
        }
    }

    void onLocalRealtimeSessionEnded(int epoch, long nowMs) {
        SpeakerApiContract.SyncedDeviceConfig cfgSnap;
        boolean shouldReturn;
        synchronized (lock) {
            if (activeLocalRealtimeEpoch > 0 && epoch > 0 && epoch != activeLocalRealtimeEpoch) {
                return;
            }
            boolean wasActiveLocal = activeLocalRealtimeEpoch > 0 && (epoch <= 0 || epoch == activeLocalRealtimeEpoch);
            if (wasActiveLocal) {
                activeLocalRealtimeEpoch = 0;
            }
            shouldReturn = wasActiveLocal && nowMs >= officialAlarmUntilMs;
            cfgSnap = config;
        }
        if (shouldReturn) {
            actions.returnUiToStandbyAsync(cfgSnap, epoch, "local_duplex_ended");
        }
    }

    String onLogcatLine(String line, long nowMs) {
        if (isHostOfflineNativeHandoff() && hostOfflineNativeStockCloudExpected) {
            return "native_handoff_ignored";
        }
        LocalWakeParser.ParsedEvent ev = LocalWakeParser.parse(line);
        if (ev.type == LocalWakeParser.EventType.NONE) {
            return "none";
        }
        switch (ev.type) {
            case OFFICIAL_ALARM:
                return handleOfficialAlarm(nowMs);
            case ARBITRATION_CANCEL:
                return handleArbitrationCancel(ev, nowMs);
            case VPM_LOCAL_WAKE:
                return handleVpmLocalWake(ev, nowMs);
            case ARBITRATION_WON:
                return handleArbitrationWon(ev, nowMs);
            case SCROLL_TEXT:
                return handleScrollText(nowMs);
            case ASR_FINAL:
                return handleAsrFinal(nowMs);
            default:
                return "none";
        }
    }

    private String handleOfficialAlarm(long nowMs) {
        int activeRtEp;
        boolean wasDuplex = actions.isDuplexActive();
        synchronized (lock) {
            officialAlarmUntilMs = Math.max(officialAlarmUntilMs, nowMs + OFFICIAL_ALARM_PRIORITY_MS);
            activeRtEp = activeLocalRealtimeEpoch;
            activeLocalRealtimeEpoch = 0;
            pendingSingleDeviceTriggerMs = 0L;
            pendingSingleDeviceEpoch = 0;
            pendingSingleDeviceMode = "";
            cancelPendingWakeAckMuteLocked();
        }
        actions.logTimeline(
                activeRtEp,
                "local_official_alarm_detected",
                "wasDuplexActive=" + wasDuplex
        );
        if (wasDuplex || activeRtEp > 0) {
            actions.stopRealtimeDuplexAsync(0, "official_alarm");
        }
        actions.restoreAudioGateAsync("local_official_alarm");
        return "official_alarm";
    }

    private String handleArbitrationCancel(LocalWakeParser.ParsedEvent ev, long nowMs) {
        int cancelEp = 0;
        String cancelMode = "";
        SpeakerApiContract.SyncedDeviceConfig cfgSnap;
        synchronized (lock) {
            cfgSnap = config;
            if (pendingSingleDeviceEpoch > 0
                    && pendingSingleDeviceTriggerMs > 0L
                    && (nowMs - pendingSingleDeviceTriggerMs) <= SINGLE_DEVICE_ARB_WINDOW_MS) {
                cancelEp = pendingSingleDeviceEpoch;
                cancelMode = pendingSingleDeviceMode;
                pendingSingleDeviceTriggerMs = 0L;
                pendingSingleDeviceEpoch = 0;
                pendingSingleDeviceMode = "";
                if (activeLocalRealtimeEpoch == cancelEp) {
                    activeLocalRealtimeEpoch = 0;
                }
                cancelPendingWakeAckMuteLocked();
            }
        }
        if (cancelEp <= 0) {
            return "arb_cancel_ignored";
        }
        boolean wasActive = actions.isDuplexActive();
        actions.logTimeline(
                cancelEp,
                "local_wake_cancelled_by_arbitration",
                "reason=" + safeTok(ev.detail)
                        + " mode=" + safeTok(cancelMode)
                        + " wasActive=" + wasActive
                        + " logcatTs=" + safeTok(ev.logcatTs)
        );
        if ("realtime_voice".equals(cancelMode) || wasActive) {
            actions.stopRealtimeDuplexAsync(cancelEp, "arbitration_cancelled");
        } else {
            actions.restoreAudioGateAsync("arbitration_cancelled");
        }
        actions.returnUiToStandbyAsync(cfgSnap, cancelEp, "arbitration_cancelled");
        return "arb_cancelled";
    }

    private String handleVpmLocalWake(LocalWakeParser.ParsedEvent ev, long nowMs) {
        SpeakerApiContract.SyncedDeviceConfig cfgSnap;
        synchronized (lock) {
            lastVpmSeenMs = nowMs;
            cfgSnap = config;
        }
        actions.logTimeline(
                getCurrentEpoch(),
                "local_vpm_seen",
                "policy=" + safeTok(cfgSnap.wakeTriggerPolicy)
                        + " mode=" + safeTok(cfgSnap.conversationMode)
                        + " logcatTs=" + safeTok(ev.logcatTs)
        );
        if (!cfgSnap.localWakeEnabled || !cfgSnap.isSingleDeviceFastWake()) {
            // Default multi-device safe path: wait for MDSPPECH WAKEUP_NORMAL.
            return "vpm_recorded";
        }
        return triggerWake("local_vpm_single_device", ev.logcatTs, nowMs, true);
    }

    private String handleArbitrationWon(LocalWakeParser.ParsedEvent ev, long nowMs) {
        synchronized (lock) {
            if (pendingSingleDeviceEpoch > 0
                    && pendingSingleDeviceTriggerMs > 0L
                    && (nowMs - pendingSingleDeviceTriggerMs) <= SINGLE_DEVICE_ARB_WINDOW_MS) {
                int ep = pendingSingleDeviceEpoch;
                long delta = Math.max(0L, nowMs - pendingSingleDeviceTriggerMs);
                pendingSingleDeviceTriggerMs = 0L;
                pendingSingleDeviceEpoch = 0;
                pendingSingleDeviceMode = "";
                actions.logTimeline(
                        ep,
                        "local_wake_arb_confirmed",
                        "vpmDeltaMs=" + delta + " logcatTs=" + safeTok(ev.logcatTs)
                );
                return "arb_confirmed_after_vpm";
            }
        }
        return triggerWake("arbitration_won", ev.logcatTs, nowMs, false);
    }

    private String handleScrollText(long nowMs) {
        if (isOfficialAlarmActive(nowMs)) {
            return "scroll_ignored_alarm";
        }
        if (actions.isDuplexActive()) {
            actions.reassertPhoneBoxOnDemand();
            return "scroll_reasserted";
        }
        return "scroll_ignored";
    }

    private String handleAsrFinal(long nowMs) {
        SpeakerApiContract.SyncedDeviceConfig cfgSnap;
        int ep;
        boolean hadPendingMute;
        synchronized (lock) {
            cfgSnap = config;
            ep = activeTurnEpoch;
            hadPendingMute = pendingWakeAckMute != null;
            cancelPendingWakeAckMuteLocked();
        }
        if (cfgSnap.isTurnModeReady()
                && "official_intercept".equals(cfgSnap.asrMode)
                && hadPendingMute
                && !isOfficialAlarmActive(nowMs)
                && !actions.isTurnSpeechActive()
                && !actions.isDuplexActive()) {
            // Official ASR final arrived before the 1.5s wake-ack grace elapsed:
            // engage local mute immediately so official NLP Speak cannot leak.
            actions.triggerTurnWakeAckMute(ep, "local_asr_final");
            return "asr_final_muted";
        }
        return "asr_final_seen";
    }

    private String triggerWake(String triggerName, String logcatTs, long nowMs, boolean fromSingleDeviceVpm) {
        final SpeakerApiContract.SyncedDeviceConfig cfgSnap;
        final int ep;
        final long vpmDeltaMs;
        synchronized (lock) {
            cfgSnap = config;
            if (!cfgSnap.localWakeEnabled) {
                return "ignored_disabled";
            }
            if (nowMs < officialAlarmUntilMs) {
                actions.logTimeline(epochCounter, "local_wake_ignored",
                        "reason=alarm_active trigger=" + safeTok(triggerName));
                return "ignored_alarm";
            }
            if ("stock_xiaoai".equals(cfgSnap.conversationMode)) {
                actions.logTimeline(epochCounter, "local_wake_ignored",
                        "reason=stock_mode trigger=" + safeTok(triggerName));
                return "ignored_stock";
            }
            if (actions.isDuplexActive()) {
                actions.logTimeline(epochCounter, "local_wake_ignored",
                        "reason=duplex_active trigger=" + safeTok(triggerName));
                return "ignored_duplex_active";
            }
            boolean isRealtimeMode = "realtime_voice".equals(cfgSnap.conversationMode);
            long debounceMs = isRealtimeMode ? REALTIME_DEBOUNCE_MS : TURN_DEBOUNCE_MS;
            if (lastWakeTriggerMs > 0L && (nowMs - lastWakeTriggerMs) <= debounceMs) {
                long delta = Math.max(0L, nowMs - lastWakeTriggerMs);
                actions.logTimeline(epochCounter, "local_wake_ignored",
                        "reason=debounce deltaMs=" + delta + " trigger=" + safeTok(triggerName));
                return "ignored_debounce";
            }

            if (isRealtimeMode) {
                if (!cfgSnap.handoffAfterXiaoaiWake) {
                    actions.logTimeline(epochCounter, "local_wake_ignored",
                            "reason=handoff_disabled trigger=" + safeTok(triggerName));
                    return "ignored_handoff_disabled";
                }
                if (!"doubao_seeduplex".equals(cfgSnap.realtimeProvider)) {
                    actions.logTimeline(epochCounter, "local_wake_ignored",
                            "reason=unsupported_provider provider=" + safeTok(cfgSnap.realtimeProvider));
                    return "ignored_unsupported_provider";
                }
                if (cfgSnap.realtimeApiKey.isEmpty()) {
                    actions.logTimeline(epochCounter, "local_wake_ignored",
                            "reason=missing_key provider=" + safeTok(cfgSnap.realtimeProvider));
                    return "ignored_missing_key";
                }
            }

            lastWakeTriggerMs = nowMs;
            ep = ++epochCounter;
            vpmDeltaMs = lastVpmSeenMs > 0L ? Math.max(0L, nowMs - lastVpmSeenMs) : -1L;
            cancelPendingWakeAckMuteLocked();
            if (fromSingleDeviceVpm) {
                pendingSingleDeviceTriggerMs = nowMs;
                pendingSingleDeviceEpoch = ep;
                pendingSingleDeviceMode = cfgSnap.conversationMode;
            } else {
                pendingSingleDeviceTriggerMs = 0L;
                pendingSingleDeviceEpoch = 0;
                pendingSingleDeviceMode = "";
            }
            if (isRealtimeMode) {
                activeLocalRealtimeEpoch = ep;
                activeTurnEpoch = 0;
            } else {
                activeLocalRealtimeEpoch = 0;
                activeTurnEpoch = ep;
            }
        }

        actions.onEpochAllocated(ep);
        actions.logTimeline(
                ep,
                "local_wake_detected",
                "trigger=" + safeTok(triggerName)
                        + " mode=" + safeTok(cfgSnap.conversationMode)
                        + " asrMode=" + safeTok(cfgSnap.asrMode)
                        + " wakePolicy=" + safeTok(cfgSnap.wakeTriggerPolicy)
                        + " vpmDeltaMs=" + vpmDeltaMs
                        + " logcatTs=" + safeTok(logcatTs)
        );

        if (cfgSnap.isRealtimeDoubaoReady()) {
            // Realtime Doubao: NO waiting on PC! Start Doubao connection AND UI page switch in parallel.
            actions.restoreAudioGateAsync("local_realtime_wake");
            actions.logTimeline(
                    ep,
                    "local_realtime_launch",
                    "provider=" + safeTok(cfgSnap.realtimeProvider)
                            + " model=" + safeTok(cfgSnap.realtimeModel)
                            + " voice=" + safeTok(cfgSnap.realtimeVoice)
                            + " promptLen=" + cfgSnap.realtimeSystemPrompt.length()
                            + " parallelUi=true"
            );
            actions.startRealtimeDuplexAsync(cfgSnap, ep, new Runnable() {
                @Override
                public void run() {
                    onLocalRealtimeSessionEnded(ep, clock.nowMs());
                }
            });
            actions.switchUiToWakePageAsync(cfgSnap, ep, "realtime_voice", "正在听");
            return "launched_realtime_local";
        }

        if (cfgSnap.isTurnModeReady()) {
            // Turn-based (onebot): UI page switch AND local audio-gate / capture prep run in parallel.
            actions.logTimeline(
                    ep,
                    "local_turn_launch",
                    "asrMode=" + safeTok(cfgSnap.asrMode)
                            + " wakeAck=" + safeTok(cfgSnap.wakeAckMode)
                            + " parallelUi=true"
            );
            actions.prepareTurnVoiceAsync(cfgSnap, ep);
            actions.switchUiToWakePageAsync(cfgSnap, ep, "onebot", "我在");
            if ("official_intercept".equals(cfgSnap.asrMode)
                    && "allow_short".equals(cfgSnap.wakeAckMode)
                    && turnWakeAckGraceMs > 0L
                    && scheduler != null) {
                scheduleTurnWakeAckMute(ep, turnWakeAckGraceMs);
            }
            return "launched_turn_local";
        }

        return "ignored_mode";
    }

    private void scheduleTurnWakeAckMute(final int targetEpoch, long delayMs) {
        synchronized (lock) {
            cancelPendingWakeAckMuteLocked();
            pendingWakeAckMute = scheduler.schedule(delayMs, new Runnable() {
                @Override
                public void run() {
                    synchronized (lock) {
                        if (activeTurnEpoch != targetEpoch) {
                            return;
                        }
                        pendingWakeAckMute = null;
                    }
                    if (isOfficialAlarmActive(clock.nowMs()) || actions.isDuplexActive() || actions.isTurnSpeechActive()) {
                        return;
                    }
                    actions.triggerTurnWakeAckMute(targetEpoch, "local_post_wake_ack");
                }
            });
        }
    }

    private void cancelPendingWakeAckMuteLocked() {
        if (pendingWakeAckMute != null) {
            try {
                pendingWakeAckMute.cancel();
            } catch (Throwable ignored) {
            }
            pendingWakeAckMute = null;
        }
    }

    private static String safeTok(String raw) {
        if (raw == null || raw.isEmpty()) {
            return "-";
        }
        return raw.replace('\r', '_').replace('\n', '_').replace(' ', '_');
    }
}
