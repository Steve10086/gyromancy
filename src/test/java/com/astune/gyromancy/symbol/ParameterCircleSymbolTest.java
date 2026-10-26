package com.astune.gyromancy.symbol;

import com.astune.gyromancy.array.compile.opfactory.OpFactoryMarkers;
import com.astune.gyromancy.registry.ModSymbols;
import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ParameterCircleSymbolTest {
    private static final String DIR = "/assets/gyromancy/textures/symbol/";

    @Test
    void indexedCirclesAreRegisteredAndRecognizedUniquely() {
        Set<String> names = ModSymbols.symbols().stream()
                .map(Symbol::name)
                .collect(Collectors.toSet());
        assertTrue(names.containsAll(Set.of(
                "circle_outer", "outer_circle_1", "outer_circle_2", "outer_circle_3")));

        SkeletonMatcher.getInstance().init();
        for (String name : Set.of(
                "circle_outer", "outer_circle_1", "outer_circle_2", "outer_circle_3")) {
            List<SkeletonMatcher.Match> matches = SkeletonMatcher.getInstance()
                    .recognize(TemplateLoader.load(DIR + name + ".png"));
            assertTrue(!matches.isEmpty(), name + " was not recognized");
            assertEquals(name, matches.getFirst().templateId().getPath());
        }
    }

    @Test
    void markerOrdinalsMatchSymbolIds() {
        assertEquals(0, OpFactoryMarkers.ordinalOf(id("circle_outer")));
        assertEquals(1, OpFactoryMarkers.ordinalOf(id("outer_circle_1")));
        assertEquals(2, OpFactoryMarkers.ordinalOf(id("outer_circle_2")));
        assertEquals(3, OpFactoryMarkers.ordinalOf(id("outer_circle_3")));
        assertEquals(-1, OpFactoryMarkers.ordinalOf(id("arrow")));
    }

    private static net.minecraft.resources.ResourceLocation id(String path) {
        return net.minecraft.resources.ResourceLocation.fromNamespaceAndPath("gyromancy", path);
    }
}
