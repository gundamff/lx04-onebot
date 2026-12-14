package io.github.gundamff.lx04onebot;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketException;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Lightweight pure-Java ServerSocket HTTP/1.1 server for 老爱桌面 (io.github.gundamff.lx04onebot).
 *
 * Exposes the public LAN proactive announcement contract directly on the speaker APK
 * (default port 8876, avoiding PhoneBox :8765 and host serve :8875):
 *   GET  /v1/health
 *   POST /v1/show-orb
 *   POST /v1/speak
 *   POST /v1/stop
 *
 * Zero external dependencies and zero Android imports so it works cleanly with empty
 * app/build.gradle dependencies and can be exercised live over TCP on a desktop JVM.
 */
final class SpeakerHttpServer {
    private static final int MAX_HEADER_BYTES = 16 * 1024;
    private static final int MAX_BODY_BYTES = 256 * 1024;
    private static final int SOCKET_TIMEOUT_MS = 15_000;
    private static final int WORKER_THREADS = 4;

    private final String bindHost;
    private final int requestedPort;
    private final ProactiveSpeakCoordinator coordinator;
    private final Logger logger;
    private final MicControl micControl;
    private final ConfigControl configControl;

    /** In-process device-local config sync control (pure Java; zero Android imports). */
    interface ConfigControl {
        Map<String, Object> syncConfig(Map<String, Object> body, String clientIp);

        Map<String, Object> getConfigStatus(String clientIp);
    }

    /** In-process mic arm. Implemented by the service so this class stays free of Android imports. */
    interface MicControl {
        boolean arm(String startUrl, int epoch);

        void disarm(int epoch);

        void setCallRouteAllowed(boolean allowed, int epoch);

        /** On-device Doubao duplex (no host PCM relay). Default unsupported. */
        default boolean startNativeDuplex(Map<String, Object> body, int epoch) {
            return false;
        }

        default void stopNativeDuplex(int epoch) {
            disarm(epoch);
        }
    }

    private final Object lifecycleLock = new Object();
    private volatile boolean running = false;
    private ServerSocket serverSocket;
    private Thread acceptThread;
    private ExecutorService workers;

    interface Logger {
        void info(String msg);
        void warn(String msg);
    }

    SpeakerHttpServer(
            String bindHost,
            int port,
            ProactiveSpeakCoordinator coordinator,
            Logger logger
    ) {
        this(bindHost, port, coordinator, logger, null, null);
    }

    SpeakerHttpServer(
            String bindHost,
            int port,
            ProactiveSpeakCoordinator coordinator,
            Logger logger,
            MicControl micControl
    ) {
        this(bindHost, port, coordinator, logger, micControl, null);
    }

    SpeakerHttpServer(
            String bindHost,
            int port,
            ProactiveSpeakCoordinator coordinator,
            Logger logger,
            MicControl micControl,
            ConfigControl configControl
    ) {
        this.bindHost = (bindHost == null || bindHost.trim().isEmpty()) ? "0.0.0.0" : bindHost.trim();
        this.requestedPort = port;
        this.coordinator = coordinator;
        this.micControl = micControl;
        this.configControl = configControl;
        this.logger = logger != null ? logger : new Logger() {
            @Override public void info(String msg) {}
            @Override public void warn(String msg) {}
        };
    }

    boolean isRunning() {
        return running && serverSocket != null && !serverSocket.isClosed();
    }

    int getPort() {
        ServerSocket ss = serverSocket;
        if (ss != null && ss.isBound()) {
            return ss.getLocalPort();
        }
        return requestedPort;
    }

