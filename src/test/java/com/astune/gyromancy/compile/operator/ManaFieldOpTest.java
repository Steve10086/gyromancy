package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.element.ElementConcentrations;
import com.astune.gyromancy.api.element.ElementEquilibriumSource;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.ArrayNodeCompiler;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.CompiledArray;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.OptionalLong;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ManaFieldOpTest {

    @Test
    void compilesManaPlusCurlWithoutAndWithShapeSubgroup() {
        BlockPos origin = new BlockPos(0, 64, 0);
        GroupNode bare = group(
                glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1, origin),
                new SymbolNode(glyph("mana", SymbolRole.CENTER_SYMBOL, 2, origin)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 3, origin)));

        CompileResult<CompiledArray> bareResult = ArrayNodeCompiler.compile(bare);
        @SuppressWarnings("unchecked")
        var bareSuccess = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, bareResult);
        ManaFieldOp bareOp = assertInstanceOf(ManaFieldOp.class, bareSuccess.value().root());
        assertEquals(ManaFieldOp.ID, bareOp.id());
        assertEquals(20.0, bareOp.getCost().at(ElementType.MANA));
        assertNull(bareOp.shape());

        GroupNode shape = group(
                glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 10, origin),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 11, origin)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 12, origin)),
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 13, origin),
                        new SymbolNode(glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 14, origin))),
                group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 15, origin),
                        new SymbolNode(glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 16, origin))),
                group(glyph("outer_circle_2", SymbolRole.OUTER_CIRCLE, 17, origin),
                        new SymbolNode(glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 18, origin))));

        GroupNode shaped = group(
                glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 20, origin),
                new SymbolNode(glyph("mana", SymbolRole.CENTER_SYMBOL, 21, origin)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 22, origin)),
                shape);

        CompileResult<CompiledArray> shapedResult = ArrayNodeCompiler.compile(shaped);
        @SuppressWarnings("unchecked")
        var shapedSuccess = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, shapedResult);
        ManaFieldOp shapedOp = assertInstanceOf(ManaFieldOp.class, shapedSuccess.value().root());
        assertNotNull(shapedOp.shape());
    }

    @Test
    void doesNotConflictWithManaProjectileOrTimedTrigger() {
        BlockPos origin = new BlockPos(0, 64, 0);
        GroupNode manaBall = group(
                glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1, origin),
                new SymbolNode(glyph("mana", SymbolRole.CENTER_SYMBOL, 2, origin)));
        @SuppressWarnings("unchecked")
        var manaBallOk = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, ArrayNodeCompiler.compile(manaBall));
        assertEquals(ResourceLocation.fromNamespaceAndPath("gyromancy", "mana_projectile"),
                manaBallOk.value().root().id());

        GroupNode timer = group(
                glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 3, origin),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 4, origin)),
                new SymbolNode(glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 5, origin)));
        @SuppressWarnings("unchecked")
        var timerOk = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, ArrayNodeCompiler.compile(timer));
        assertInstanceOf(TimedTriggerOp.class, timerOk.value().root());
    }

    @Test
    void manaExemptionFormulaAndDecayCeilingBehaveCorrectly() {
        // Formula: 100000 * (1 - exp(-average_mana)), strictly in [0, 100000)
        assertEquals(0L, ManaFieldOp.exemptionCapForAverageMana(0.0));
        assertEquals(0L, ManaFieldOp.exemptionCapForAverageMana(-1.0));
        assertEquals((long) Math.floor(100_000.0 * (1.0 - Math.exp(-0.5))),
                ManaFieldOp.exemptionCapForAverageMana(0.5));
        assertEquals((long) Math.floor(100_000.0 * (1.0 - Math.exp(-1.0))),
                ManaFieldOp.exemptionCapForAverageMana(1.0));
        assertTrue(ManaFieldOp.exemptionCapForAverageMana(100.0) <= 100_000L);

        long defaultMana = 110L;
        long cap = ManaFieldOp.exemptionCapForAverageMana(1.0); // ~63,212

        // At or below cap: zero natural decay
        assertEquals(50_000L, ElementConcentrations.decayValue(50_000L, defaultMana, cap));
        assertEquals(cap, ElementConcentrations.decayValue(cap, defaultMana, cap));

        // Above cap: decays normally, never undershooting cap
        long above = 200_000L;
        long decayed = ElementConcentrations.decayValue(above, defaultMana, cap);
        assertTrue(decayed < above && decayed >= cap);
        // Just barely above cap: clamps cleanly to cap instead of dropping below
        assertEquals(cap, ElementConcentrations.decayValue(cap + 1L, defaultMana, cap));

        // Below-equilibrium recovery remains active
        long lowMana = 30L;
        assertEquals(
                ElementConcentrations.decayValue(lowMana, defaultMana),
                ElementConcentrations.decayValue(lowMana, defaultMana, cap));

        // ManaElements total & single helpers
        ManaElements mixed = ManaElements.single(ElementType.MANA, 120.0)
                .plus(ManaElements.single(ElementType.FIRE, 80.0));
        assertEquals(200.0, mixed.total(), 1e-9);
        assertEquals(120.0, mixed.at(ElementType.MANA), 1e-9);

        // Default ElementEquilibriumSource has 0 exemption
        ElementEquilibriumSource defaultSource = new ElementEquilibriumSource() {
            @Override public List<BlockPos> equilibriumPositions() { return List.of(); }
            @Override public OptionalLong equilibriumAt(BlockPos pos, ElementType element) { return OptionalLong.empty(); }
        };
        assertEquals(0L, defaultSource.decayExemptionAt(BlockPos.ZERO, ElementType.MANA));
    }

    private static GroupNode group(PositionedGlyph boundary, ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id, BlockPos pos) {
        return new PositionedGlyph(
                UUID.fromString("00000000-0000-0000-0000-" + String.format("%012d", id)),
                id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                0.9F,
                role,
                new Vec3(1.0, 0.0, 0.0),
                2.0,
                1.0,
                pos,
                0.0, 4.0, 0.0, 4.0,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)));
    }
}
