package com.astune.gyromancy.entity.projectile;

import net.minecraft.world.phys.Vec3;

/** Fixed, owner-independent rules shared by the sword and its renderer. */
public final class LightSwordLogic {
    public static final double SPEED = 1.0;
    public static final int LIFETIME = 100;
    public static final float BASE_DAMAGE = 2.0F;
    public static final int GLOWING_DURATION = 200;

    private LightSwordLogic() {}

    public static float safeSize(float size) {
        return Float.isFinite(size) ? Math.max(0.5F, size) : 0.5F;
    }

    public static float damage(float size) {
        return (float) (BASE_DAMAGE * Math.max(1.0, Math.log(safeSize(size))));
    }

    /** Zero ambient light gives 1%; 1000 light gives exactly 10%. */
    public static double fragmentChance(long light) {
        return Math.min(1.0, 0.01 + Math.max(0L, light) * 0.00009);
    }

    /** One hit spends its damage against ten times the block's blast resistance. */
    public static double breakProgress(double accumulatedDamage, float blastResistance) {
        if (!Float.isFinite(blastResistance)) return 0.0;
        double strength = Math.max(1.0, Math.max(0.0F, blastResistance) * 10.0);
        return Math.clamp(accumulatedDamage / strength, 0.0, 1.0);
    }

    public static Vec3 direction(Vec3 facing) {
        if (facing == null || !Double.isFinite(facing.lengthSqr())
                || facing.lengthSqr() < 1.0E-8) return new Vec3(0.0, 0.0, 1.0);
        return facing.normalize();
    }

    /** Stores a player's surface attachment in that player's body frame. */
    public static Vec3 toPlayerFrame(Vec3 vector, float bodyYaw) {
        return rotateY(vector, Math.toRadians(bodyYaw));
    }

    public static Vec3 fromPlayerFrame(Vec3 vector, float bodyYaw) {
        return rotateY(vector, -Math.toRadians(bodyYaw));
    }

    private static Vec3 rotateY(Vec3 vector, double radians) {
        double cosine = Math.cos(radians);
        double sine = Math.sin(radians);
        return new Vec3(vector.x * cosine + vector.z * sine, vector.y,
                vector.z * cosine - vector.x * sine);
    }
}
