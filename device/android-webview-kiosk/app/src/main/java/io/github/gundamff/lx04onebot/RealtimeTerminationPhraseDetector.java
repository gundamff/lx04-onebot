package io.github.gundamff.lx04onebot;

import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Detects short spoken termination cues in a realtime user transcript, e.g.
 * "没事了" / "结束吧" / "停止吧" / "再见". Pure Java so it is JVM-testable.
 *
 * Only whole short utterances composed of termination tokens match; sentences
 * that incidentally contain a token (e.g. "帮我查一下怎么停止蓝牙") do not.
 */
final class RealtimeTerminationPhraseDetector {
    private static final Pattern PUNCTUATION = Pattern.compile(
            "[\\s\\p{Punct}，。！？、；：\"'“”‘’（）()【】\\[\\]…~～·]");
    private static final Pattern FILLER_PARTICLES = Pattern.compile("[啊呀哈呗嘛哦啦]");
    private static final Pattern LEADING_WAKE = Pattern.compile("^(?:小爱同学|小爱小爱|小爱)");
    private static final Pattern TERMINATION = Pattern.compile(
            "^(?:(?:没事了?吧?|结束了?吧?|停止吧?|退出吧?|再见|拜拜|不用了?吧?"
                    + "|取消吧?|挂断吧?|挂了?吧?|先这样吧?|先这样了?|就这样吧?|就这样了?"
                    + "|好了|行了|到此为止|结束对话吧?|停止对话吧?)+)(?:谢谢你?)?$");
    private static final int MAX_REASONABLE_LENGTH = 20;

    private RealtimeTerminationPhraseDetector() {
    }

    static boolean isTerminationPhrase(String rawText) {
        if (rawText == null) {
            return false;
        }
        String norm = rawText.trim().toLowerCase(Locale.ROOT);
        if (norm.isEmpty()) {
            return false;
        }
        norm = PUNCTUATION.matcher(norm).replaceAll("");
        norm = LEADING_WAKE.matcher(norm).replaceFirst("");
        norm = FILLER_PARTICLES.matcher(norm).replaceAll("");
        if (norm.isEmpty() || norm.length() > MAX_REASONABLE_LENGTH) {
            return false;
        }
        return TERMINATION.matcher(norm).matches();
    }
}