    void start() throws IOException {
        synchronized (lifecycleLock) {
            if (isRunning()) {
                return;
            }
            ServerSocket ss = new ServerSocket();
            ss.setReuseAddress(true);
            ss.bind(new InetSocketAddress(bindHost, requestedPort), 32);
            serverSocket = ss;
            running = true;

            final AtomicInteger workerIdx = new AtomicInteger(1);
            workers = Executors.newFixedThreadPool(WORKER_THREADS, new ThreadFactory() {
                @Override
                public Thread newThread(Runnable r) {
                    Thread t = new Thread(r, "lx04-api-worker-" + workerIdx.getAndIncrement());
                    t.setDaemon(true);
                    return t;
                }
            });

            acceptThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    acceptLoop(ss);
                }
            }, "lx04-api-accept-" + ss.getLocalPort());
            acceptThread.setDaemon(true);
            acceptThread.start();
            logger.info("SpeakerHttpServer listening on " + bindHost + ":" + ss.getLocalPort());
        }
    }

    void stop() {
        synchronized (lifecycleLock) {
            running = false;
            ServerSocket ss = serverSocket;
            serverSocket = null;
            if (ss != null) {
                try {
                    ss.close();
                } catch (IOException ignored) {
                }
            }
            ExecutorService pool = workers;
            workers = null;
            if (pool != null) {
                pool.shutdownNow();
            }
            Thread t = acceptThread;
            acceptThread = null;
            if (t != null) {
                t.interrupt();
            }
            logger.info("SpeakerHttpServer stopped");
        }
    }

    private void acceptLoop(ServerSocket ss) {
        while (running && !ss.isClosed()) {
            try {
                final Socket client = ss.accept();
                ExecutorService pool = workers;
                if (pool == null || pool.isShutdown()) {
                    closeQuietly(client);
                    break;
                }
                pool.execute(new Runnable() {
                    @Override
                    public void run() {
                        handleClient(client);
                    }
                });
            } catch (SocketException se) {
                if (running) {
                    logger.warn("SpeakerHttpServer accept socket error: " + se.getMessage());
                }
                break;
            } catch (IOException ioe) {
                if (running) {
                    logger.warn("SpeakerHttpServer accept failed: " + ioe.getMessage());
                }
            }
        }
    }

    private void handleClient(Socket socket) {
        try {
            socket.setSoTimeout(SOCKET_TIMEOUT_MS);
            BufferedInputStream in = new BufferedInputStream(socket.getInputStream());
            OutputStream out = socket.getOutputStream();

            String clientIp = "";
            if (socket.getInetAddress() != null) {
                clientIp = SpeakerApiContract.normalizeClientIp(socket.getInetAddress().getHostAddress());
            }

            ParsedRequest req;
            try {
                req = readHttpRequest(in);
            } catch (PayloadTooLargeException ptle) {
                writeJsonResponse(out, 413, errorBody("payload_too_large", ptle.getMessage()));
                return;
            } catch (BadRequestException bre) {
                writeJsonResponse(out, 400, errorBody("bad_request", bre.getMessage()));
                return;
            }
            if (req == null) {
                return;
            }

            if ("OPTIONS".equals(req.method)) {
                writeEmptyResponse(out, 204);
                return;
            }

            ProactiveSpeakCoordinator.ApiResponse apiResp = dispatch(req, clientIp);
            writeJsonResponse(out, apiResp.statusCode, apiResp.body);
        } catch (Throwable t) {
            logger.warn("SpeakerHttpServer request handling failed: " + t.getMessage());
            try {
                writeJsonResponse(
                        socket.getOutputStream(),
                        500,
                        errorBody("internal_error", t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName())
                );
            } catch (Throwable ignored) {
            }
        } finally {
            closeQuietly(socket);
        }
    }

    private ProactiveSpeakCoordinator.ApiResponse dispatch(ParsedRequest req, String clientIp) {
        String path = req.path;
        if (path.length() > 1 && path.endsWith("/")) {
            path = path.substring(0, path.length() - 1);
        }

        if (SpeakerApiContract.ROUTE_HEALTH.equals(path)) {
            if (!"GET".equals(req.method)) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        405, errorBody("method_not_allowed", "Use GET for " + path)
                );
            }
            return coordinator.handleHealth(clientIp);
        }

        if (SpeakerApiContract.ROUTE_SHOW_ORB.equals(path)) {
            if (!"POST".equals(req.method)) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        405, errorBody("method_not_allowed", "Use POST for " + path)
                );
            }
            try {
                Map<String, Object> body = MiniJson.parseObject(req.body);
                SpeakerApiContract.ShowOrbRequest parsed = SpeakerApiContract.ShowOrbRequest.fromJson(body);
                return coordinator.handleShowOrb(parsed, clientIp);
            } catch (IllegalArgumentException iae) {
                return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
            }
        }

        if (SpeakerApiContract.ROUTE_SPEAK.equals(path)) {
            if (!"POST".equals(req.method)) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        405, errorBody("method_not_allowed", "Use POST for " + path)
                );
            }
            try {
                Map<String, Object> body = MiniJson.parseObject(req.body);
                SpeakerApiContract.SpeakRequest parsed = SpeakerApiContract.SpeakRequest.fromJson(body);
                return coordinator.handleSpeak(parsed, clientIp);
            } catch (IllegalArgumentException iae) {
                return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
            }
        }

        if (SpeakerApiContract.ROUTE_STOP.equals(path)) {
            if (!"POST".equals(req.method)) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        405, errorBody("method_not_allowed", "Use POST for " + path)
                );
            }
            return coordinator.handleStop(clientIp);
        }

        if (SpeakerApiContract.ROUTE_REALTIME_MIC_START.equals(path)
                || SpeakerApiContract.ROUTE_REALTIME_MIC_STOP.equals(path)
                || SpeakerApiContract.ROUTE_REALTIME_MIC_CALL_ROUTE.equals(path)) {
            return dispatchRealtimeMic(req, path);
        }

        if (SpeakerApiContract.ROUTE_REALTIME_DUPLEX_START.equals(path)
                || SpeakerApiContract.ROUTE_REALTIME_DUPLEX_STOP.equals(path)) {
            return dispatchRealtimeDuplex(req, path);
        }

        if (SpeakerApiContract.ROUTE_CONFIG_SYNC.equals(path)
                || SpeakerApiContract.ROUTE_CONFIG_STATUS.equals(path)) {
            return dispatchConfig(req, path, clientIp);
        }

        return new ProactiveSpeakCoordinator.ApiResponse(
                404, errorBody("not_found", "Unknown route: " + path)
        );
    }

    private ProactiveSpeakCoordinator.ApiResponse dispatchConfig(
            ParsedRequest req,
            String path,
            String clientIp
    ) {
        if (configControl == null) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    503, errorBody("config_sync_unavailable", "Device config sync is not wired")
            );
        }
        if (SpeakerApiContract.ROUTE_CONFIG_STATUS.equals(path)) {
            if (!"GET".equals(req.method)) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        405, errorBody("method_not_allowed", "Use GET for " + path)
                );
            }
            try {
                Map<String, Object> status = configControl.getConfigStatus(clientIp);
                return new ProactiveSpeakCoordinator.ApiResponse(200, status);
            } catch (Throwable t) {
                logger.warn("SpeakerHttpServer config status failed err=" + t.getClass().getSimpleName());
                return new ProactiveSpeakCoordinator.ApiResponse(
                        500, errorBody("config_status_failed", t.getMessage() != null ? t.getMessage() : "failed")
                );
            }
        }
        if (!"POST".equals(req.method)) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    405, errorBody("method_not_allowed", "Use POST for " + path)
            );
        }
        Map<String, Object> body;
        try {
            body = MiniJson.parseObject(req.body == null || req.body.isEmpty() ? "{}" : req.body);
        } catch (IllegalArgumentException iae) {
            return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
        }
        try {
            // Never log req.body or secrets (api_key / access_key / system_prompt).
            Map<String, Object> status = configControl.syncConfig(body, clientIp);
            logger.info("SpeakerHttpServer config sync ok mode=" + status.get("conversation_mode")
                    + " provider=" + status.get("provider")
                    + " localWake=" + status.get("local_wake_enabled")
                    + " wakePolicy=" + status.get("wake_trigger_policy")
                    + " hasApiKey=" + status.get("has_api_key")
                    + " promptLen=" + status.get("prompt_len"));
            return new ProactiveSpeakCoordinator.ApiResponse(200, status);
        } catch (IllegalArgumentException iae) {
            return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
        } catch (Throwable t) {
            logger.warn("SpeakerHttpServer config sync failed err=" + t.getClass().getSimpleName());
            return new ProactiveSpeakCoordinator.ApiResponse(
                    500, errorBody("config_sync_failed", t.getMessage() != null ? t.getMessage() : "sync failed")
            );
        }
    }

    private ProactiveSpeakCoordinator.ApiResponse dispatchRealtimeDuplex(ParsedRequest req, String path) {
        if (!"POST".equals(req.method)) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    405, errorBody("method_not_allowed", "Use POST for " + path)
            );
        }
        if (micControl == null) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    503, errorBody("duplex_unavailable", "Realtime duplex control is not wired")
            );
        }
        Map<String, Object> body;
        try {
            body = MiniJson.parseObject(req.body == null || req.body.isEmpty() ? "{}" : req.body);
        } catch (IllegalArgumentException iae) {
            return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
        }
        int epoch = 0;
        Object epochRaw = body.get("mic_epoch");
        if (epochRaw instanceof Number) {
            epoch = ((Number) epochRaw).intValue();
        } else if (epochRaw != null) {
            try {
                epoch = Integer.parseInt(String.valueOf(epochRaw).trim());
            } catch (NumberFormatException ignored) {
                epoch = 0;
            }
        }
        if (SpeakerApiContract.ROUTE_REALTIME_DUPLEX_STOP.equals(path)) {
            logger.info("SpeakerHttpServer duplex stop req epoch=" + epoch);
            try {
                micControl.stopNativeDuplex(epoch);
            } catch (Throwable t) {
                logger.warn("SpeakerHttpServer duplex stop failed epoch=" + epoch
                        + " err=" + t.getClass().getSimpleName());
                return new ProactiveSpeakCoordinator.ApiResponse(
                        500, errorBody("duplex_stop_failed", t.getMessage() != null ? t.getMessage() : "stop failed")
                );
            }
            logger.info("SpeakerHttpServer duplex stop ok epoch=" + epoch);
            Map<String, Object> ok = new LinkedHashMap<>();
            ok.put("ok", true);
            ok.put("armed", false);
            ok.put("mic_epoch", epoch);
            return new ProactiveSpeakCoordinator.ApiResponse(200, ok);
        }
        Object rawPrompt = body.get("system_prompt");
        int promptLen = rawPrompt instanceof String ? ((String) rawPrompt).trim().length() : 0;
        logger.info("SpeakerHttpServer duplex start req epoch=" + epoch + " promptLen=" + promptLen);
        boolean started;
        try {
            started = micControl.startNativeDuplex(body, epoch);
        } catch (Throwable t) {
            logger.warn("SpeakerHttpServer duplex start failed epoch=" + epoch
                    + " err=" + t.getClass().getSimpleName());
            return new ProactiveSpeakCoordinator.ApiResponse(
                    500, errorBody("duplex_start_failed", t.getMessage() != null ? t.getMessage() : "start failed")
            );
        }
        logger.info("SpeakerHttpServer duplex start done epoch=" + epoch + " started=" + started);
        Map<String, Object> okStart = new LinkedHashMap<>();
        okStart.put("ok", started);
        okStart.put("armed", started);
        okStart.put("mic_epoch", epoch);
        return new ProactiveSpeakCoordinator.ApiResponse(started ? 200 : 409, okStart);
    }

    private ProactiveSpeakCoordinator.ApiResponse dispatchRealtimeMic(ParsedRequest req, String path) {
        if (!"POST".equals(req.method)) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    405, errorBody("method_not_allowed", "Use POST for " + path)
            );
        }
        if (micControl == null) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    503, errorBody("mic_control_unavailable", "Realtime mic control is not wired")
            );
        }
        Map<String, Object> body;
        try {
            body = MiniJson.parseObject(req.body == null || req.body.isEmpty() ? "{}" : req.body);
        } catch (IllegalArgumentException iae) {
            return new ProactiveSpeakCoordinator.ApiResponse(400, errorBody("invalid_request", iae.getMessage()));
        }
        int epoch = 0;
        Object epochRaw = body.get("mic_epoch");
        if (epochRaw instanceof Number) {
            epoch = ((Number) epochRaw).intValue();
        } else if (epochRaw != null) {
            try {
                epoch = Integer.parseInt(String.valueOf(epochRaw).trim());
            } catch (NumberFormatException ignored) {
                epoch = 0;
            }
        }
        if (SpeakerApiContract.ROUTE_REALTIME_MIC_STOP.equals(path)) {
            try {
                micControl.disarm(epoch);
            } catch (Throwable t) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        500, errorBody("mic_stop_failed", t.getMessage() != null ? t.getMessage() : "stop failed")
                );
            }
            Map<String, Object> ok = new LinkedHashMap<>();
            ok.put("ok", true);
            ok.put("armed", false);
            ok.put("mic_epoch", epoch);
            return new ProactiveSpeakCoordinator.ApiResponse(200, ok);
        }
        if (SpeakerApiContract.ROUTE_REALTIME_MIC_CALL_ROUTE.equals(path)) {
            Object allowRaw = body.get("allowed");
            boolean allowed = allowRaw == null || Boolean.parseBoolean(String.valueOf(allowRaw));
            try {
                micControl.setCallRouteAllowed(allowed, epoch);
            } catch (Throwable t) {
                return new ProactiveSpeakCoordinator.ApiResponse(
                        500,
                        errorBody(
                                "call_route_failed",
                                t.getMessage() != null ? t.getMessage() : "call-route failed"
                        )
                );
            }
            Map<String, Object> okRoute = new LinkedHashMap<>();
            okRoute.put("ok", true);
            okRoute.put("allowed", allowed);
            okRoute.put("mic_epoch", epoch);
            return new ProactiveSpeakCoordinator.ApiResponse(200, okRoute);
        }
        Object urlRaw = body.get("start_url");
        String startUrl = urlRaw == null ? "" : String.valueOf(urlRaw).trim();
        if (startUrl.isEmpty()) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    400, errorBody("invalid_request", "start_url is required")
            );
        }
        boolean armed;
        try {
            armed = micControl.arm(startUrl, epoch);
        } catch (Throwable t) {
            return new ProactiveSpeakCoordinator.ApiResponse(
                    500, errorBody("mic_start_failed", t.getMessage() != null ? t.getMessage() : "start failed")
            );
        }
        Map<String, Object> ok = new LinkedHashMap<>();
        ok.put("ok", armed);
        ok.put("armed", armed);
        ok.put("mic_epoch", epoch);
        return new ProactiveSpeakCoordinator.ApiResponse(armed ? 200 : 409, ok);
    }

    private static Map<String, Object> errorBody(String code, String detail) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", false);
        m.put("error", code);
        if (detail != null && !detail.isEmpty()) {
            m.put("detail", detail);
        }
        return m;
    }

    private static final class ParsedRequest {
        final String method;
        final String path;
        final String body;

        ParsedRequest(String method, String path, String body) {
            this.method = method;
            this.path = path;
            this.body = body;
        }
    }

    private static final class BadRequestException extends Exception {
        BadRequestException(String msg) {
            super(msg);
        }
    }

    private static final class PayloadTooLargeException extends Exception {
        PayloadTooLargeException(String msg) {
            super(msg);
        }
    }

    private static ParsedRequest readHttpRequest(BufferedInputStream in)
            throws IOException, BadRequestException, PayloadTooLargeException {
        String requestLine = readAsciiLine(in, MAX_HEADER_BYTES);
        if (requestLine == null) {
            return null;
        }
        while (requestLine.isEmpty()) {
            requestLine = readAsciiLine(in, MAX_HEADER_BYTES);
            if (requestLine == null) {
                return null;
            }
        }
        String[] parts = requestLine.split(" ");
        if (parts.length < 2) {
            throw new BadRequestException("Malformed HTTP request line");
        }
        String method = parts[0].trim().toUpperCase(Locale.US);
        String rawTarget = parts[1].trim();
        int qIdx = rawTarget.indexOf('?');
        String path = qIdx >= 0 ? rawTarget.substring(0, qIdx) : rawTarget;
        if (path.isEmpty()) {
            path = "/";
        }

        Map<String, String> headers = new LinkedHashMap<>();
        int headerBytes = requestLine.length();
        while (true) {
            String line = readAsciiLine(in, MAX_HEADER_BYTES - headerBytes);
            if (line == null || line.isEmpty()) {
                break;
            }
            headerBytes += line.length() + 2;
            if (headerBytes > MAX_HEADER_BYTES) {
                throw new BadRequestException("HTTP headers too large");
            }
            int colon = line.indexOf(':');
            if (colon > 0) {
                String name = line.substring(0, colon).trim().toLowerCase(Locale.US);
                String value = line.substring(colon + 1).trim();
                headers.put(name, value);
            }
        }

        String body = "";
        String te = headers.get("transfer-encoding");
        if (te != null && te.toLowerCase(Locale.US).contains("chunked")) {
            byte[] chunked = readChunkedBody(in, MAX_BODY_BYTES);
            body = new String(chunked, StandardCharsets.UTF_8);
        } else if (headers.containsKey("content-length")) {
            int len;
            try {
                len = Integer.parseInt(headers.get("content-length").trim());
            } catch (NumberFormatException nfe) {
                throw new BadRequestException("Invalid Content-Length");
            }
            if (len < 0) {
                throw new BadRequestException("Negative Content-Length");
            }
            if (len > MAX_BODY_BYTES) {
                throw new PayloadTooLargeException("Request body exceeds " + MAX_BODY_BYTES + " bytes");
            }
            if (len > 0) {
                byte[] buf = readExactBytes(in, len);
                body = new String(buf, StandardCharsets.UTF_8);
            }
        }
        return new ParsedRequest(method, path, body);
    }

    private static String readAsciiLine(InputStream in, int maxLen) throws IOException, BadRequestException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(128);
        int b;
        boolean any = false;
        while ((b = in.read()) != -1) {
            any = true;
            if (b == '\n') {
                break;
            }
            if (b != '\r') {
                if (buf.size() >= maxLen) {
                    throw new BadRequestException("HTTP header line too long");
                }
                buf.write(b);
            }
        }
        if (!any && buf.size() == 0) {
            return null;
        }
        return new String(buf.toByteArray(), StandardCharsets.ISO_8859_1);
    }

    private static byte[] readExactBytes(InputStream in, int len) throws IOException, BadRequestException {
        byte[] data = new byte[len];
        int offset = 0;
        while (offset < len) {
            int n = in.read(data, offset, len - offset);
            if (n < 0) {
                throw new BadRequestException("Unexpected EOF while reading request body");
            }
            offset += n;
        }
        return data;
    }

    private static byte[] readChunkedBody(InputStream in, int maxBytes)
            throws IOException, BadRequestException, PayloadTooLargeException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        while (true) {
            String sizeLine = readAsciiLine(in, 256);
            if (sizeLine == null) {
                throw new BadRequestException("Unexpected EOF in chunked body");
            }
            int semi = sizeLine.indexOf(';');
            String hex = (semi >= 0 ? sizeLine.substring(0, semi) : sizeLine).trim();
            int chunkSize;
            try {
                chunkSize = Integer.parseInt(hex, 16);
            } catch (NumberFormatException nfe) {
                throw new BadRequestException("Invalid chunk size: " + hex);
            }
            if (chunkSize < 0) {
                throw new BadRequestException("Negative chunk size");
            }
            if (chunkSize == 0) {
                // Consume trailing headers/blank line
                while (true) {
                    String trailer = readAsciiLine(in, 1024);
                    if (trailer == null || trailer.isEmpty()) {
                        break;
                    }
                }
                break;
            }
            if (out.size() + chunkSize > maxBytes) {
                throw new PayloadTooLargeException("Chunked body exceeds " + maxBytes + " bytes");
            }
            byte[] chunk = readExactBytes(in, chunkSize);
            out.write(chunk);
            readAsciiLine(in, 16); // consume trailing CRLF after chunk data
        }
        return out.toByteArray();
    }

    private static void writeJsonResponse(OutputStream out, int statusCode, Map<String, Object> bodyObj) throws IOException {
        byte[] payload = MiniJson.stringify(bodyObj).getBytes(StandardCharsets.UTF_8);
        String header = "HTTP/1.1 " + statusCode + " " + reasonPhrase(statusCode) + "\r\n"
                + "Content-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: " + payload.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "Access-Control-Allow-Origin: *\r\n"
                + "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
                + "Access-Control-Allow-Headers: Content-Type, Authorization\r\n"
                + "Connection: close\r\n"
                + "\r\n";
        out.write(header.getBytes(StandardCharsets.ISO_8859_1));
        out.write(payload);
        out.flush();
    }

    private static void writeEmptyResponse(OutputStream out, int statusCode) throws IOException {
        String header = "HTTP/1.1 " + statusCode + " " + reasonPhrase(statusCode) + "\r\n"
                + "Content-Length: 0\r\n"
                + "Access-Control-Allow-Origin: *\r\n"
                + "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
                + "Access-Control-Allow-Headers: Content-Type, Authorization\r\n"
                + "Connection: close\r\n"
                + "\r\n";
        out.write(header.getBytes(StandardCharsets.ISO_8859_1));
        out.flush();
    }

    private static String reasonPhrase(int code) {
        switch (code) {
            case 200: return "OK";
            case 204: return "No Content";
            case 400: return "Bad Request";
            case 404: return "Not Found";
            case 405: return "Method Not Allowed";
            case 409: return "Conflict";
            case 413: return "Payload Too Large";
            case 500: return "Internal Server Error";
            case 502: return "Bad Gateway";
            default: return "Status";
        }
    }

    private static void closeQuietly(Socket socket) {
        if (socket != null) {
            try {
                socket.close();
            } catch (IOException ignored) {
            }
        }
    }
}
