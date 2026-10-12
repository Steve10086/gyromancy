package com.astune.gyromancy.entity.ball;

import net.minecraft.util.Mth;

/** Shared concentration-to-color mapping used by fireball logic and rendering. */
public final class FireballColorLevels {
    private static final int[] COLORS = {
            0xFFfc4339, 0xFFff7700, 0xFFffd900,
            0xFFD8D0C0, 0xFF80A5F3, 0xFFd000ff
    };

    private FireballColorLevels() {}

    /** Returns a stable one-based color tier for a fireball's average concentration. */
    public static int levelForAverage(double averageElementLevel) {
        float tier = (float) Math.sqrt(Math.max(0.0, averageElementLevel) / 1000.0);
        int colorIndex = tier <= 1.0F ? 0 : Mth.floor(tier) - 1;
        return Mth.clamp(colorIndex + 1, 1, COLORS.length);
    }

    public static int colorForLevel(int level) {
        return COLORS[Mth.clamp(level - 1, 0, COLORS.length - 1)];
    }

    public static int colorForAverage(double averageElementLevel) {
        float tier = (float) Math.sqrt(Math.max(0.0, averageElementLevel) / 1000.0);
        if (tier <= 1.0F) return COLORS[0];
        if (tier >= COLORS.length) return COLORS[COLORS.length - 1];

        int from = Mth.floor(tier) - 1;
        return lerpColor(COLORS[from], COLORS[from + 1], tier - Mth.floor(tier));
    }

    public static int colorCount() {
        return COLORS.length;
    }

    private static int lerpColor(int from, int to, float t) {
        int a = lerpChannel((from >>> 24) & 0xFF, (to >>> 24) & 0xFF, t);
        int r = lerpChannel((from >> 16) & 0xFF, (to >> 16) & 0xFF, t);
        int g = lerpChannel((from >> 8) & 0xFF, (to >> 8) & 0xFF, t);
        int b = lerpChannel(from & 0xFF, to & 0xFF, t);
        return a << 24 | r << 16 | g << 8 | b;
    }

    private static int lerpChannel(int from, int to, float t) {
        return Mth.clamp(Math.round(Mth.lerp(t, from, to)), 0, 255);
    }
}
