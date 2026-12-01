package com.resilientcore.domain;

import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class JsonTest {
    @Test
    void writesDeterministicJsonInInsertionOrder() {
        Map<String, Object> value = Json.object();
        value.put("b", 2L);
        value.put("a", "x");
        value.put("list", List.of(1L, true, "s"));
        value.put("nested", Map.of());
        assertEquals("{\"b\":2,\"a\":\"x\",\"list\":[1,true,\"s\"],\"nested\":{}}", Json.write(value));
    }

    @Test
    void escapesJsonStrings() {
        assertEquals("\"a\\\"b\\\\c\\nd\\te\"", Json.write("a\"b\\c\nd\te"));
    }

    @Test
    void roundTripsObjectsAndArrays() {
        String text = "{\"x\":1,\"y\":[{\"z\":\"v\"},null,true]}";
        Map<String, Object> parsed = Json.asObject(Json.parse(text));
        assertEquals(1L, Json.asLong(parsed.get("x")));
        assertEquals("v", Json.asString(Json.asObject(Json.asList(parsed.get("y")).get(0)).get("z")));
        assertEquals(text, Json.write(parsed));
    }

    @Test
    void rejectsNonIntegralMoneyNumbers() {
        assertThrows(Json.ParseException.class, () -> Json.parse("1.5"));
        assertThrows(Json.ParseException.class, () -> Json.parse("{\"a\":1} trailing"));
    }
}
