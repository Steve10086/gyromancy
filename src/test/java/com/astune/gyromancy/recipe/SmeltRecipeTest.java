package com.astune.gyromancy.recipe;

import com.astune.gyromancy.api.element.ElementType;
import com.google.gson.JsonParser;
import com.mojang.serialization.JsonOps;
import org.junit.jupiter.api.Test;

import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SmeltRecipeTest {
    @Test
    void elementRangeSupportsMinOnlyMaxOnlyAndBoundedIntervals() {
        var minOnly = new SmeltRecipe.ElementRange(ElementType.EARTH, Optional.of(1000.0), Optional.empty());
        assertFalse(minOnly.matches(999.9));
        assertTrue(minOnly.matches(1000.0));
        assertTrue(minOnly.matches(5000.0));

        var maxOnly = new SmeltRecipe.ElementRange(ElementType.WATER, Optional.empty(), Optional.of(500.0));
        assertTrue(maxOnly.matches(-100.0));
        assertTrue(maxOnly.matches(500.0));
        assertFalse(maxOnly.matches(500.1));

        var bounded = new SmeltRecipe.ElementRange(ElementType.FIRE, Optional.of(200.0), Optional.of(800.0));
        assertFalse(bounded.matches(199.9));
        assertTrue(bounded.matches(200.0));
        assertTrue(bounded.matches(500.0));
        assertTrue(bounded.matches(800.0));
        assertFalse(bounded.matches(800.1));
    }

    @Test
    void elementRangeRejectsInvalidBounds() {
        assertThrows(IllegalArgumentException.class,
                () -> new SmeltRecipe.ElementRange(ElementType.EARTH, Optional.empty(), Optional.empty()));
        assertThrows(IllegalArgumentException.class,
                () -> new SmeltRecipe.ElementRange(ElementType.EARTH, Optional.of(1000.0), Optional.of(500.0)));
        assertThrows(IllegalArgumentException.class,
                () -> new SmeltRecipe.ElementRange(ElementType.EARTH, Optional.of(Double.NaN), Optional.empty()));
    }

    @Test
    void matchesAllRangesRequiresEveryConfiguredConstraint() {
        List<SmeltRecipe.ElementRange> ranges = List.of(
                new SmeltRecipe.ElementRange(ElementType.EARTH, Optional.of(1000.0), Optional.empty()),
                new SmeltRecipe.ElementRange(ElementType.WATER, Optional.empty(), Optional.of(100.0)),
                new SmeltRecipe.ElementRange(ElementType.FIRE, Optional.of(500.0), Optional.of(2000.0))
        );
        Map<ElementType, Double> levels = new EnumMap<>(ElementType.class);
        levels.put(ElementType.EARTH, 1200.0);
        levels.put(ElementType.WATER, 50.0);
        levels.put(ElementType.FIRE, 1000.0);

        assertTrue(SmeltRecipe.ElementRange.matchesAll(ranges, e -> levels.getOrDefault(e, 0.0)));

        levels.put(ElementType.WATER, 150.0);
        assertFalse(SmeltRecipe.ElementRange.matchesAll(ranges, e -> levels.getOrDefault(e, 0.0)));

        assertTrue(SmeltRecipe.ElementRange.matchesAll(List.of(), e -> 0.0));
    }

    @Test
    void elementRangeCodecParsesJsonDefinitions() {
        var json = JsonParser.parseString("""
                [
                  { "element": "earth", "min": 1000 },
                  { "element": "water", "max": 250 },
                  { "element": "fire", "min": 500, "max": 1500 }
                ]
                """);
        var decoded = SmeltRecipe.ElementRange.CODEC.listOf()
                .parse(JsonOps.INSTANCE, json)
                .getOrThrow();

        assertEquals(3, decoded.size());
        assertEquals(ElementType.EARTH, decoded.get(0).element());
        assertEquals(Optional.of(1000.0), decoded.get(0).min());
        assertEquals(Optional.empty(), decoded.get(0).max());

        assertEquals(ElementType.WATER, decoded.get(1).element());
        assertEquals(Optional.empty(), decoded.get(1).min());
        assertEquals(Optional.of(250.0), decoded.get(1).max());

        assertEquals(ElementType.FIRE, decoded.get(2).element());
        assertEquals(Optional.of(500.0), decoded.get(2).min());
        assertEquals(Optional.of(1500.0), decoded.get(2).max());
    }
}
