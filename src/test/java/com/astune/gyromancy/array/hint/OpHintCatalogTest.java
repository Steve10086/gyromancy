package com.astune.gyromancy.array.hint;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class OpHintCatalogTest {
    @Test
    void modifierRunesKeepSpecificChildOperators() {
        CompiledOp fireball = new StubOp(
                ResourceLocation.fromNamespaceAndPath("gyromancy", "fireball"));
        CompiledOp windField = new StubOp(
                ResourceLocation.fromNamespaceAndPath("gyromancy", "wind_field"));

        assertEquals(3, OpHintCatalog.modifierRunes(fireball).size());
        assertEquals(3, OpHintCatalog.modifierRunes(windField).size());
    }

    private record StubOp(ResourceLocation id) implements CompiledOp {
        @Override
        public PositionedGlyph boundary() {
            return null;
        }

        @Override
        public List<OpInput> inputs() {
            return List.of();
        }

        @Override
        public int color() {
            return 0;
        }
    }
}
