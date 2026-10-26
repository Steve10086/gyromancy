package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.Gyromancy;
import net.minecraft.resources.ResourceLocation;

/** Symbol ids used by factory parameter queues. */
public final class OpFactoryMarkers {
    public static final int MAX_ORDINAL = 3;

    private static final ResourceLocation PLAIN =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "circle_outer");

    private OpFactoryMarkers() {}

    /** 0 for the plain circle, 1..3 for indexed circles, -1 for anything else. */
    public static int ordinalOf(ResourceLocation symbolId) {
        if (symbolId == null) return -1;
        if (PLAIN.equals(symbolId)) return 0;
        for (int ordinal = 1; ordinal <= MAX_ORDINAL; ordinal++) {
            if (indexed(ordinal).equals(symbolId)) return ordinal;
        }
        return -1;
    }

    public static boolean isIndexed(ResourceLocation symbolId) {
        return ordinalOf(symbolId) > 0;
    }

    public static ResourceLocation indexed(int ordinal) {
        if (ordinal < 1 || ordinal > MAX_ORDINAL) {
            throw new IllegalArgumentException("Unsupported parameter ordinal " + ordinal);
        }
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID,
                "outer_circle_" + ordinal);
    }

    public static ResourceLocation plain() {
        return PLAIN;
    }
}
