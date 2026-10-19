package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.EntityEffect;
import com.astune.gyromancy.entity.projectile.LightSwordEntity;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.entity.EntityRenderer;
import net.minecraft.client.renderer.entity.EntityRendererProvider;
import net.minecraft.resources.ResourceLocation;

import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;

/** Texture-free light_thorn Photon FX anchored to the sword's blade tip and facing. */
public final class LightSwordRenderer extends EntityRenderer<LightSwordEntity> {
    private static final ResourceLocation LIGHT_THORN_FX =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "light_thorn");
    private static final float MODEL_SCALE = 1.0F;
    private static final Set<LightSwordRenderer> INSTANCES =
            Collections.newSetFromMap(new IdentityHashMap<>());
    private final Map<LightSwordEntity, EntityEffect> effects = new WeakHashMap<>();

    public LightSwordRenderer(EntityRendererProvider.Context context) {
        super(context);
        shadowRadius = 0.0F;
        INSTANCES.add(this);
    }

    public static void clearClientState() {
        for (LightSwordRenderer renderer : Set.copyOf(INSTANCES)) {
            renderer.clearEffects();
        }
    }

    private void clearEffects() {
        effects.values().forEach(EntityEffect::stop);
        effects.clear();
    }

    @Override
    public void render(LightSwordEntity sword, float yaw, float partialTick,
                       PoseStack poses, MultiBufferSource buffers, int packedLight) {
        if (!sword.isAlive()) {
            EntityEffect effect = effects.remove(sword);
            if (effect != null) effect.stop();
            return;
        }
        float size = sword.swordSize() * MODEL_SCALE;
        EntityEffect effect = effects.get(sword);
        if (effect == null) {
            effect = new EntityEffect(sword, LIGHT_THORN_FX)
                    .setSize(size)
                    .setDir(sword.direction());
            effect.start();
            effects.put(sword, effect);
        } else {
            effect.setSize(size).setDir(sword.direction()).tick();
        }
    }

    @Override
    public ResourceLocation getTextureLocation(LightSwordEntity sword) {
        return null;
    }
}
