package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;

class LoopOpLogicTest {
    @Test
    void concurrentCapUsesTheLowestElementRatio() {
        double[] available = new double[ElementType.COUNT];
        available[ElementType.MANA.ordinal()] = 100.0;
        available[ElementType.FIRE.ordinal()] = 30.0;
        double[] cost = new double[ElementType.COUNT];
        cost[ElementType.MANA.ordinal()] = 10.0;
        cost[ElementType.FIRE.ordinal()] = 10.0;

        assertEquals(6, LoopOp.concurrentCap(
                new ManaElements(available), new DummyOp(new ManaElements(cost))));
    }

    @Test
    void concurrentCapIsAtLeastOne() {
        double[] available = new double[ElementType.COUNT];
        available[ElementType.MANA.ordinal()] = 1.0;
        double[] cost = new double[ElementType.COUNT];
        cost[ElementType.MANA.ordinal()] = 20.0;

        assertEquals(1, LoopOp.concurrentCap(
                new ManaElements(available), new DummyOp(new ManaElements(cost))));
    }

    @Test
    void intervalUsesSizeGapWithinFiveToFortyTicks() {
        assertEquals(40, LoopOp.maxIntervalTicks(10.0, 0.0));
        assertEquals(23, LoopOp.maxIntervalTicks(10.0, 5.0));
        assertEquals(5, LoopOp.maxIntervalTicks(10.0, 0.01));
    }

    @Test
    void instantLifetimeEndsAtItsConfiguredTick() {
        assertEquals(true, EntityEffectOp.instantAlive(100L, 105L, 10));
        assertEquals(false, EntityEffectOp.instantAlive(100L, 110L, 10));
        assertEquals(false, EntityEffectOp.instantAlive(100L, 99L, 10));
    }

    private static final class DummyOp implements PersistentOp {
        private final ManaElements cost;

        private DummyOp(ManaElements cost) {
            this.cost = cost;
        }

        @Override
        public ResourceLocation id() {
            return ResourceLocation.fromNamespaceAndPath("gyromancy", "test_loop_child");
        }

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
            return 0xFFFFFFFF;
        }

        @Override
        public ManaElements getCost() {
            return cost;
        }

        @Override
        public RuntimeHandle activate(OpRuntimeContext ctx) {
            return new RuntimeHandle(Map.of());
        }

        @Override
        public void deactivate(OpRuntimeContext ctx, Map<String, Object> scratchData) {
        }
    }
}
