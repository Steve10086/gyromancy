package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.CircleOuterSymbol;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.UUID;

/** Pure configured spell-array geometry, independent of canvas pixels and materials. */
public record SpellArrayModel(double outerCircleSize, List<Glyph> glyphs) {
    public static final double INFINITE_MANA = 1.0E12;

    @FunctionalInterface
    public interface SymbolResolver {
        SymbolTemplate resolve(ResourceLocation symbolId);
    }

    /** A configured glyph's semantic identity and normalized surface geometry. */
    public record Glyph(UUID uuid,
                        ResourceLocation symbolId,
                        SymbolRole role,
                        double frontX,
                        double frontY,
                        double length,
                        double width,
                        double minX,
                        double maxX,
                        double minY,
                        double maxY,
                        ManaElements manaElements) {}

    public SpellArrayModel {
        glyphs = List.copyOf(glyphs);
    }

    public List<UUID> preOrderGlyphs() {
        return glyphs.stream().map(Glyph::uuid).toList();
    }

    public static SpellArrayModel create(SpellArrayConfig config, SymbolResolver resolver) {
        if (config.isEmpty()) {
            throw new IllegalArgumentException("Spell array config has no children");
        }

        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        double outerCircleSize = root.radius() * 2.0;
        List<Glyph> glyphs = new ArrayList<>();
        appendGroup(root, 0.0, 0.0, outerCircleSize, resolver, glyphs);
        return new SpellArrayModel(outerCircleSize, glyphs);
    }

    private static void appendGroup(SpellArrayLayout.PlacedGroup group,
                                    double centerU,
                                    double centerV,
                                    double outerCircleSize,
                                    SymbolResolver resolver,
                                    List<Glyph> glyphs) {
        double radius = group.radius();
        glyphs.add(new Glyph(
                UUID.randomUUID(),
                CircleOuterSymbol.INSTANCE.id(),
                SymbolRole.OUTER_CIRCLE,
                SpellSymbolOrientation.UP.frontX(),
                SpellSymbolOrientation.UP.frontY(),
                radius * 2.0,
                radius * 2.0,
                0.5 + (centerU - radius) / outerCircleSize,
                0.5 + (centerU + radius) / outerCircleSize,
                0.5 - (centerV + radius) / outerCircleSize,
                0.5 - (centerV - radius) / outerCircleSize,
                infiniteMana()));

        for (SpellArrayLayout.PlacedNode child : group.children()) {
            double childU = centerU + child.centerU();
            double childV = centerV + child.centerV();
            if (child instanceof SpellArrayLayout.PlacedGroup nested) {
                appendGroup(nested, childU, childV, outerCircleSize, resolver, glyphs);
            } else if (child instanceof SpellArrayLayout.PlacedRune rune) {
                appendRune(rune, childU, childV, outerCircleSize, resolver, glyphs);
            }
        }
    }

    private static void appendRune(SpellArrayLayout.PlacedRune rune,
                                   double centerU,
                                   double centerV,
                                   double outerCircleSize,
                                   SymbolResolver resolver,
                                   List<Glyph> glyphs) {
        SymbolTemplate template = resolver.resolve(rune.spec().symbolId());
        if (template == null) return;

        double size = rune.spec().size();
        glyphs.add(new Glyph(
                UUID.randomUUID(),
                rune.spec().symbolId(),
                template.defaultRole(),
                rune.spec().orientation().frontX(),
                rune.spec().orientation().frontY(),
                size,
                size,
                0.5 + (centerU - size * 0.5) / outerCircleSize,
                0.5 + (centerU + size * 0.5) / outerCircleSize,
                0.5 - (centerV + size * 0.5) / outerCircleSize,
                0.5 - (centerV - size * 0.5) / outerCircleSize,
                infiniteMana()));
    }

    private static ManaElements infiniteMana() {
        double[] values = new double[ManaElements.SLOT_COUNT];
        Arrays.fill(values, INFINITE_MANA);
        return new ManaElements(values);
    }
}
