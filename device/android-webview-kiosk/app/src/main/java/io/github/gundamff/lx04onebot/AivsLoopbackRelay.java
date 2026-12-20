package io.github.gundamff.lx04onebot;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Listens on {@code 127.0.0.1:80} while {@code persist.mi.aivs.ip=127.0.0.1} so stock XiaoAI can
 * reach the cloud without writable {@code setprop} (untrusted_app on LX04 cannot clear persist.*).
 *
 * <p>PASSTHROUGH forwards to the stock AIVS upstream host; SINK accepts and drops (Mode 3 suppression
 * while the PC host is online). BIND may fail when Nabu or SELinux already owns loopback :80 — callers
 * must check {@link #isListening()}.
 */
final class AivsLoopbackRelay {
    static final String LOOPBACK_HOST = "127.0.0.1";
    static final int LOOPBACK_PORT = 80;

    enum Mode {
        OFF,
        /** Host offline native fallback — forward loopback HTTP to Xiaomi cloud. */
        PASSTHROUGH,
        /** Realtime suppression while persist stays on loopback — absorb connections. */
        SINK
    }

    private static final int CONNECT_TIMEOUT_MS = 8000;
    private static final int SOCKET_IO_TIMEOUT_MS = 60_000;
    private static final int ACCEPT_BACKLOG = 8;
    private static final int MAX_HEADER_PEEK = 8192;

    private final Object lifecycleLock = new Object();
    private Mode mode = Mode.OFF;
    private String upstreamHost = "";
    private ServerSocket serverSocket;
    private Thread acceptThread;
    private final AtomicBoolean stopRequested = new AtomicBoolean(false);

    boolean isListening() {
        synchronized (lifecycleLock) {
            return serverSocket != null && !serverSocket.isClosed();
        }
    }

    Mode currentMode() {
        synchronized (lifecycleLock) {
            return mode;
        }
    }

    boolean startPassthrough(String upstreamHost) {
        return start(Mode.PASSTHROUGH, upstreamHost);
    }

    boolean startSink() {
        return start(Mode.SINK, "");
    }

    void stop() {
        synchronized (lifecycleLock) {
            stopRequested.set(true);
            mode = Mode.OFF;
            upstreamHost = "";
            closeServerSocketLocked();
        }
    }

    private boolean start(Mode desiredMode, String upstream) {
        if (desiredMode == Mode.OFF) {
            stop();
            return false;
        }
        String host = normalizeUpstreamHost(upstream);
        if (desiredMode == Mode.PASSTHROUGH && host.isEmpty()) {
            return false;
        }
        synchronized (lifecycleLock) {
            if (mode == desiredMode
                    && (desiredMode == Mode.SINK || host.equals(upstreamHost))
                    && isListening()) {
                return true;
            }
            stopLocked();
            stopRequested.set(false);
            try {
                serverSocket = new ServerSocket();
                serverSocket.setReuseAddress(true);
                serverSocket.bind(
                        new InetSocketAddress(InetAddress.getByName(LOOPBACK_HOST), LOOPBACK_PORT),
                        ACCEPT_BACKLOG);
            } catch (Throwable t) {
                serverSocket = null;
                mode = Mode.OFF;
                return false;
            }
            mode = desiredMode;
            upstreamHost = desiredMode == Mode.PASSTHROUGH ? host : "";
            acceptThread =
                    new Thread(this::acceptLoop, "AivsLoopbackRelay-" + desiredMode.name().toLowerCase(Locale.US));
            acceptThread.setDaemon(true);
            acceptThread.start();
            return true;
        }
    }

    private void acceptLoop() {
        while (!stopRequested.get()) {
            ServerSocket server;
            synchronized (lifecycleLock) {
                server = serverSocket;
            }
            if (server == null || server.isClosed()) {
                break;
            }
            try {
                final Socket client = server.accept();
                final Mode activeMode;
                final String activeUpstream;
                synchronized (lifecycleLock) {
                    activeMode = mode;
                    activeUpstream = upstreamHost;
                }
                Thread worker =
                        new Thread(
                                () -> handleClient(client, activeMode, activeUpstream),
                                "AivsLoopbackRelay-client");
                worker.setDaemon(true);
                worker.start();
            } catch (IOException ioe) {
                if (!stopRequested.get()) {
                    break;
                }
            }
        }
    }

    private void handleClient(Socket client, Mode activeMode, String activeUpstream) {
        try {
            client.setSoTimeout(SOCKET_IO_TIMEOUT_MS);
            if (activeMode == Mode.SINK) {
                sinkClient(client);
                return;
            }
            if (activeMode != Mode.PASSTHROUGH || activeUpstream.isEmpty()) {
                return;
            }
            passthroughClient(client, activeUpstream);
        } catch (Throwable ignored) {
        } finally {
            quietlyClose(client);
        }
    }

    private static void sinkClient(Socket client) throws IOException {
        OutputStream out = client.getOutputStream();
        byte[] body = "Service Unavailable\r\n".getBytes(StandardCharsets.US_ASCII);
        String head =
                "HTTP/1.1 503 Service Unavailable\r\n"
                        + "Connection: close\r\n"
                        + "Content-Type: text/plain\r\n"
                        + "Content-Length: "
                        + body.length
                        + "\r\n\r\n";
        out.write(head.getBytes(StandardCharsets.US_ASCII));
        out.write(body);
        out.flush();
    }

    private static void passthroughClient(Socket client, String upstreamHost) throws IOException {
        InputStream in = client.getInputStream();
        byte[] peek = readAtMost(in, MAX_HEADER_PEEK);
        if (peek.length == 0) {
            return;
        }
        byte[] requestHead = rewriteLoopbackHttpHeaders(peek, upstreamHost);
        Socket upstream = new Socket();
        upstream.connect(new InetSocketAddress(upstreamHost, LOOPBACK_PORT), CONNECT_TIMEOUT_MS);
        upstream.setSoTimeout(SOCKET_IO_TIMEOUT_MS);
        OutputStream upOut = upstream.getOutputStream();
        upOut.write(requestHead);
        upOut.flush();
        pump(in, upOut);
        pump(upstream.getInputStream(), client.getOutputStream());
        quietlyClose(upstream);
    }

    private static byte[] readAtMost(InputStream in, int max) throws IOException {
        byte[] buf = new byte[max];
        int total = 0;
        while (total < max) {
            int n = in.read(buf, total, max - total);
            if (n < 0) {
                break;
            }
            total += n;
            if (headerComplete(buf, total)) {
                break;
            }
        }
        if (total == 0) {
            return new byte[0];
        }
        byte[] out = new byte[total];
        System.arraycopy(buf, 0, out, 0, total);
        return out;
    }

    private static boolean headerComplete(byte[] buf, int len) {
        for (int i = 3; i < len; i++) {
            if (buf[i - 3] == '\r' && buf[i - 2] == '\n' && buf[i - 1] == '\r' && buf[i] == '\n') {
                return true;
            }
        }
        return false;
    }

    static byte[] rewriteLoopbackHttpHeaders(byte[] peek, String upstreamHost) {
        if (peek == null || peek.length == 0 || upstreamHost == null || upstreamHost.isEmpty()) {
            return peek;
        }
        String text = new String(peek, StandardCharsets.ISO_8859_1);
        int headerEnd = text.indexOf("\r\n\r\n");
        if (headerEnd < 0) {
            return peek;
        }
        String headers = text.substring(0, headerEnd);
        String body = text.substring(headerEnd);
        String[] lines = headers.split("\r\n");
        if (lines.length == 0) {
            return peek;
        }
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < lines.length; i++) {
            String line = lines[i];
            if (i > 0) {
                String lower = line.toLowerCase(Locale.US);
                if (lower.startsWith("host:")) {
                    String hostVal = line.substring(5).trim();
                    if (isLoopbackHostToken(hostVal)) {
                        line = "Host: " + upstreamHost;
                    }
                }
            }
            sb.append(line).append("\r\n");
        }
        sb.append(body);
        return sb.toString().getBytes(StandardCharsets.ISO_8859_1);
    }

    static boolean isLoopbackHostToken(String hostVal) {
        if (hostVal == null || hostVal.isEmpty()) {
            return false;
        }
        String h = hostVal.toLowerCase(Locale.US);
        int colon = h.indexOf(':');
        if (colon >= 0) {
            h = h.substring(0, colon);
        }
        return LOOPBACK_HOST.equals(h) || "localhost".equals(h) || "::1".equals(h);
    }

    static String normalizeUpstreamHost(String raw) {
        if (raw == null) {
            return "";
        }
        String h = raw.trim();
        if (h.isEmpty()) {
            return "";
        }
        if (isLoopbackHostToken(h)) {
            return "";
        }
        int slash = h.indexOf('/');
        if (slash >= 0) {
            h = h.substring(0, slash);
        }
        return h;
    }

    private static void pump(InputStream in, OutputStream out) throws IOException {
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) >= 0) {
            out.write(buf, 0, n);
            out.flush();
        }
    }

    private void stopLocked() {
        stopRequested.set(true);
        mode = Mode.OFF;
        upstreamHost = "";
        closeServerSocketLocked();
        Thread t = acceptThread;
        acceptThread = null;
        if (t != null) {
            try {
                t.join(1500L);
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
            }
        }
        stopRequested.set(false);
    }

    private void closeServerSocketLocked() {
        ServerSocket s = serverSocket;
        serverSocket = null;
        if (s != null) {
            try {
                s.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private static void quietlyClose(Socket s) {
        if (s == null) {
            return;
        }
        try {
            s.close();
        } catch (Throwable ignored) {
        }
    }
}