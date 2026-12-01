package com.resilientcore.domain;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal deterministic JSON reader/writer used for every evidence artifact.
 *
 * <p>Writing preserves the iteration order of maps and lists so that canonical documents are
 * byte-stable across implementations. Reading returns {@link Long} for integral numbers,
 * {@link Double} for other numbers, {@link LinkedHashMap} for objects and {@link ArrayList} for
 * arrays.</p>
 */
public final class Json {
    private Json() {
    }

    public static String write(Object value) {
        StringBuilder builder = new StringBuilder(256);
        writeValue(builder, value);
        return builder.toString();
    }

    private static void writeValue(StringBuilder builder, Object value) {
        if (value == null) {
            builder.append("null");
            return;
        }
        if (value instanceof String text) {
            writeString(builder, text);
            return;
        }
        if (value instanceof Boolean flag) {
            builder.append(flag ? "true" : "false");
            return;
        }
        if (value instanceof Number number) {
            if (number instanceof Double || number instanceof Float) {
                double asDouble = number.doubleValue();
                if (asDouble == Math.rint(asDouble) && !Double.isInfinite(asDouble)) {
                    builder.append((long) asDouble);
                } else {
                    builder.append(asDouble);
                }
            } else {
                builder.append(number.longValue());
            }
            return;
        }
        if (value instanceof Map<?, ?> map) {
            builder.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                if (!first) {
                    builder.append(',');
                }
                first = false;
                writeString(builder, String.valueOf(entry.getKey()));
                builder.append(':');
                writeValue(builder, entry.getValue());
            }
            builder.append('}');
            return;
        }
        if (value instanceof Iterable<?> iterable) {
            builder.append('[');
            boolean first = true;
            for (Object item : iterable) {
                if (!first) {
                    builder.append(',');
                }
                first = false;
                writeValue(builder, item);
            }
            builder.append(']');
            return;
        }
        if (value instanceof Object[] array) {
            builder.append('[');
            for (int index = 0; index < array.length; index++) {
                if (index > 0) {
                    builder.append(',');
                }
                writeValue(builder, array[index]);
            }
            builder.append(']');
            return;
        }
        throw new IllegalArgumentException("cannot serialize " + value.getClass().getName());
    }

    public static void writeString(StringBuilder builder, String text) {
        builder.append('"');
        for (int index = 0; index < text.length(); index++) {
            char character = text.charAt(index);
            switch (character) {
                case '"' -> builder.append("\\\"");
                case '\\' -> builder.append("\\\\");
                case '\n' -> builder.append("\\n");
                case '\r' -> builder.append("\\r");
                case '\t' -> builder.append("\\t");
                default -> {
                    if (character < 0x20) {
                        builder.append(String.format("\\u%04x", (int) character));
                    } else {
                        builder.append(character);
                    }
                }
            }
        }
        builder.append('"');
    }

    public static Map<String, Object> object() {
        return new LinkedHashMap<>();
    }

    public static Object parse(String text) {
        Parser parser = new Parser(text);
        Object value = parser.parseValue();
        parser.skipWhitespace();
        if (!parser.atEnd()) {
            throw new ParseException("trailing content at " + parser.position());
        }
        return value;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asObject(Object value) {
        if (value instanceof Map<?, ?> map) {
            return (Map<String, Object>) map;
        }
        throw new ParseException("expected object but found " + describe(value));
    }

    @SuppressWarnings("unchecked")
    public static List<Object> asList(Object value) {
        if (value instanceof List<?> list) {
            return (List<Object>) list;
        }
        throw new ParseException("expected array but found " + describe(value));
    }

    public static String asString(Object value) {
        if (value instanceof String text) {
            return text;
        }
        throw new ParseException("expected string but found " + describe(value));
    }

    public static String stringOrNull(Object value) {
        return value == null ? null : asString(value);
    }

    public static long asLong(Object value) {
        if (value instanceof Long number) {
            return number;
        }
        if (value instanceof Integer number) {
            return number.longValue();
        }
        throw new ParseException("expected integer but found " + describe(value));
    }

    public static int asInt(Object value) {
        return Math.toIntExact(asLong(value));
    }

    public static boolean asBoolean(Object value) {
        if (value instanceof Boolean flag) {
            return flag;
        }
        throw new ParseException("expected boolean but found " + describe(value));
    }

    private static String describe(Object value) {
        return value == null ? "null" : value.getClass().getSimpleName();
    }

    public static final class ParseException extends RuntimeException {
        public ParseException(String message) {
            super(message);
        }
    }

    private static final class Parser {
        private final String text;
        private int index;

        Parser(String text) {
            this.text = text;
        }

        int position() {
            return index;
        }

        boolean atEnd() {
            return index >= text.length();
        }

        void skipWhitespace() {
            while (index < text.length()) {
                char character = text.charAt(index);
                if (character == ' ' || character == '\n' || character == '\r' || character == '\t') {
                    index++;
                } else {
                    break;
                }
            }
        }

        Object parseValue() {
            skipWhitespace();
            if (atEnd()) {
                throw new ParseException("unexpected end of input");
            }
            char character = text.charAt(index);
            return switch (character) {
                case '{' -> parseObject();
                case '[' -> parseArray();
                case '"' -> parseString();
                case 't' -> parseLiteral("true", Boolean.TRUE);
                case 'f' -> parseLiteral("false", Boolean.FALSE);
                case 'n' -> parseLiteral("null", null);
                default -> parseNumber();
            };
        }

        private Object parseLiteral(String literal, Object value) {
            if (!text.startsWith(literal, index)) {
                throw new ParseException("invalid literal at " + index);
            }
            index += literal.length();
            return value;
        }

        private Map<String, Object> parseObject() {
            Map<String, Object> result = new LinkedHashMap<>();
            index++;
            skipWhitespace();
            if (peek() == '}') {
                index++;
                return result;
            }
            while (true) {
                skipWhitespace();
                String key = parseString();
                skipWhitespace();
                expect(':');
                Object value = parseValue();
                result.put(key, value);
                skipWhitespace();
                char character = next();
                if (character == '}') {
                    return result;
                }
                if (character != ',') {
                    throw new ParseException("expected ',' or '}' at " + (index - 1));
                }
            }
        }

        private List<Object> parseArray() {
            List<Object> result = new ArrayList<>();
            index++;
            skipWhitespace();
            if (peek() == ']') {
                index++;
                return result;
            }
            while (true) {
                result.add(parseValue());
                skipWhitespace();
                char character = next();
                if (character == ']') {
                    return result;
                }
                if (character != ',') {
                    throw new ParseException("expected ',' or ']' at " + (index - 1));
                }
            }
        }

        private String parseString() {
            expect('"');
            StringBuilder builder = new StringBuilder();
            while (true) {
                char character = next();
                if (character == '"') {
                    return builder.toString();
                }
                if (character != '\\') {
                    builder.append(character);
                    continue;
                }
                char escape = next();
                switch (escape) {
                    case '"' -> builder.append('"');
                    case '\\' -> builder.append('\\');
                    case '/' -> builder.append('/');
                    case 'b' -> builder.append('\b');
                    case 'f' -> builder.append('\f');
                    case 'n' -> builder.append('\n');
                    case 'r' -> builder.append('\r');
                    case 't' -> builder.append('\t');
                    case 'u' -> {
                        String hex = text.substring(index, index + 4);
                        index += 4;
                        builder.append((char) Integer.parseInt(hex, 16));
                    }
                    default -> throw new ParseException("invalid escape at " + index);
                }
            }
        }

        private Long parseNumber() {
            int start = index;
            if (peek() == '-') {
                index++;
            }
            while (!atEnd() && Character.isDigit(text.charAt(index))) {
                index++;
            }
            if (!atEnd() && text.charAt(index) == '.') {
                throw new ParseException("non-integral number at " + start);
            }
            if (!atEnd() && (text.charAt(index) == 'e' || text.charAt(index) == 'E')) {
                throw new ParseException("exponent number at " + start);
            }
            return Long.parseLong(text.substring(start, index));
        }

        private char peek() {
            if (atEnd()) {
                throw new ParseException("unexpected end of input");
            }
            return text.charAt(index);
        }

        private char next() {
            if (atEnd()) {
                throw new ParseException("unexpected end of input");
            }
            return text.charAt(index++);
        }

        private void expect(char expected) {
            char actual = next();
            if (actual != expected) {
                throw new ParseException("expected '" + expected + "' at " + (index - 1));
            }
        }
    }
}
