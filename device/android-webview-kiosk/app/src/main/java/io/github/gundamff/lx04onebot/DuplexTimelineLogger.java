package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.os.SystemClock;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Append-only diagnostic timeline logger for on-device Doubao Seeduplex sessions.
 *
 * Emits unified single-line {@code DUPLEX_TL} events to both Android logcat ({@link Log#i})
 * and a persistent file ({@code duplex-timeline.log}) with simple 2 MiB size rotation (.1).
 *
 * Design invariants:
 * - Captures wall-clock ms and monotonic {@link SystemClock#elapsedRealtime()} synchronously
 *   on the caller thread, then performs disk append asynchronously on a single daemon writer
 *   thread so storage I/O never adds delay to audio focus, WS, call-route, or PCM threads.
 * - Prefers app external files dir ({@code /sdcard/Android/data/<pkg>/files/duplex-timeline.log}),
 *   falling back to explicit external path and then {@link Context#getFilesDir()}.
 * - Never throws into session code; I/O failures only {@link Log#w}.
 * - Callers must never pass secrets or full prompt text (prompt length only).
 */
final class DuplexTimelineLogger {
    static final String TAG = "Lx04DoubaoNative";
    static final String PREFIX = "DUPLEX_TL";
    static final String LOG_FILE_NAME = "duplex-timeline.log";
    static final String ROTATED_FILE_NAME = "duplex-timeline.log.1";
    static final long MAX_FILE_BYTES = 4L * 1024L * 1024L;

    private static final int MAX_QUEUE_SIZE = 2048;

    private static final ThreadLocal<SimpleDateFormat> WALL_FMT = new ThreadLocal<SimpleDateFormat>() {
        @Override
        protected SimpleDateFormat initialValue() {
            return new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS", Locale.US);
        }
    };

    private static final LinkedBlockingQueue<String> QUEUE = new LinkedBlockingQueue<>(MAX_QUEUE_SIZE);
    private static final AtomicBoolean WRITER_STARTED = new AtomicBoolean(false);
    private static final Object PATH_LOCK = new Object();

    private static volatile Context appContext;
    private static volatile File resolvedFile;
    private static volatile String resolvedPathStr = "";
    private static volatile long lastDropWarnMs = 0L;

    private DuplexTimelineLogger() {
    }

    static void init(Context context) {
        if (context == null) {
            return;
        }
        Context app = context.getApplicationContext();
        appContext = app != null ? app : context;
        ensureWriterStarted();
    }

    static String getResolvedPath() {
        return resolvedPathStr;
    }

    static String formatWallMs(long wallMs) {
        SimpleDateFormat fmt = WALL_FMT.get();
        if (fmt == null) {
            return String.valueOf(wallMs);
        }
        return fmt.format(new Date(wallMs));
    }

    static String formatLine(
            int epoch,
            long sid,
            String event,
            long elapsedMs,
            long wallMs,
            String details
    ) {
        StringBuilder sb = new StringBuilder(160);
        sb.append(PREFIX)
                .append(" epoch=").append(epoch)
                .append(" sid=").append(sid)
                .append(" event=").append(sanitizeToken(event))
                .append(" elapsedMs=").append(elapsedMs)
                .append(" wall=").append(formatWallMs(wallMs));
        if (details != null && !details.isEmpty()) {
            sb.append(' ').append(sanitizeDetails(details));
        }
        return sb.toString();
    }

    static void log(Context context, int epoch, long sid, String event, String details) {
        if (context != null) {
            init(context);
        }
        long elapsedMs = SystemClock.elapsedRealtime();
        long wallMs = System.currentTimeMillis();
        String line = formatLine(epoch, sid, event, elapsedMs, wallMs, details);
        Log.i(TAG, line);
        enqueue(line);
    }

    static void log(int epoch, long sid, String event, String details) {
        log(null, epoch, sid, event, details);
    }

    static String sanitizeToken(String raw) {
        if (raw == null || raw.isEmpty()) {
            return "-";
        }
        StringBuilder sb = new StringBuilder(raw.length());
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if (c <= ' ' || c == '\r' || c == '\n') {
                sb.append('_');
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }

    static String quoteTruncate(String raw, int maxChars) {
        if (raw == null || raw.isEmpty()) {
            return "\"\"";
        }
        int limit = Math.max(1, maxChars);
        StringBuilder sb = new StringBuilder(Math.min(raw.length(), limit) + 6);
        sb.append('"');
        int count = 0;
        boolean truncated = false;
        boolean prevSpace = false;
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            char out;
            if (c < ' ' || c == '\r' || c == '\n' || c == '\t') {
                out = ' ';
            } else if (c == '"') {
                out = '\'';
            } else {
                out = c;
            }
            if (out == ' ') {
                if (count == 0 || prevSpace) {
                    continue;
                }
                prevSpace = true;
            } else {
                prevSpace = false;
            }
            if (count >= limit) {
                truncated = true;
                break;
            }
            if (Character.isHighSurrogate(out) && count + 1 >= limit) {
                truncated = true;
                break;
            }
            sb.append(out);
            count++;
        }
        int len = sb.length();
        while (len > 1 && sb.charAt(len - 1) == ' ') {
            sb.setLength(--len);
        }
        if (truncated) {
            sb.append("...");
        }
        sb.append('"');
        return sb.toString();
    }

    static String safeErrorMessage(Throwable t, int maxChars) {
        if (t == null) {
            return "\"\"";
        }
        String msg = t.getMessage();
        if (msg == null || msg.isEmpty()) {
            return "\"\"";
        }
        String cleaned = msg.replace('\r', ' ').replace('\n', ' ').trim();
        int q = cleaned.indexOf('?');
        if (q >= 0 && (cleaned.contains("http://") || cleaned.contains("https://")
                || cleaned.contains("ws://") || cleaned.contains("wss://"))) {
            cleaned = cleaned.substring(0, q) + "?<redacted>";
        }
        String lower = cleaned.toLowerCase(Locale.US);
        if (lower.contains("bearer ") || lower.contains("api_key") || lower.contains("apikey")
                || lower.contains("access_key") || lower.contains("authorization")
                || lower.contains("token=") || lower.contains("secret=")) {
            cleaned = "<redacted_err>";
        }
        return quoteTruncate(cleaned, maxChars);
    }

    private static String sanitizeDetails(String raw) {
        return raw.replace('\r', ' ').replace('\n', ' ').trim();
    }

    private static void enqueue(String line) {
        ensureWriterStarted();
        if (!QUEUE.offer(line)) {
            long now = SystemClock.elapsedRealtime();
            if (now - lastDropWarnMs >= 5000L) {
                lastDropWarnMs = now;
                Log.w(TAG, "duplex timeline queue full; dropping line");
            }
        }
    }

    private static void ensureWriterStarted() {
        if (WRITER_STARTED.compareAndSet(false, true)) {
            Thread t = new Thread(DuplexTimelineLogger::writerLoop, "lx04-duplex-tl-writer");
            t.setDaemon(true);
            t.start();
        }
    }

    private static void writerLoop() {
        List<String> batch = new ArrayList<>(32);
        while (true) {
            try {
                String first = QUEUE.take();
                batch.clear();
                batch.add(first);
                QUEUE.drainTo(batch, 63);
                writeBatch(batch);
            } catch (InterruptedException ie) {
                // Keep daemon writer alive unless process exits.
                Thread.interrupted();
            } catch (Throwable t) {
                Log.w(TAG, "duplex timeline writer error: " + t.getMessage());
            }
        }
    }

    private static void writeBatch(List<String> lines) {
        if (lines == null || lines.isEmpty()) {
            return;
        }
        StringBuilder sb = new StringBuilder(lines.size() * 160);
        for (int i = 0; i < lines.size(); i++) {
            sb.append(lines.get(i)).append('\n');
        }
        byte[] payload = sb.toString().getBytes(StandardCharsets.UTF_8);

        File current = resolvedFile;
        if (current != null) {
            if (appendBytes(current, payload)) {
                return;
            }
            // Previous target became unwritable; fall through to re-resolve candidates.
            synchronized (PATH_LOCK) {
                if (resolvedFile == current) {
                    resolvedFile = null;
                }
            }
        }

        List<File> candidates = buildCandidateFiles(appContext);
        for (int i = 0; i < candidates.size(); i++) {
            File candidate = candidates.get(i);
            if (appendBytes(candidate, payload)) {
                String abs = candidate.getAbsolutePath();
                boolean changed;
                synchronized (PATH_LOCK) {
                    resolvedFile = candidate;
                    changed = !abs.equals(resolvedPathStr);
                    resolvedPathStr = abs;
                }
                if (changed) {
                    String meta = formatLine(
                            0,
                            0L,
                            "timeline_file_ready",
                            SystemClock.elapsedRealtime(),
                            System.currentTimeMillis(),
                            "path=" + abs
                    );
                    Log.i(TAG, meta);
                    appendBytes(candidate, (meta + "\n").getBytes(StandardCharsets.UTF_8));
                }
                return;
            }
        }
        Log.w(TAG, "duplex timeline append failed: no writable candidate path");
    }

    private static List<File> buildCandidateFiles(Context ctx) {
        List<File> out = new ArrayList<>(3);
        if (ctx != null) {
            try {
                File ext = ctx.getExternalFilesDir(null);
                if (ext != null) {
                    out.add(new File(ext, LOG_FILE_NAME));
                }
            } catch (Throwable t) {
                Log.w(TAG, "duplex timeline getExternalFilesDir failed: " + t.getMessage());
            }
            try {
                String pkg = ctx.getPackageName();
                if (pkg != null && !pkg.isEmpty()) {
                    File sdcardExplicit = new File("/sdcard/Android/data/" + pkg + "/files", LOG_FILE_NAME);
                    boolean dup = false;
                    for (int i = 0; i < out.size(); i++) {
                        if (out.get(i).getAbsolutePath().equals(sdcardExplicit.getAbsolutePath())) {
                            dup = true;
                            break;
                        }
                    }
                    if (!dup) {
                        out.add(sdcardExplicit);
                    }
                }
            } catch (Throwable ignored) {
            }
            try {
                File internal = ctx.getFilesDir();
                if (internal != null) {
                    out.add(new File(internal, LOG_FILE_NAME));
                }
            } catch (Throwable t) {
                Log.w(TAG, "duplex timeline getFilesDir failed: " + t.getMessage());
            }
        } else {
            out.add(new File("/sdcard/Android/data/io.github.gundamff.lx04onebot/files", LOG_FILE_NAME));
        }
        return out;
    }

    private static boolean appendBytes(File file, byte[] payload) {
        if (file == null || payload == null || payload.length == 0) {
            return false;
        }
        try {
            File parent = file.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            rotateIfNeeded(file);
            try (FileOutputStream fos = new FileOutputStream(file, true)) {
                fos.write(payload);
                fos.flush();
            }
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "duplex timeline write failed path=" + file.getAbsolutePath()
                    + " err=" + t.getMessage());
            return false;
        }
    }

    static void rotateIfNeeded(File file) {
        if (file == null) {
            return;
        }
        try {
            if (file.exists() && file.length() >= MAX_FILE_BYTES) {
                File parent = file.getParentFile();
                File rotated = parent != null
                        ? new File(parent, ROTATED_FILE_NAME)
                        : new File(file.getPath() + ".1");
                if (rotated.exists()) {
                    // Best-effort remove previous rotated file.
                    rotated.delete();
                }
                if (!file.renameTo(rotated)) {
                    Log.w(TAG, "duplex timeline rotate renameTo failed path=" + file.getAbsolutePath());
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "duplex timeline rotate failed: " + t.getMessage());
        }
    }
}
