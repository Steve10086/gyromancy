package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.registry.ModAttachments;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.Locale;
import java.util.UUID;

/** Formatting and lookup helpers for the temporary array-position diagnostics. */
final class ArrayPositionDebug {
    private ArrayPositionDebug() {
    }

    static String vec(Vec3 value) {
        return value == null ? "none"
                : String.format(Locale.ROOT, "(%.4f, %.4f, %.4f)",
                        value.x, value.y, value.z);
    }

    static String frame(SurfaceFrame frame) {
        if (frame == null) return "none";
        return "origin=" + vec(frame.origin())
                + " normal=" + vec(frame.normal())
                + " axisU=" + vec(frame.axisU())
                + " axisV=" + vec(frame.axisV());
    }

    static double playerDistance(Level level, Vec3 position) {
        if (level == null || position == null) return -1.0;
        double nearest = Double.MAX_VALUE;
        for (Player player : level.players()) {
            nearest = Math.min(nearest, player.position().distanceTo(position));
        }
        return nearest == Double.MAX_VALUE ? -1.0 : nearest;
    }

    static ArrayObject array(Level level, UUID arrayId) {
        if (!(level instanceof net.minecraft.server.level.ServerLevel serverLevel)
                || arrayId == null) {
            return null;
        }
        MagicArrayManager manager = serverLevel.getData(ModAttachments.ARRAY_MANAGER);
        return manager.getArrayObj(arrayId);
    }

    static String array(ArrayObject array) {
        if (array == null) return "none";
        return array.arrayId() + " root=" + array.rootCircleGlyph().glyphId()
                + " rootCenter=" + vec(array.rootCircleGlyph().center())
                + " frame=" + frame(array.rootCircleGlyph().surface());
    }
}
