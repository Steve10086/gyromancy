package com.astune.gyromancy.client;

import net.minecraft.client.Minecraft;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.LivingEntity;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Tracks Wind Boots flying pose for both the local player (0-latency prediction)
 * and remote players (synced via {@code SyncWindBootsPosePacket}).
 */
public final class WindBootsPose {
    private static volatile boolean localFlying;
    private static volatile float prevLocalLean;
    private static volatile float localLean;
    private static final Map<Integer, RemotePose> REMOTE_POSES = new ConcurrentHashMap<>();

    private record RemotePose(boolean flying, float prevLean, float lean) {}

    private WindBootsPose() {}

    public static void setLocal(boolean flying, float leanDegrees) {
        prevLocalLean = localFlying ? localLean : 0.0F;
        localFlying = flying;
        localLean = flying ? leanDegrees : 0.0F;
    }

    public static void setRemote(int entityId, boolean flying, float leanDegrees) {
        if (!flying) {
            REMOTE_POSES.remove(entityId);
            return;
        }
        RemotePose existing = REMOTE_POSES.get(entityId);
        float prev = existing != null && existing.flying() ? existing.lean() : leanDegrees;
        REMOTE_POSES.put(entityId, new RemotePose(true, prev, leanDegrees));
    }

    public static void clearAll() {
        localFlying = false;
        prevLocalLean = 0.0F;
        localLean = 0.0F;
        REMOTE_POSES.clear();
    }

    public static boolean isFlying(LivingEntity entity) {
        if (entity == null) return false;
        if (entity == Minecraft.getInstance().player) {
            return localFlying;
        }
        RemotePose remote = REMOTE_POSES.get(entity.getId());
        return remote != null && remote.flying();
    }

    public static float leanFor(LivingEntity entity, float partialTick) {
        if (entity == null) return 0.0F;
        if (entity == Minecraft.getInstance().player) {
            return localFlying ? Mth.lerp(partialTick, prevLocalLean, localLean) : 0.0F;
        }
        RemotePose remote = REMOTE_POSES.get(entity.getId());
        if (remote == null || !remote.flying()) return 0.0F;
        return Mth.lerp(partialTick, remote.prevLean(), remote.lean());
    }
}
