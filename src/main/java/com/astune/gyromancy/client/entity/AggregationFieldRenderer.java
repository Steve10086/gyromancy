package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.EntityEffect;
import com.astune.gyromancy.entity.field.AggregationFieldEntity;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.entity.EntityRendererProvider;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;

/**
 * Photon particle renderer for earth aggregation fields.
 *
 * <p>Emits {@code gyromancy:earth_field} uniformly across the blocks inside
 * the field without direction parameters, rejection sampling, or energy-density
 * emission gating.</p>
 */
public final class AggregationFieldRenderer extends MagicFieldRenderer<AggregationFieldEntity> {
    private static final ResourceLocation EARTH_FIELD_FX =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "earth_field");
    private static final int BLOCKS_PER_EMISSION = 32;
    private static final int MAX_EMISSIONS_PER_TICK = 8;

    public AggregationFieldRenderer(EntityRendererProvider.Context context) {
        super(context, EARTH_FIELD_FX);
    }

    @Override
    public void render(AggregationFieldEntity entity, float entityYaw, float partialTick,
                       PoseStack poseStack, MultiBufferSource bufferSource, int packedLight) {
        if (!entity.isAlive()) {
            cleanupEntity(entity);
            return;
        }

        cleanupFinished(entity);
        Integer previousTick = lastEmissionTick.put(entity, entity.tickCount);
        if (previousTick != null && previousTick == entity.tickCount) return;

        List<BlockPos> inside = entity.listInside();
        if (!inside.isEmpty()) {
            RandomSource random = entity.getRandom();
            int emissions = Math.clamp((inside.size() + BLOCKS_PER_EMISSION - 1) / BLOCKS_PER_EMISSION,
                    1, MAX_EMISSIONS_PER_TICK);
            List<EntityEffect> active = emittedEffects.computeIfAbsent(entity, ignored -> new ArrayList<>());
            Vec3 origin = entity.position();
            for (int i = 0; i < emissions; i++) {
                BlockPos pos = inside.get(random.nextInt(inside.size()));
                Vec3 point = new Vec3(
                        pos.getX() + random.nextDouble(),
                        pos.getY() + random.nextDouble(),
                        pos.getZ() + random.nextDouble());
                EntityEffect effect = new EntityEffect(entity, EARTH_FIELD_FX)
                        .setOffset(point.subtract(origin));
                effect.start();
                active.add(effect);
            }
        }

        List<EntityEffect> active = emittedEffects.get(entity);
        if (active != null) {
            active.forEach(EntityEffect::tick);
        }
    }

    private void cleanupFinished(AggregationFieldEntity entity) {
        List<EntityEffect> effects = emittedEffects.get(entity);
        if (effects == null) return;
        effects.removeIf(effect -> {
            if (effect.isAlive()) return false;
            effect.stop();
            return true;
        });
        if (effects.isEmpty()) emittedEffects.remove(entity);
    }

    private void cleanupEntity(AggregationFieldEntity entity) {
        lastEmissionTick.remove(entity);
        List<EntityEffect> effects = emittedEffects.remove(entity);
        if (effects != null) {
            for (EntityEffect effect : effects) effect.stop();
        }
    }
}
