package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.entity.ball.MagicBallEntity;
import com.mojang.serialization.Codec;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.projectile.AbstractArrow;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.BaseFireBlock;
import net.minecraft.world.level.block.state.BlockState;

public final class ExplosionOp extends TriggerOp {
    public static final ResourceLocation ID = ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "explosion");
    public static final Codec<ExplosionOp> CODEC = Codec.unit(ExplosionOp::new);

    private static final double MIN_EXPLOSION_SIZE = 1;
    private static final double DAMAGE_FACTOR = 2;
    public static final String EXPLOSION_POWER_KEY = "explosionPower";

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<ExplosionOp> codec() {
        return CODEC;
    }

    @Override
    protected boolean shouldTrigger(EntityTickContext ctx) {
        burnEntitiesInPath(ctx);
        return ctx.hasImpact();
    }

    @Override
    public void trigger(EntityTickContext ctx) {
        if (!ctx.owner().isAlive()) return;
        if (!ctx.isClientSide()) {
            float power = (float) (ctx.floatValue(EXPLOSION_POWER_KEY, 1.5f) * DAMAGE_FACTOR);
            boolean canDestroyBlocks = ctx.size() > MIN_EXPLOSION_SIZE;
            ctx.level().explode(ctx.owner().entity(), ctx.position().x, ctx.position().y, ctx.position().z,
                    power, true, canDestroyBlocks
                            ? Level.ExplosionInteraction.MOB
                            : Level.ExplosionInteraction.NONE);
            if (canDestroyBlocks) igniteNearbyBlocks(ctx, power);
        }
        if (ctx.owner().entity() instanceof MagicBallEntity projectile) {
            projectile.explosion();
        } else {
            ctx.owner().discard();
        }
    }

    private static void burnEntitiesInPath(EntityTickContext ctx) {
        var searchBox = ctx.bounds().expandTowards(ctx.velocity()).inflate(0.3);
        ctx.level().getEntitiesOfClass(Entity.class, searchBox, e -> e != ctx.owner().entity()).forEach(target -> {
            if (target instanceof ItemEntity || target instanceof AbstractArrow) {
                target.setRemainingFireTicks(200);
            }
        });
    }

    private static void igniteNearbyBlocks(EntityTickContext ctx, float power) {
        int radius = Math.max(1, (int)Math.ceil(power));
        BlockPos center = BlockPos.containing(ctx.position());
        for (BlockPos pos : BlockPos.betweenClosed(center.offset(-radius, -radius, -radius),
                center.offset(radius, radius, radius))) {
            if (!ctx.level().isEmptyBlock(pos)) continue;
            BlockState fire = BaseFireBlock.getState(ctx.level(), pos);
            if (fire.canSurvive(ctx.level(), pos)) ctx.level().setBlock(pos, fire, 3);
        }
    }
}
