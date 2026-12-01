package com.astune.gyromancy.block;

import com.astune.gyromancy.array.MagicArrayDetector;
import com.astune.gyromancy.registry.ModDataComponents;
import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasDataHolder;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.PixelMatrix;
import com.astune.painter.block.CanvasBlockEntity;
import com.astune.painter.event.ServerCanvasUpdateEvent;
import com.astune.painter.network.CanvasAction;
import com.astune.painter.network.SyncCanvasPacket;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Mirror;
import net.minecraft.world.level.block.Rotation;
import net.minecraft.world.level.block.SoundType;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockBehaviour;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.StateDefinition;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.block.state.properties.DirectionProperty;
import net.minecraft.world.level.block.state.properties.NoteBlockInstrument;
import net.minecraft.world.level.material.MapColor;
import net.minecraft.world.level.storage.loot.LootParams;
import net.minecraft.world.level.storage.loot.parameters.LootContextParams;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.network.PacketDistributor;
import org.jetbrains.annotations.Nullable;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * Mana-infused stone bricks that preserve painted Pigmentum canvas strokes when
 * mined, clear compiled glyph/symbol marks on drop, rotate stored strokes with
 * the block's horizontal facing when placed, and fire a canvas update on place.
 */
public class ManaInfusedStoneBricksBlock extends Block {
    public static final DirectionProperty FACING = BlockStateProperties.HORIZONTAL_FACING;

    public ManaInfusedStoneBricksBlock() {
        this(defaultProperties());
    }

    protected ManaInfusedStoneBricksBlock(Properties properties) {
        super(properties);
        registerDefaultState(stateDefinition.any().setValue(FACING, Direction.NORTH));
    }

    protected static Properties defaultProperties() {
        return BlockBehaviour.Properties.of()
                .mapColor(MapColor.STONE)
                .instrument(NoteBlockInstrument.BASEDRUM)
                .requiresCorrectToolForDrops()
                .strength(1.5F, 6.0F)
                .sound(SoundType.STONE);
    }

    @Override
    protected void createBlockStateDefinition(StateDefinition.Builder<Block, BlockState> builder) {
        builder.add(FACING);
    }

    @Override
    public BlockState getStateForPlacement(BlockPlaceContext context) {
        return defaultBlockState().setValue(FACING, context.getHorizontalDirection().getOpposite());
    }

    @Override
    protected BlockState rotate(BlockState state, Rotation rotation) {
        return state.setValue(FACING, rotation.rotate(state.getValue(FACING)));
    }

    @Override
    protected BlockState mirror(BlockState state, Mirror mirror) {
        return state.rotate(mirror.getRotation(state.getValue(FACING)));
    }

    @Override
    protected List<ItemStack> getDrops(BlockState state, LootParams.Builder builder) {
        List<ItemStack> drops = super.getDrops(state, builder);
        BlockEntity blockEntity = builder.getOptionalParameter(LootContextParams.BLOCK_ENTITY);
        if (!(blockEntity instanceof CanvasDataHolder holder)) {
            return drops;
        }
        CanvasData data = holder.painter$getCanvasData();
        if (data == null || data.isEmpty()) {
            return drops;
        }
        CanvasData cleaned = stripGlyphMarks(data);
        if (cleaned.isEmpty()) {
            return drops;
        }
        Direction facing = state.hasProperty(FACING) ? state.getValue(FACING) : Direction.NORTH;
        CanvasData normalized = rotateCanvasData(cleaned, clockwiseSteps(facing, Direction.NORTH));
        StoredCanvasData stored = StoredCanvasData.fromCanvasData(normalized);
        if (stored.isEmpty()) {
            return drops;
        }
        for (ItemStack drop : drops) {
            if (drop.is(asItem())) {
                drop.set(ModDataComponents.STORED_CANVAS.get(), stored);
            }
        }
        return drops;
    }

    @Override
    public void setPlacedBy(Level level, BlockPos pos, BlockState state,
                            @Nullable LivingEntity placer, ItemStack stack) {
        super.setPlacedBy(level, pos, state, placer, stack);
        if (!(level instanceof ServerLevel serverLevel)) return;

        StoredCanvasData stored = stack.get(ModDataComponents.STORED_CANVAS.get());
        if (stored == null || stored.isEmpty()) return;

        Direction placedFacing = state.hasProperty(FACING) ? state.getValue(FACING) : Direction.NORTH;
        int steps = clockwiseSteps(Direction.NORTH, placedFacing);
        CanvasData rotated = stripGlyphMarks(rotateCanvasData(stored.toCanvasData(), steps));
        if (rotated.isEmpty()) return;

        BlockState canvasBlockState = com.astune.painter.registry.ModBlocks.CANVAS_OCCLUSION
                .get().defaultBlockState();
        serverLevel.setBlock(pos, canvasBlockState, Block.UPDATE_ALL);
        BlockEntity be = serverLevel.getBlockEntity(pos);
        if (!(be instanceof CanvasBlockEntity canvasBE) || !(be instanceof CanvasDataHolder holder)) {
            return;
        }

        canvasBE.setMimickedState(state);
        holder.painter$setCanvasData(rotated);
        canvasBE.setChanged();

        MagicArrayDetector.cancelRetryPlacedCanvas(serverLevel, pos);
        PacketDistributor.sendToPlayersTrackingChunk(
                serverLevel, new ChunkPos(pos),
                new SyncCanvasPacket(pos, rotated, Optional.of(state), false));
        serverLevel.setBlocksDirty(pos, canvasBlockState, canvasBlockState);

        if (placer instanceof Player player) {
            NeoForge.EVENT_BUS.post(new ServerCanvasUpdateEvent(pos, rotated, CanvasAction.ADD_CREATION, player));
        } else {
            MagicArrayDetector.scanCanvasAt(serverLevel, pos, rotated);
        }
    }

    public static int clockwiseSteps(Direction from, Direction to) {
        return ManaInfusedCanvasTransform.clockwiseSteps(from, to);
    }

    public static CanvasData stripGlyphMarks(CanvasData data) {
        return ManaInfusedCanvasTransform.stripGlyphMarks(data);
    }

    public static CanvasData rotateCanvasData(CanvasData data, int clockwiseSteps) {
        return ManaInfusedCanvasTransform.rotateCanvasData(data, clockwiseSteps);
    }
}
