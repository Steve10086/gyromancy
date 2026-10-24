package com.astune.gyromancy.element.vision;

import com.astune.gyromancy.Config;
import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementConcentrations;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.element.ElementChunkData;
import com.astune.gyromancy.element.ElementChunkEventHandler;
import com.astune.gyromancy.element.IElementChunkAccessor;
import com.astune.gyromancy.network.SyncElementVisionPacket;
import com.astune.gyromancy.registry.ModAttachments;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.chunk.LevelChunk;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.neoforge.event.tick.ServerTickEvent;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

@EventBusSubscriber(modid = Gyromancy.MODID)
public final class ElementVisionService {

    private static final AtomicInteger REVISION = new AtomicInteger();
    private static int tick;

    private ElementVisionService() {}

    @SubscribeEvent
    static void onServerTick(ServerTickEvent.Post event) {
        if (!Config.ENABLE_ELEMENT_VISION.get()) return;
        int updateTicks = Config.ELEMENT_VISION_UPDATE_TICKS.get();
        if (++tick % updateTicks != 0) return;

        for (ServerPlayer player : event.getServer().getPlayerList().getPlayers()) {
            if (!player.getData(ModAttachments.ELEMENT_VISION_ENABLED.get())) continue;
            sendSnapshot(player);
        }
    }

    private static void sendSnapshot(ServerPlayer player) {
        ServerLevel level = player.serverLevel();
        var trackingView = player.getChunkTrackingView();
        Map<ClusterKey, long[]> clusters = new HashMap<>();
        int lowThreshold = Config.ELEMENT_VISION_LOW_THRESHOLD.get();
        int lowStep = Config.ELEMENT_VISION_LOW_STEP.get();
        int highStep = Config.ELEMENT_VISION_HIGH_STEP.get();
        int midDistance = Config.ELEMENT_VISION_MID_DISTANCE.get();
        int farDistance = Config.ELEMENT_VISION_FAR_DISTANCE.get();

        for (ChunkPos chunkPos : List.copyOf(
                ElementChunkEventHandler.getActiveChunkPositions(level.dimension()))) {
            if (!trackingView.contains(chunkPos)) continue;
            LevelChunk chunk = level.getChunkSource().getChunkNow(chunkPos.x, chunkPos.z);
            if (!(chunk instanceof IElementChunkAccessor accessor)) continue;
            ElementChunkData data = accessor.gyromancy$getElementData();
            if (data == null) continue;

            data.forEach(chunkPos, (pos, concentrations) -> collectCell(
                    level, player, concentrations, pos, clusters,
                    lowThreshold, lowStep, highStep, midDistance, farDistance));
        }

        List<PendingEntry> pending = new ArrayList<>(clusters.size());
        int targetPerCell = Config.ELEMENT_VISION_TARGET_PER_CELL.get();
        for (Map.Entry<ClusterKey, long[]> entry : clusters.entrySet()) {
            ClusterKey key = entry.getKey();
            byte[] counts = mergedCounts(entry.getValue(), key.lodSize());
            if (isEmpty(counts)) continue;

            double dx = key.x() + key.lodSize() * 0.5 - player.getX();
            double dy = key.y() + key.lodSize() * 0.5 - player.getY();
            double dz = key.z() + key.lodSize() * 0.5 - player.getZ();
            pending.add(new PendingEntry(
                    new BlockPos(key.x(), key.y(), key.z()),
                    key.lodSize(),
                    counts,
                    dx * dx + dy * dy + dz * dz));
        }

        pending.sort(Comparator.comparingDouble(PendingEntry::distanceSqr));
        int maxEntries = Config.ELEMENT_VISION_MAX_ENTRIES.get();
        if (pending.size() > maxEntries) {
            pending = new ArrayList<>(pending.subList(0, maxEntries));
        }

        BlockPos origin = player.blockPosition();
        List<SyncElementVisionPacket.Entry> entries = new ArrayList<>(pending.size());
        for (PendingEntry entry : pending) {
            int dx = entry.pos().getX() - origin.getX();
            int dy = entry.pos().getY() - origin.getY();
            int dz = entry.pos().getZ() - origin.getZ();
            if (dx < Short.MIN_VALUE || dx > Short.MAX_VALUE
                    || dy < Short.MIN_VALUE || dy > Short.MAX_VALUE
                    || dz < Short.MIN_VALUE || dz > Short.MAX_VALUE) {
                continue;
            }
            entries.add(new SyncElementVisionPacket.Entry(
                    (short) dx, (short) dy, (short) dz, entry.lodSize(), entry.counts()));
        }

        PacketDistributor.sendToPlayer(player, new SyncElementVisionPacket(
                origin,
                REVISION.incrementAndGet(),
                targetPerCell,
                Config.ELEMENT_VISION_NEAR_DISTANCE.get(),
                entries));
    }

    private static void collectCell(ServerLevel level, ServerPlayer player,
                                    ElementConcentrations concentrations, BlockPos pos,
                                    Map<ClusterKey, long[]> clusters,
                                    int lowThreshold, int lowStep, int highStep,
                                    int midDistance, int farDistance) {
        if (!level.getBlockState(pos).isAir()) return;

        int[] counts = new int[ElementType.COUNT];
        boolean any = false;
        long[] values = concentrations.values();
        for (int element = 0; element < ElementType.COUNT; element++) {
            counts[element] = ElementVisionMath.countForValue(
                    values[element], lowThreshold, lowStep, highStep);
            any |= counts[element] > 0;
        }
        if (!any) return;

        double dx = pos.getX() + 0.5 - player.getX();
        double dy = pos.getY() + 0.5 - player.getY();
        double dz = pos.getZ() + 0.5 - player.getZ();
        int lodSize = ElementVisionMath.lodForDistanceSqr(
                dx * dx + dy * dy + dz * dz, midDistance, farDistance);

        int clusterX = Math.floorDiv(pos.getX(), lodSize) * lodSize;
        int clusterY = Math.floorDiv(pos.getY(), lodSize) * lodSize;
        int clusterZ = Math.floorDiv(pos.getZ(), lodSize) * lodSize;
        long[] sums = clusters.computeIfAbsent(
                new ClusterKey(clusterX, clusterY, clusterZ, lodSize),
                ignored -> new long[ElementType.COUNT]);
        for (int element = 0; element < ElementType.COUNT; element++) {
            sums[element] += counts[element];
        }
    }

    private static byte[] mergedCounts(long[] sums, int lodSize) {
        byte[] counts = new byte[ElementType.COUNT];
        for (int element = 0; element < ElementType.COUNT; element++) {
            counts[element] = (byte) ElementVisionMath.mergeCount(sums[element], lodSize);
        }
        return counts;
    }

    private static boolean isEmpty(byte[] counts) {
        for (byte count : counts) {
            if (count != 0) return false;
        }
        return true;
    }

    private record ClusterKey(int x, int y, int z, int lodSize) {}

    private record PendingEntry(BlockPos pos, int lodSize, byte[] counts, double distanceSqr) {}
}
