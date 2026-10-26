package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.symbol.CircleOuterSymbol;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class SpellArrayModelTest {
    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", path);
    }

    @Test
    void childCircleVariantIsPreservedInTheModel() {
        SpellArrayConfig config = new SpellArrayConfig(8.0, List.of(
                new SpellArrayNodeSpec.Group(List.of(), 2.0, id("outer_circle_2"))));

        SpellArrayModel model = SpellArrayModel.create(config, symbol -> null);

        assertEquals(2, model.glyphs().size());
        assertEquals(CircleOuterSymbol.INSTANCE.id(), model.glyphs().getFirst().symbolId());
        assertEquals(id("outer_circle_2"), model.glyphs().get(1).symbolId());
    }
}
