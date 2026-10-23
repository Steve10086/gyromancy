package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.entity.projectile.LightSwordEntity;
import com.mojang.serialization.Codec;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;

/** The instant host's summon action; none of its payload is copied to the sword. */
public final class SummonLightSwordOp extends OnEntityTickOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "summon_light_sword");
    public static final Codec<SummonLightSwordOp> CODEC = Codec.FLOAT.fieldOf("size")
            .xmap(SummonLightSwordOp::new, op -> op.size).codec();
    private final float size;

    public SummonLightSwordOp(float size) { this.size = size; }

    @Override
    public ResourceLocation typeId() { return ID; }

    @Override
    protected Codec<SummonLightSwordOp> codec() { return CODEC; }

    @Override
    public void onEntityTick(EntityTickContext context) {
        if (!(context.level() instanceof ServerLevel level)) return;
        Gyromancy.LOGGER.debug(
                "[LightSwordSpawn] pos={} facing={} size={} playerDistance={}",
                ArrayPositionDebug.vec(context.position()),
                ArrayPositionDebug.vec(context.facing()), size,
                ArrayPositionDebug.playerDistance(level, context.position()));
        context.addFreshEntity(new LightSwordEntity(level, context.position(), size, context.facing()));
    }
}
