package com.astune.gyromancy.entity.projectile;

import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.Container;
import net.minecraft.world.RandomizableContainer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.neoforged.neoforge.event.level.ChunkEvent;
import net.neoforged.neoforge.event.level.LevelEvent;

import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.WeakHashMap;

/** Server-thread-only shared impact progress, scoped to a loaded level and block. */
public final class LightSwordBlockDamage {
    private static final Map<ServerLevel, Map<BlockPos, Damage>> LEVELS = new WeakHashMap<>();

    private LightSwordBlockDamage() {}

    private static final class Damage {
        final BlockState state;
        final int overlayId;
        final Set<UUID> swords = new HashSet<>();
        double accumulated;

        Damage(BlockState state, int overlayId) {
            this.state = state;
            this.overlayId = overlayId;
        }
    }

    public static void registerAnchor(ServerLevel level, LightSwordEntity sword,
                                      BlockPos pos, BlockState state) {
        entry(level, sword, pos, state).swords.add(sword.getUUID());
    }

    public static void hit(ServerLevel level, LightSwordEntity sword,
                           BlockPos pos, BlockState state) {
        Damage damage = entry(level, sword, pos, state);
        damage.swords.add(sword.getUUID());
        if (state.getDestroySpeed(level, pos) < 0.0F) return;
        damage.accumulated += LightSwordLogic.damage(sword.swordSize());
        double progress = LightSwordLogic.breakProgress(
                damage.accumulated, state.getBlock().getExplosionResistance());
        if (progress < 1.0) {
            level.destroyBlockProgress(damage.overlayId, pos,
                    Math.min(9, (int) (progress * 10.0)));
            return;
        }

        // Clear anchors first so this destruction cannot roll fragment drops.
        onBlockChanged(level, pos);
        BlockEntity blockEntity = level.getBlockEntity(pos);
        if (blockEntity instanceof RandomizableContainer randomizable) {
            randomizable.setLootTable(null);
        }
        if (blockEntity instanceof Container container) container.clearContent();
        // Also suppress inventories with custom onRemove handling (e.g. lecterns).
        if (blockEntity != null) level.removeBlockEntity(pos);
        level.destroyBlock(pos, false, sword);
    }

    private static Damage entry(ServerLevel level, LightSwordEntity sword,
                                 BlockPos pos, BlockState state) {
        Map<BlockPos, Damage> entries = LEVELS.computeIfAbsent(level, ignored -> new HashMap<>());
        Damage existing = entries.get(pos);
        if (existing != null && !existing.state.equals(state)) {
            onBlockChanged(level, pos);
        }
        return entries.computeIfAbsent(pos.immutable(), ignored -> new Damage(state, sword.getId()));
    }

    /** Called for every real block replacement, including external and same-tick breaks. */
    public static void onBlockChanged(ServerLevel level, BlockPos pos) {
        Map<BlockPos, Damage> entries = LEVELS.get(level);
        if (entries == null) return;
        Damage damage = entries.remove(pos);
        if (damage == null) return;
        level.destroyBlockProgress(damage.overlayId, pos, -1);
        for (UUID id : List.copyOf(damage.swords)) {
            Entity entity = level.getEntity(id);
            if (entity instanceof LightSwordEntity) entity.discard();
        }
    }

    public static void removeAnchor(ServerLevel level, BlockPos pos, UUID sword) {
        Map<BlockPos, Damage> entries = LEVELS.get(level);
        if (entries == null) return;
        Damage damage = entries.get(pos);
        if (damage == null) return;
        damage.swords.remove(sword);
        if (damage.swords.isEmpty() && damage.accumulated == 0.0) entries.remove(pos);
    }

    public static void onChunkUnload(ChunkEvent.Unload event) {
        if (!(event.getLevel() instanceof ServerLevel level)) return;
        Map<BlockPos, Damage> entries = LEVELS.get(level);
        if (entries == null) return;
        ChunkPos chunk = event.getChunk().getPos();
        entries.entrySet().removeIf(entry -> {
            BlockPos pos = entry.getKey();
            if (pos.getX() >> 4 != chunk.x || pos.getZ() >> 4 != chunk.z) return false;
            level.destroyBlockProgress(entry.getValue().overlayId, pos, -1);
            return true;
        });
    }

    public static void onLevelUnload(LevelEvent.Unload event) {
        if (event.getLevel() instanceof ServerLevel level) LEVELS.remove(level);
    }
}
