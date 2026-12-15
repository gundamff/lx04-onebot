package io.github.gundamff.lx04onebot;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Pure-Java parser for realtime provider tool-call events.
 *
 * Vendors (notably Doubao Seeduplex) do not all carry {@code name},
 * {@code call_id}, and {@code arguments} at the top level of
 * {@code response.function_call_arguments.done}. Some nest them under
 * {@code item}, {@code function_call}, {@code data}, {@code payload}, or use
 * camelCase keys. This parser searches top-level fields first and then nested
 * objects breadth-first (bounded depth) without relying on {@code org.json}.
 */
final class RealtimeToolCallParser {
    private static final int MAX_DEPTH = 6;
    private static final String[] NAME_KEYS = {
            "name", "tool_name", "toolName", "function_name", "functionName"
    };
    private static final String[] CALL_ID_KEYS = {
            "call_id", "callId", "tool_call_id", "toolCallId"
    };
    private static final String[] CALL_ID_FALLBACK_KEYS = {
            "item_id", "itemId", "id"
    };
    private static final String[] ARGUMENT_KEYS = {
            "arguments", "args", "input", "raw_arguments", "rawArguments", "parameters"
    };
    private static final String[] NESTED_PRIORITY_KEYS = {
            "item", "function_call", "functionCall", "function", "tool_call", "toolCall",
            "data", "payload", "response", "message", "body"
    };

    static final class Parsed {
        final String name;
        final String callId;
        final String arguments;

        Parsed(String name, String callId, String arguments) {
            this.name = name == null ? "" : name.trim();
            this.callId = callId == null ? "" : callId.trim();
            this.arguments = arguments == null ? "" : arguments.trim();
        }

        boolean hasIdentity() {
            return !name.isEmpty() || !callId.isEmpty();
        }
    }

    private RealtimeToolCallParser() {
    }

    static Parsed parse(String rawJson) {
        if (rawJson == null || rawJson.trim().isEmpty()) {
            return new Parsed("", "", "");
        }
        try {
            Object parsed = MiniJson.parseValue(rawJson);
            if (!(parsed instanceof Map)) {
                return new Parsed("", "", "");
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> root = (Map<String, Object>) parsed;
            return parseMap(root);
        } catch (Throwable ignored) {
            return new Parsed("", "", "");
        }
    }

    static Parsed parseMap(Map<String, Object> root) {
        if (root == null || root.isEmpty()) {
            return new Parsed("", "", "");
        }
        String name = findInMap(root, NAME_KEYS, false);
        String callId = findInMap(root, CALL_ID_KEYS, false);
        String arguments = findInMap(root, ARGUMENT_KEYS, true);

        if (name.isEmpty() || callId.isEmpty() || arguments.isEmpty()) {
            List<Map<String, Object>> nested = collectNestedMaps(root);
            for (Map<String, Object> object : nested) {
                if (name.isEmpty()) {
                    name = findInMap(object, NAME_KEYS, false);
                }
                if (callId.isEmpty()) {
                    callId = findInMap(object, CALL_ID_KEYS, false);
                }
                if (arguments.isEmpty()) {
                    arguments = findInMap(object, ARGUMENT_KEYS, true);
                }
            }
            if (callId.isEmpty()) {
                callId = findInMap(root, new String[]{"item_id", "itemId"}, false);
            }
            if (callId.isEmpty()) {
                for (Map<String, Object> object : nested) {
                    callId = findInMap(object, CALL_ID_FALLBACK_KEYS, false);
                    if (!callId.isEmpty()) {
                        break;
                    }
                }
            }
        }
        return new Parsed(name, callId, arguments);
    }

    /** Returns only key names (never values), for safe timeline diagnostics. */
    static String describeKeys(String rawJson) {
        if (rawJson == null || rawJson.trim().isEmpty()) {
            return "";
        }
        try {
            Object parsed = MiniJson.parseValue(rawJson);
            if (!(parsed instanceof Map)) {
                return "";
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> root = (Map<String, Object>) parsed;
            Set<String> keys = new LinkedHashSet<>();
            collectKeyNames(root, keys, 0);
            StringBuilder sb = new StringBuilder();
            for (String key : keys) {
                if (sb.length() > 0) {
                    sb.append(',');
                }
                sb.append(key);
            }
            return sb.toString();
        } catch (Throwable ignored) {
            return "";
        }
    }

    private static String findInMap(Map<String, Object> map, String[] keys, boolean allowStructured) {
        if (map == null || map.isEmpty()) {
            return "";
        }
        for (String key : keys) {
            if (!map.containsKey(key)) {
                continue;
            }
            String value = stringValue(map.get(key), allowStructured);
            if (!value.isEmpty()) {
                return value;
            }
        }
        return "";
    }

    private static String stringValue(Object value, boolean allowStructured) {
        if (value == null) {
            return "";
        }
        if (value instanceof String) {
            return ((String) value).trim();
        }
        if (value instanceof Number || value instanceof Boolean) {
            return String.valueOf(value).trim();
        }
        if (allowStructured && (value instanceof Map || value instanceof List)) {
            try {
                return MiniJson.stringify(value).trim();
            } catch (Throwable ignored) {
                return "";
            }
        }
        return "";
    }

    private static List<Map<String, Object>> collectNestedMaps(Map<String, Object> root) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (String key : NESTED_PRIORITY_KEYS) {
            if (!root.containsKey(key)) {
                continue;
            }
            collectMapsFromValue(root.get(key), out, 1);
        }
        for (Map.Entry<String, Object> entry : root.entrySet()) {
            boolean alreadyPriority = false;
            for (String key : NESTED_PRIORITY_KEYS) {
                if (key.equals(entry.getKey())) {
                    alreadyPriority = true;
                    break;
                }
            }
            if (!alreadyPriority) {
                collectMapsFromValue(entry.getValue(), out, 1);
            }
        }
        return out;
    }

    private static void collectMapsFromValue(Object value, List<Map<String, Object>> out, int depth) {
        if (value == null || depth > MAX_DEPTH) {
            return;
        }
        if (value instanceof Map) {
            @SuppressWarnings("unchecked")
            Map<String, Object> map = (Map<String, Object>) value;
            out.add(map);
            for (Map.Entry<String, Object> entry : map.entrySet()) {
                collectMapsFromValue(entry.getValue(), out, depth + 1);
            }
        } else if (value instanceof List) {
            for (Object item : (List<?>) value) {
                collectMapsFromValue(item, out, depth + 1);
            }
        }
    }

    private static void collectKeyNames(Map<String, Object> map, Set<String> keys, int depth) {
        if (map == null || depth > 2) {
            return;
        }
        for (Map.Entry<String, Object> entry : map.entrySet()) {
            String key = entry.getKey();
            if (key != null && !key.isEmpty() && keys.size() < 32) {
                keys.add(key);
            }
            Object value = entry.getValue();
            if (value instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> child = (Map<String, Object>) value;
                collectKeyNames(child, keys, depth + 1);
            } else if (value instanceof List) {
                for (Object item : (List<?>) value) {
                    if (item instanceof Map) {
                        @SuppressWarnings("unchecked")
                        Map<String, Object> child = (Map<String, Object>) item;
                        collectKeyNames(child, keys, depth + 1);
                    }
                }
            }
        }
    }
}
