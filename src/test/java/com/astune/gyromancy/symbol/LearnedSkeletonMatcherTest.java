package com.astune.gyromancy.symbol;

import com.astune.gyromancy.registry.ModSymbols;
import com.astune.gyromancy.util.GeometryUtils;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class LearnedSkeletonMatcherTest {
    @Test
    void recognizesGameTemplatesWithTheDefaultMatchers() throws Exception {
        var symbols = ModSymbols.symbols().stream().filter(rune -> !(rune instanceof SecretTextSymbol)).toList();
        var legacyCircle = CircleOuterSymbol.INSTANCE.id();
        var registry = SkeletonMatcher.getInstance();
        registry.init();
        var bank = registry.templateImages(id -> !legacyCircle.equals(id));
        try (var matcher = LearnedSkeletonMatcher.openForTest()) {
            for (var symbol : symbols) {
                boolean circle = legacyCircle.equals(symbol.id());
                var pattern = TemplateLoader.load(symbol.resourcePath());
                var input = circle ? pattern : GeometryUtils.cropToForeground(pattern);
                var actual = LearnedSkeletonMatcher.recognize(input, registry);
                assertFalse(actual.isEmpty(), symbol.name());
                assertEquals(symbol.id(), actual.getFirst().templateId(), symbol.name());
                var expected = circle
                        ? registry.recognize(input).stream().filter(m -> legacyCircle.equals(m.templateId())).toList()
                        : LearnedSkeletonMatcher.acceptedMatches(matcher.evaluate(input, bank), id -> 0.);
                assertEquals(expected, actual, symbol.name());
            }
        }
    }

    @Test
    void supportsPerTemplateVerifierMarginsAndTheOriginalThresholdConstructor() {
        var defaults = new SkeletonMatcher.SoftThresholds(.7, .55, .7, .7, .4);
        var adjusted = new SkeletonMatcher.SoftThresholds(.7, .55, .7, .7, .4, 1.);
        assertEquals(0., defaults.verifierMargin());
        assertEquals(defaults.edit(), adjusted.edit());
        var ratings = List.of(
                new LearnedSkeletonMatcher.Rated(id("wind"), false, 0f, 1f, .5f),
                new LearnedSkeletonMatcher.Rated(id("wind"), true, 90f, 1f, 1.5f),
                new LearnedSkeletonMatcher.Rated(id("star"), false, 0f, 1f, .5f),
                new LearnedSkeletonMatcher.Rated(id("dark"), false, 0f, 1f, -.5f));
        var matches = LearnedSkeletonMatcher.acceptedMatches(ratings,
                id -> id.equals(id("star")) ? adjusted.verifierMargin() : defaults.verifierMargin());
        assertEquals(List.of(id("wind")), matches.stream().map(SkeletonMatcher.Match::templateId).toList());
        assertEquals(90f, matches.getFirst().rotationDegrees());
    }

    private static ResourceLocation id(String name) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", name);
    }
}
