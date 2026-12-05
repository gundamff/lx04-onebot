package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.util.Log;
import android.webkit.WebView;

import org.json.JSONObject;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Scanner;

/**
 * After mode-2 wake, capture one utterance via platform SpeechRecognizer and POST /api/chat.
 * Updates orb captions through evaluateJavascript.
 */
public final class WakeSpeechHelper {
    private static final String TAG = "Lx04WakeSpeech";
    private static SpeechRecognizer recognizer;
    private static boolean listening;

    private WakeSpeechHelper() {}

    public static synchronized void stop(Context ctx) {
        try {
            if (recognizer != null) {
                recognizer.cancel();
                recognizer.destroy();
            }
        } catch (Throwable ignored) {
        }
        recognizer = null;
        listening = false;
    }

    public static synchronized void start(
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String serviceUrl
    ) {
        stop(activity);
        uiHandler.post(() -> {
            try {
                if (!SpeechRecognizer.isRecognitionAvailable(activity)) {
                    Log.w(TAG, "SpeechRecognizer unavailable");
                    return;
                }
                recognizer = SpeechRecognizer.createSpeechRecognizer(activity);
                recognizer.setRecognitionListener(new RecognitionListener() {
                    @Override public void onReadyForSpeech(Bundle params) {
                        listening = true;
                        eval(webView, uiHandler, "listening", "我在听…", "");
                    }
                    @Override public void onBeginningOfSpeech() {}
                    @Override public void onRmsChanged(float rmsdB) {
                        final float lvl = Math.max(0f, Math.min(1f, (rmsdB + 2f) / 10f));
                        uiHandler.post(() -> {
                            if (webView == null) return;
                            webView.evaluateJavascript(
                                    "(function(){var w=document.getElementById('orbFallbackWave');if(!w)return;"
                                            + "w.classList.remove('is-quiet');w.dataset.waveActive='true';w.dataset.waveSource='mic';"
                                            + "var bars=w.querySelectorAll('.fallback-wave-bar');"
                                            + "for(var i=0;i<bars.length;i++){bars[i].style.transform='scaleY('+"
                                            + "Math.max(0.2,(" + lvl + "+Math.random()*0.35)).toFixed(2)+')';}})();",
                                    null);
                        });
                    }
                    @Override public void onBufferReceived(byte[] buffer) {}
                    @Override public void onEndOfSpeech() { listening = false; }
                    @Override public void onError(int error) {
                        listening = false;
                        Log.w(TAG, "onError=" + error);
                    }
                    @Override public void onResults(Bundle results) {
                        listening = false;
                        ArrayList<String> list = results != null
                                ? results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION) : null;
                        if (list == null || list.isEmpty()) return;
                        final String text = list.get(0);
                        eval(webView, uiHandler, "thinking", text, text);
                        postChat(activity, webView, uiHandler, serviceUrl, text);
                    }
                    @Override public void onPartialResults(Bundle partialResults) {
                        ArrayList<String> list = partialResults != null
                                ? partialResults.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION) : null;
                        if (list == null || list.isEmpty()) return;
                        eval(webView, uiHandler, "listening", list.get(0), list.get(0));
                    }
                    @Override public void onEvent(int eventType, Bundle params) {}
                });
                Intent ri = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                ri.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                ri.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN");
                ri.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
                ri.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3);
                recognizer.startListening(ri);
            } catch (Throwable t) {
                Log.e(TAG, "start failed", t);
            }
        });
    }

    private static void eval(WebView webView, Handler uiHandler, String state, String subtitle, String userLine) {
        if (webView == null) return;
        final String st = state == null ? "idle" : state.replace("'", "\\'");
        final String sub = safe(subtitle);
        final String user = safe(userLine);
        uiHandler.post(() -> webView.evaluateJavascript(
                "(function(){try{"
                        + "if(window.Lx04WebApp&&Lx04WebApp.setOrbState){Lx04WebApp.setOrbState('" + st + "','" + sub + "',{enteredNew:false});}"
                        + "var u=document.getElementById('orbUserLine');var a=document.getElementById('orbAiLine');"
                        + "if(u){if('" + user + "'){u.textContent='" + user + "';u.removeAttribute('hidden');}}"
                        + "if(a&&'" + sub + "'){a.textContent='" + sub + "';a.removeAttribute('hidden');}"
                        + "}catch(e){}})();",
                null));
    }

    private static String safe(String s) {
        if (s == null) return "";
        return s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ").replace("\r", "");
    }

    private static void postChat(
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String serviceUrl,
            final String text
    ) {
        new Thread(() -> {
            HttpURLConnection conn = null;
            try {
                String base = serviceUrl;
                if (base == null || base.trim().isEmpty()) base = BuildConfig.DEFAULT_UI_URL;
                base = base.trim();
                if (base.endsWith("/")) base = base.substring(0, base.length() - 1);
                URL url = new URL(base + "/api/chat");
                conn = (HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(90000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                byte[] body = ("{\"text\":" + JSONObject.quote(text) + ",\"play_on_host_speaker\":false}").getBytes("UTF-8");
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body);
                }
                int code = conn.getResponseCode();
                java.io.InputStream in = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream();
                String resp = "";
                if (in != null) {
                    Scanner sc = new Scanner(in, "UTF-8").useDelimiter("\\A");
                    resp = sc.hasNext() ? sc.next() : "";
                    sc.close();
                }
                String reply = text;
                try {
                    JSONObject o = new JSONObject(resp);
                    if (o.has("reply_text")) reply = o.optString("reply_text", text);
                } catch (Throwable ignored) {
                }
                eval(webView, uiHandler, "speaking", reply, text);
            } catch (Throwable t) {
                Log.e(TAG, "postChat failed", t);
                eval(webView, uiHandler, "error", "请求失败", text);
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "lx04-wake-chat").start();
    }
}