package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.media.AudioManager;
import android.media.VolumeProvider;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.util.Log;

/**
 * Routes hardware volume keys to {@link VolumeProvider#onAdjustVolume} while realtime
 * STREAM_MUSIC is clamped at the suppress floor (no index change on volume-down at min).
 */
final class RealtimeVolumeKeySession {
    private static final String TAG = LocalAudioGate.TAG;

    interface Listener {
        /** @param direction {@link VolumeProvider#onAdjustVolume} direction (+1 / -1 / 0). */
        void onVolumeKeyDirection(int direction);

        int getUserMusicTarget();

        int getUserMusicMax();
    }

    private final Listener listener;
    private MediaSession mediaSession;
    private VolumeProvider volumeProvider;
    private boolean active;

    RealtimeVolumeKeySession(Listener listener) {
        this.listener = listener;
    }

    void start(Context context) {
        if (context == null || active) {
            return;
        }
        Context app = context.getApplicationContext();
        if (app == null) {
            app = context;
        }
        try {
            mediaSession = new MediaSession(app, "Lx04RealtimeVoice");
            mediaSession.setFlags(
                    MediaSession.FLAG_HANDLES_MEDIA_BUTTONS
                            | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
            int max = Math.max(1, listener.getUserMusicMax());
            int current = Math.max(1, listener.getUserMusicTarget());
            volumeProvider =
                    new VolumeProvider(
                            VolumeProvider.VOLUME_CONTROL_RELATIVE, max, current) {
                        @Override
                        public void onAdjustVolume(int direction) {
                            if (listener != null) {
                                listener.onVolumeKeyDirection(direction);
                            }
                        }
                    };
            mediaSession.setPlaybackToRemote(volumeProvider);
            PlaybackState playbackState =
                    new PlaybackState.Builder()
                            .setActions(PlaybackState.ACTION_PLAY)
                            .setState(PlaybackState.STATE_PLAYING, 0, 1.0f)
                            .build();
            mediaSession.setPlaybackState(playbackState);
            mediaSession.setActive(true);
            active = true;
            Log.i(TAG, "realtime volume key MediaSession active max=" + max + " cur=" + current);
        } catch (Throwable t) {
            Log.w(TAG, "realtime volume key MediaSession start failed " + t);
            stop();
        }
    }

    void syncUserTarget(int target, int max) {
        if (!active || volumeProvider == null) {
            return;
        }
        int safeMax = Math.max(1, max);
        int safeTarget = Math.max(1, Math.min(safeMax, target));
        try {
            volumeProvider.setCurrentVolume(safeTarget);
        } catch (Throwable t) {
            Log.w(TAG, "realtime volume key sync failed " + t);
        }
    }

    void stop() {
        active = false;
        if (mediaSession != null) {
            try {
                mediaSession.setActive(false);
            } catch (Throwable ignored) {
            }
            try {
                mediaSession.release();
            } catch (Throwable ignored) {
            }
            mediaSession = null;
        }
        volumeProvider = null;
        Log.i(TAG, "realtime volume key MediaSession released");
    }

    static int resolveMusicMaxVolume(AudioManager am) {
        if (am == null) {
            return 20;
        }
        try {
            int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
            return max > 0 ? max : 20;
        } catch (Throwable ignored) {
            return 20;
        }
    }
}