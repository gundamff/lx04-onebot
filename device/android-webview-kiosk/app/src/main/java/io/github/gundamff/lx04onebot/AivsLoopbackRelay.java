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
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * Best-effort listener on {@code 127.0.0.1:80} while {@code persist.mi.aivs.ip=127.0.0.1}.
 *
 * <p>On typical LX04 {@code untrusted_app} installs, {@link #LOOPBACK_PORT} bind fails without
 * {@code CAP_NET_BIND_SERVICE}; callers must treat {@link #isListening()} and {@link #lastBindFailure()}
 * as authoritative. When bind succeeds, {@link Mode#PASSTHROUGH} uses concurrent byte tunnels (required
 * for OkHttp/WebSocket long-lived sessions) and TLS to upstream :443 for WebSocket upgrade requests.
 */
final class AivsLoopbackRelay {
    static final String LOOPBACK_HOST = "127.0.0.1";
    static final int LOOPBACK_PORT = 80;

    enum Mode {
        OFF,
        PASSTHROUGH,
        SINK
    }

    private static final int CONNECT_TIMEOUT_MS = 8000;
    private static final int SOCKET_IO_TIMEOUT_MS = 120_000;
    private static final int ACCEPT_BACKLOG = 8;
    private static final int MAX_HEADER_PEEK = 8192;

    private final Object lifecycleLock = new Object();
    private Mode mode = Mode.OFF;
    private String upstreamHost = "";
    private String lastBindFailure = "";
    private ServerSocket serverSocket;
    private Thread acceptThread;
    private final AtomicBoolean stopRequested = new AtomicBoolean(false);

    String lastBindFailure() {
        synchronized (lifecycleLock) {
            return lastBindFailure;
        }
    }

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

    /**
     * Probes whether this process can bind {@link #LOOPBACK_HOST}:{@link #LOOPBACK_PORT}.
     * Does not start the relay.
     */
    static boolean probeLoopbackBindOk() {
        ServerSocket probe = null;
        try {
            probe = new ServerSocket();
            probe.setReuseAddress(true);
            probe.bind(
                    new InetSocketAddress(InetAddress.getByName(LOOPBACK_HOST), LOOPBACK_PORT),
                    ACCEPT_BACKLOG);
            return true;
        } catch (Throwable t) {
            return false;
        } finally {
            if (probe != null) {
                try {
                    probe.close();
                } catch (Throwable ignored) {
                }
            }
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
            lastBindFailure = "";
            try {
                serverSocket = new ServerSocket();
                serverSocket.setReuseAddress(true);
                serverSocket.bind(
                        new InetSocketAddress(InetAddress.getByName(LOOPBACK_HOST), LOOPBACK_PORT),
                        ACCEPT_BACKLOG);
            } catch (Throwable t) {
                serverSocket = null;
                mode = Mode.OFF;
                lastBindFailure =
                        t.getClass().getSimpleName()
                                + (t.getMessage() != null && !t.getMessage().isEmpty()
                                        ? (":" + t.getMessage())
                                        : "");
                return false;
            }
            mode = desiredMode;
            upstreamHost = desiredMode == Mode.PASSTHROUGH ? host : "";
            acceptThread =
                    new Thread(
                            this::acceptLoop,
                            "AivsLoopbackRelay-" + desiredMode.name().toLowerCase(Locale.US));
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
            client.setTcpNoDelay(true);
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

    static final class UpstreamEndpoint {
        final String host;
        final int port;
        final boolean tls;

        UpstreamEndpoint(String host, int port, boolean tls) {
            this.host = host;
            this.port = port;
            this.tls = tls;
        }
    }

    static UpstreamEndpoint resolveUpstreamEndpoint(byte[] requestHead, String fallbackHost) {
        String host = normalizeUpstreamHost(fallbackHost);
        int port = 80;
        boolean tls = false;
        boolean websocketUpgrade = false;
        if (requestHead != null && requestHead.length > 0) {
            String text = new String(requestHead, StandardCharsets.ISO_8859_1);
            String[] lines = text.split("\r\n");
            if (lines.length > 0) {
                String requestLine = lines[0];
                String rl = requestLine.toUpperCase(Locale.US);
                if (rl.startsWith("CONNECT ")) {
                    String target = requestLine.length() > 8 ? requestLine.substring(8).trim() : "";
                    int sp = target.indexOf(' ');
                    if (sp > 0) {
                        target = target.substring(0, sp);
                    }
                    int colon = target.lastIndexOf(':');
                    if (colon > 0) {
                        host = normalizeUpstreamHost(target.substring(0, colon));
                        try {
                            port = Integer.parseInt(target.substring(colon + 1));
                        } catch (NumberFormatException ignored) {
                            port = 443;
                        }
                    }
                    tls = port == 443;
                }
            }
            String lower = text.toLowerCase(Locale.US);
            if (lower.contains("upgrade: websocket")) {
                websocketUpgrade = true;
            }
        }
        if (host.isEmpty()) {
            host = STOCK_HOST_FALLBACK;
        }
        if (websocketUpgrade) {
            tls = true;
            port = 443;
        }
        if (port <= 0) {
            port = tls ? 443 : 80;
        }
        return new UpstreamEndpoint(host, port, tls);
    }

    private static final String STOCK_HOST_FALLBACK = "speech.ai.xiaomi.com";

    private static void passthroughClient(Socket client, String upstreamHost) throws IOException {
        InputStream clientIn = client.getInputStream();
        OutputStream clientOut = client.getOutputStream();
        byte[] peek = readAtMost(clientIn, MAX_HEADER_PEEK);
        if (peek.length == 0) {
            return;
        }
        byte[] requestHead = rewriteLoopbackHttpHeaders(peek, upstreamHost);
        UpstreamEndpoint endpoint = resolveUpstreamEndpoint(peek, upstreamHost);
        Socket upstreamPlain = new Socket();
        upstreamPlain.connect(
                new InetSocketAddress(endpoint.host, endpoint.port), CONNECT_TIMEOUT_MS);
        upstreamPlain.setTcpNoDelay(true);
        upstreamPlain.setSoTimeout(SOCKET_IO_TIMEOUT_MS);
        Socket upstream = upstreamPlain;
        if (endpoint.tls) {
            SSLSocketFactory factory = (SSLSocketFactory) SSLSocketFactory.getDefault();
            SSLSocket ssl =
                    (SSLSocket)
                            factory.createSocket(
                                    upstreamPlain, endpoint.host, endpoint.port, true);
            ssl.startHandshake();
            upstream = ssl;
        }
        OutputStream upOut = upstream.getOutputStream();
        upOut.write(requestHead);
        upOut.flush();
        InputStream upIn = upstream.getInputStream();
        try {
            relayBidirectional(clientIn, clientOut, upIn, upOut);
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
        }
        quietlyClose(upstream);
    }

    private static void relayBidirectional(
            InputStream clientIn,
            OutputStream clientOut,
            InputStream upIn,
            OutputStream upOut)
            throws InterruptedException {
        Thread clientToUpstream =
                new Thread(() -> pumpQuietly(clientIn, upOut), "AivsRelay-c2u");
        Thread upstreamToClient =
                new Thread(() -> pumpQuietly(upIn, clientOut), "AivsRelay-u2c");
        clientToUpstream.setDaemon(true);
        upstreamToClient.setDaemon(true);
        clientToUpstream.start();
        upstreamToClient.start();
        clientToUpstream.join(SOCKET_IO_TIMEOUT_MS);
        upstreamToClient.join(SOCKET_IO_TIMEOUT_MS);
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
        int colon = h.indexOf(':');
        if (colon > 0) {
            h = h.substring(0, colon);
        }
        return h;
    }

    private static void pumpQuietly(InputStream in, OutputStream out) {
        try {
            pump(in, out);
        } catch (IOException ignored) {
        } finally {
            try {
                out.flush();
            } catch (IOException ignored) {
            }
        }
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