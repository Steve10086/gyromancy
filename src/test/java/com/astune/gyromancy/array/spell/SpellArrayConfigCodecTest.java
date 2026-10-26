package com.astune.gyromancy.array.spell;

import com.google.gson.JsonObject;
import com.mojang.serialization.JsonOps;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpellArrayConfigCodecTest {
    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", path);
    }

    @Test
    void nestedConfigRoundTrips() {
        SpellArrayConfig config = new SpellArrayConfig(6.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.5, SpellSymbolOrientation.RIGHT),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("fire"), 0.5, SpellSymbolOrientation.DOWN),
                        new SpellArrayNodeSpec.Group(List.of(
                                new SpellArrayNodeSpec.Rune(id("water"), 0.75,
                                        SpellSymbolOrientation.LEFT)))), 2.0)));

        JsonObject encoded = SpellArrayConfig.CODEC
                .encodeStart(JsonOps.INSTANCE, config)
                .getOrThrow(IllegalStateException::new)
                .getAsJsonObject();
        SpellArrayConfig decoded = SpellArrayConfig.CODEC
                .parse(JsonOps.INSTANCE, encoded)
                .getOrThrow(IllegalStateException::new);

        assertEquals(config, decoded);
        assertEquals(5, decoded.nodeCount());
        assertEquals(3, decoded.runeCount());
        assertInstanceOf(SpellArrayNodeSpec.Group.class, decoded.children().get(1));
        assertTrue(((SpellArrayNodeSpec.Group) decoded.children().get(1)).hasExplicitSize());
    }

    @Test
    void emptyObjectUsesDefaults() {
        SpellArrayConfig decoded = SpellArrayConfig.CODEC
                .parse(JsonOps.INSTANCE, new JsonObject())
                .getOrThrow(IllegalStateException::new);
        assertEquals(SpellArrayConfig.DEFAULT_ROOT_SIZE, decoded.rootSize());
        assertTrue(decoded.isEmpty());
    }

    @Test
    void invalidValuesAreClamped() {
        SpellArrayNodeSpec.Rune rune =
                new SpellArrayNodeSpec.Rune(null, -5.0, null);
        SpellArrayConfig config = new SpellArrayConfig(999.0, List.of(rune));

        assertEquals(SpellArrayConfig.MAX_ROOT_SIZE, config.rootSize());
        assertEquals(id("star"), rune.symbolId());
        assertEquals(SpellArrayNodeSpec.Rune.MIN_SIZE, rune.size());
        assertEquals(SpellSymbolOrientation.UP, rune.orientation());
    }

    @Test
    void groupSizeDefaultsToAutoAndClamps() {
        SpellArrayNodeSpec.Group auto = new SpellArrayNodeSpec.Group(List.of());
        assertEquals(SpellArrayNodeSpec.Group.AUTO_SIZE, auto.size());
        assertTrue(!auto.hasExplicitSize());

        SpellArrayNodeSpec.Group tiny = new SpellArrayNodeSpec.Group(List.of(), 0.01);
        assertEquals(SpellArrayNodeSpec.Group.MIN_SIZE, tiny.size());

        SpellArrayNodeSpec.Group huge = new SpellArrayNodeSpec.Group(List.of(), 99.0);
        assertEquals(SpellArrayNodeSpec.Group.MAX_SIZE, huge.size());

        SpellArrayNodeSpec.Group negative = new SpellArrayNodeSpec.Group(List.of(), -3.0);
        assertEquals(SpellArrayNodeSpec.Group.AUTO_SIZE, negative.size());

        SpellArrayNodeSpec.Group explicit = new SpellArrayNodeSpec.Group(List.of(), 2.0);
        assertTrue(explicit.hasExplicitSize());
        assertEquals(1.0, explicit.explicitRadius(), 1.0E-9);
        assertEquals(2.0, explicit.withSize(2.0).size(), 1.0E-9);
    }

    @Test
    void groupCircleSymbolDefaultsToPlainAndRoundTripsVariants() {
        SpellArrayNodeSpec.Group plain = new SpellArrayNodeSpec.Group(List.of());
        assertEquals(id("circle_outer"), plain.circleSymbolId());
        assertEquals(id("circle_outer"),
                new SpellArrayNodeSpec.Group(List.of(), 0.01).circleSymbolId());

        SpellArrayNodeSpec.Group variant = new SpellArrayNodeSpec.Group(
                List.of(), 2.0, id("outer_circle_2"));
        SpellArrayConfig config = new SpellArrayConfig(4.0, List.of(variant));
        JsonObject encoded = SpellArrayConfig.CODEC
                .encodeStart(JsonOps.INSTANCE, config)
                .getOrThrow(IllegalStateException::new)
                .getAsJsonObject();
        SpellArrayConfig decoded = SpellArrayConfig.CODEC
                .parse(JsonOps.INSTANCE, encoded)
                .getOrThrow(IllegalStateException::new);

        assertEquals(config, decoded);
        assertEquals(id("outer_circle_2"),
                ((SpellArrayNodeSpec.Group) decoded.children().getFirst()).circleSymbolId());
    }

    @Test
    void groupCodecKeepsAutoWhenSizeMissing() {
        SpellArrayConfig config = new SpellArrayConfig(4.0, List.of(
                new SpellArrayNodeSpec.Group(List.of(), 2.0),
                new SpellArrayNodeSpec.Group(List.of())));

        JsonObject encoded = SpellArrayConfig.CODEC
                .encodeStart(JsonOps.INSTANCE, config)
                .getOrThrow(IllegalStateException::new)
                .getAsJsonObject();
        SpellArrayConfig decoded = SpellArrayConfig.CODEC
                .parse(JsonOps.INSTANCE, encoded)
                .getOrThrow(IllegalStateException::new);

        assertEquals(config, decoded);
        assertTrue(((SpellArrayNodeSpec.Group) decoded.children().get(0)).hasExplicitSize());
        assertTrue(!((SpellArrayNodeSpec.Group) decoded.children().get(1)).hasExplicitSize());
    }

    @Test
    void orientationCycleFollowsCardinalOrder() {
        assertEquals(SpellSymbolOrientation.RIGHT, SpellSymbolOrientation.UP.next());
        assertEquals(SpellSymbolOrientation.DOWN, SpellSymbolOrientation.RIGHT.next());
        assertEquals(SpellSymbolOrientation.LEFT, SpellSymbolOrientation.DOWN.next());
        assertEquals(SpellSymbolOrientation.UP, SpellSymbolOrientation.LEFT.next());
    }
}
