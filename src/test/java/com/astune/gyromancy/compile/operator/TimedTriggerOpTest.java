package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.ArrayNodeCompiler;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.CompiledArray;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.block.RedstoneManaInfusedStoneBricksBlock;
import com.mojang.serialization.DynamicOps;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.nbt.NbtOps;
import net.minecraft.nbt.Tag;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TimedTriggerOpTest {

    @Test
    void compilesCurlAndBinarySecretTextDelayWithZeroOrMorePersistentChildren() {
        // secret_text_1 (1) + secret_text_3 (4) + secret_text_5 (16) = 21 ticks
        GroupNode bareTimer = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1, new BlockPos(1, 64, 1)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 2, new BlockPos(1, 64, 1))),
                new SymbolNode(glyph("secret_text_1", SymbolRole.PARAMETER_RUNE, 3, new BlockPos(1, 64, 1))),
                new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 4, new BlockPos(1, 64, 1))),
                new SymbolNode(glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 5, new BlockPos(1, 64, 1))));

        CompileResult<CompiledArray> bareResult = ArrayNodeCompiler.compile(bareTimer);
        @SuppressWarnings("unchecked")
        var bareSuccess = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, bareResult);
        TimedTriggerOp bareOp = assertInstanceOf(TimedTriggerOp.class, bareSuccess.value().root());
        assertEquals(21, bareOp.delayTicks());
        assertInstanceOf(PersistentOp.class, bareOp);
        assertInstanceOf(OnEntityTickOp.class, bareOp);
        assertInstanceOf(EntityPayloadContributor.class, bareOp);

        // With a nested PersistentOp child (FireProjectileOp)
        GroupNode childFire = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 10, new BlockPos(2, 64, 1)),
                new SymbolNode(glyph("fire", SymbolRole.CENTER_SYMBOL, 11, new BlockPos(2, 64, 1))));
        GroupNode wrapped = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 20, new BlockPos(1, 64, 1)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 21, new BlockPos(1, 64, 1))),
                new SymbolNode(glyph("secret_text_4", SymbolRole.PARAMETER_RUNE, 22, new BlockPos(1, 64, 1))),
                childFire);

        CompileResult<CompiledArray> wrappedResult = ArrayNodeCompiler.compile(wrapped);
        @SuppressWarnings("unchecked")
        var wrappedSuccess = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, wrappedResult);
        TimedTriggerOp wrappedOp = assertInstanceOf(TimedTriggerOp.class, wrappedSuccess.value().root());
        assertEquals(8, wrappedOp.delayTicks());
    }

    @Test
    void suppressesRedstoneBricksWhileDormantAndPreservesFireTickAcrossReload() {
        BlockPos timerPos = new BlockPos(5, 64, 5);
        PositionedGlyph rootCircle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1, timerPos);
        PositionedGlyph curl = glyph("curl", SymbolRole.PARAMETER_RUNE, 2, timerPos);
        PositionedGlyph delay = glyph("secret_text_5", SymbolRole.PARAMETER_RUNE, 3, timerPos); // 16 ticks
        GroupNode ast = group(rootCircle, new SymbolNode(curl), new SymbolNode(delay));

        @SuppressWarnings("unchecked")
        var success = (CompileResult.Success<CompiledArray>) assertInstanceOf(
                CompileResult.Success.class, ArrayNodeCompiler.compile(ast));
        TimedTriggerOp op = assertInstanceOf(TimedTriggerOp.class, success.value().root());

        // First activation at tick 0 -> fireTick = 16, dormant suppresses timerPos
        RuntimeHandle initial = op.activate(OpRuntimeContext.empty());
        String keyId = rootCircle.glyphUuid().toString();
        assertEquals(16L, initial.scratchData().get(TimedTriggerOp.FIRE_TICK_KEY_PREFIX + keyId));
        assertEquals(false, initial.scratchData().get(TimedTriggerOp.FIRED_KEY_PREFIX + keyId));

        ArrayObject activeBeforeFire = new ArrayObject(
                UUID.randomUUID(), rootCircle, success.value().boundGlyphs(), initial.scratchData());
        assertTrue(TimedTriggerOp.touchedBlockPositions(activeBeforeFire, true).isEmpty(),
                "Redstone brick must stay unpowered while TimedTriggerOp is still counting down");
        assertEquals(Set.of(timerPos),
                TimedTriggerOp.touchedBlockPositions(activeBeforeFire, false));

        // Simulate NBT save/reload via ArrayObject.CODEC
        Tag encoded = ArrayObject.CODEC.encodeStart(NbtOps.INSTANCE, activeBeforeFire).getOrThrow();
        ArrayObject reloaded = ArrayObject.CODEC.parse(NbtOps.INSTANCE, encoded).getOrThrow();
        assertEquals(16L, reloaded.scratchData().get(TimedTriggerOp.FIRE_TICK_KEY_PREFIX + keyId));
        assertEquals(false, reloaded.scratchData().get(TimedTriggerOp.FIRED_KEY_PREFIX + keyId));

        // Re-activating with the reloaded ArrayObject must keep the persisted fireTick=16 (not restart)
        // Simulate saved fireTick=100 while current gameTime=0 -> must preserve 100, not overwrite with 16!
        Map<String, Object> futureScratch = new HashMap<>(reloaded.scratchData());
        futureScratch.put(TimedTriggerOp.FIRE_TICK_KEY_PREFIX + keyId, 100L);
        ArrayObject midCountdown = new ArrayObject(
                reloaded.arrayId(), rootCircle, reloaded.boundGlyphs(), futureScratch);
        RuntimeHandle resumed = op.activate(OpRuntimeContext.empty().withArray(midCountdown, rootCircle));
        assertEquals(100L, resumed.scratchData().get(TimedTriggerOp.FIRE_TICK_KEY_PREFIX + keyId));
        assertEquals(false, resumed.scratchData().get(TimedTriggerOp.FIRED_KEY_PREFIX + keyId));

        // Once fired (dormant key removed), redstone brick lights up
        Map<String, Object> firedScratch = new HashMap<>(reloaded.scratchData());
        firedScratch.put(TimedTriggerOp.FIRED_KEY_PREFIX + keyId, true);
        firedScratch.remove(TimedTriggerOp.DORMANT_KEY_PREFIX + keyId);
        ArrayObject afterFire = new ArrayObject(
                reloaded.arrayId(), rootCircle, reloaded.boundGlyphs(), firedScratch);
        assertEquals(Set.of(timerPos),
                TimedTriggerOp.touchedBlockPositions(afterFire, true));
    }

    @Test
    void entityPayloadCodecPersistsElapsedTicksAndTriggeredFlag() {
        TimedTriggerOp original = assertInstanceOf(TimedTriggerOp.class,
                EntityPayloadCodecs.codec(TimedTriggerOp.ID).orElseThrow()
                        .parse(NbtOps.INSTANCE,
                                TimedTriggerOp.CODEC.encodeStart(NbtOps.INSTANCE,
                                        TimedTriggerOp.CODEC.parse(NbtOps.INSTANCE,
                                                buildPayloadTag(40, 17, false)).getOrThrow()).getOrThrow())
                        .getOrThrow());
        assertEquals(40, original.delayTicks());

        Tag roundTripped = TimedTriggerOp.CODEC.encodeStart(NbtOps.INSTANCE, original).getOrThrow();
        String repr = roundTripped.getAsString();
        assertTrue(repr.contains("delay_ticks:40"));
        assertTrue(repr.contains("elapsed_ticks:17"));
        assertFalse(repr.contains("triggered:1b"));
    }

    private static Tag buildPayloadTag(int delay, int elapsed, boolean triggered) {
        net.minecraft.nbt.CompoundTag tag = new net.minecraft.nbt.CompoundTag();
        tag.putInt("delay_ticks", delay);
        tag.putInt("elapsed_ticks", elapsed);
        tag.putBoolean("triggered", triggered);
        return tag;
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
