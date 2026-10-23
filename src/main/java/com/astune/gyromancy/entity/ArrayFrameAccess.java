package com.astune.gyromancy.entity;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.registry.ModAttachments;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;
import org.jetbrains.annotations.Nullable;

import java.util.UUID;

/** Single lookup path from a bound array id to its current world frame. */
public final class ArrayFrameAccess {
    private ArrayFrameAccess() {}

    public static @Nullable SurfaceFrame current(Level level, UUID arrayId) {
        if (!(level instanceof ServerLevel serverLevel) || arrayId == null) return null;
        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(arrayId);
        return array == null ? null : array.rootCircleGlyph().surface();
    }
}
