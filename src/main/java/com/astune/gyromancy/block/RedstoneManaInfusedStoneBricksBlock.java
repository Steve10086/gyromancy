package com.astune.gyromancy.block;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasDataHolder;
import com.astune.painter.block.CanvasBlockEntity;
import com.astune.painter.network.SyncCanvasPacket;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.StateDefinition;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.block.state.properties.BooleanProperty;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.Collection;
import java.util.HashSet;
import java.util.Optional;
import java.util.Set;

/**
 * Redstone-infused variant of {@link ManaInfusedStoneBricksBlock}. When any
 * rune painted on this block belongs to an active compiled magic array, the
 * block emits a full level-15 redstone signal.
 */
public class RedstoneManaInfusedStoneBricksBlock extends ManaInfusedStoneBricksBlock {
    public static final BooleanProperty POWERED = BlockStateProperties.POWERED;
    public static final int ACTIVE_REDSTONE_SIGNAL = 15;

    public RedstoneManaInfusedStoneBricksBlock() {
        super(defaultProperties());
        registerDefaultState(defaultBlockState().setValue(POWERED, false));
    }

    @Override
    protected void createBlockStateDefinition(StateDefinition.Builder<Block, BlockState> builder) {
        super.createBlockStateDefinition(builder);
        builder.add(POWERED);
    }

    @Override
    protected boolean isSignalSource(BlockState state) {
        return true;
    }

    @Override
    protected int getSignal(BlockState state, BlockGetter level, BlockPos pos, Direction direction) {
        return state.getValue(POWERED) ? ACTIVE_REDSTONE_SIGNAL : 0;
    }

    @Override
    protected int getDirectSignal(BlockState state, BlockGetter level, BlockPos pos, Direction direction) {
        return state.getValue(POWERED) ? ACTIVE_REDSTONE_SIGNAL : 0;
    }

    /** Collects all world block positions touched by the supplied array's glyphs. */
    public static Set<BlockPos> touchedBlockPositions(ArrayObject array) {
        Set<BlockPos> positions = new HashSet<>();
        if (array == null) return positions;
        collectGlyphPositions(array.rootCircleGlyph(), positions);
        for (PositionedGlyph glyph : array.allBoundGlyphs()) {
            collectGlyphPositions(glyph, positions);
        }
        return positions;
    }

    private static void collectGlyphPositions(PositionedGlyph glyph, Set<BlockPos> out) {
        if (glyph == null || glyph.sourceCanvasId().isPresent()) return;
        for (PixelPos pixel : glyph.pixels()) {
            out.add(pixel.pos().immutable());
        }
    }

    /** Recomputes powered state for every redstone brick touched by {@code array}. */
    public static void syncForArray(ServerLevel level, ArrayObject array) {
        if (level == null || array == null) return;
        syncPositions(level, touchedBlockPositions(array));
    }

    /** Updates powered state on every candidate position according to currently active arrays. */
    public static void syncPositions(ServerLevel level, Collection<BlockPos> positions) {
        if (level == null || positions == null || positions.isEmpty()) return;
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        Set<BlockPos> activePositions = new HashSet<>();
        for (ArrayObject active : manager.getAllArrayObjs()) {
            activePositions.addAll(touchedBlockPositions(active));
        }
        for (BlockPos pos : positions) {
            if (!level.isLoaded(pos)) continue;
            setPoweredIfRedstoneBrick(level, pos, activePositions.contains(pos));
        }
    }

    public static void setPoweredIfRedstoneBrick(ServerLevel level, BlockPos pos, boolean powered) {
        BlockState worldState = level.getBlockState(pos);
        BlockEntity be = level.getBlockEntity(pos);
        if (be instanceof CanvasBlockEntity canvasBE) {
            BlockState mimicked = canvasBE.getMimickedState();
            if (mimicked == null || !(mimicked.getBlock() instanceof RedstoneManaInfusedStoneBricksBlock)) {
                return;
            }
            if (mimicked.getValue(POWERED) == powered) return;
            BlockState updatedMimicked = mimicked.setValue(POWERED, powered);
            canvasBE.setMimickedState(updatedMimicked);
            canvasBE.setChanged();
            if (be instanceof CanvasDataHolder holder) {
                CanvasData data = holder.painter$getCanvasData();
                if (data != null) {
                    PacketDistributor.sendToPlayersTrackingChunk(
                            level, new ChunkPos(pos),
                            new SyncCanvasPacket(pos, data, Optional.of(updatedMimicked), false));
                }
            }
            notifyRedstoneNeighbors(level, pos, worldState.getBlock());
            return;
        }
        if (worldState.getBlock() instanceof RedstoneManaInfusedStoneBricksBlock
                && worldState.getValue(POWERED) != powered) {
            level.setBlock(pos, worldState.setValue(POWERED, powered), Block.UPDATE_ALL);
            notifyRedstoneNeighbors(level, pos, worldState.getBlock());
        }
    }

    private static void notifyRedstoneNeighbors(ServerLevel level, BlockPos pos, Block block) {
        level.updateNeighborsAt(pos, block);
        for (Direction dir : Direction.values()) {
            level.updateNeighborsAt(pos.relative(dir), block);
        }
    }
}
