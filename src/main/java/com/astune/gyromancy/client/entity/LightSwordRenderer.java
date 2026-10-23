package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.EntityEffect;
import com.astune.gyromancy.entity.projectile.LightSwordEntity;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.Minecraft;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.entity.EntityRenderer;
import net.minecraft.client.renderer.entity.EntityRendererProvider;
import net.minecraft.resources.ResourceLocation;

import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Iterator;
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

    /**
     * Keeps sword FX alive while their entity is present and reaps them as soon as it leaves the
     * client level, its chunk unloads, or the server stops tracking it. Rendering alone cannot do
     * this: once the entity is gone, {@link #render} is never called again.
     */
    public static void tickClient() {
        for (LightSwordRenderer renderer : INSTANCES) {
            renderer.tickEffects();
        }
    }

    private void clearEffects() {
        effects.values().forEach(EntityEffect::stop);
        effects.clear();
    }

    private void tickEffects() {
        if (effects.isEmpty()) return;
        Iterator<Map.Entry<LightSwordEntity, EntityEffect>> iterator = effects.entrySet().iterator();
        while (iterator.hasNext()) {
            Map.Entry<LightSwordEntity, EntityEffect> entry = iterator.next();
            LightSwordEntity sword = entry.getKey();
            EntityEffect effect = entry.getValue();
            if (!isPresent(sword)) {
                effect.stop();
                iterator.remove();
                continue;
            }
            effect.tick();
            if (effect.isStopped()) {
                iterator.remove();
            }
        }
    }

    private void stopEffect(LightSwordEntity sword) {
        EntityEffect effect = effects.remove(sword);
        if (effect != null) effect.stop();
    }

    private static boolean isPresent(LightSwordEntity sword) {
        if (sword.isRemoved()) return false;
        var minecraft = Minecraft.getInstance();
        var level = minecraft.level;
        var player = minecraft.player;
        if (level == null || player == null || sword.level() != level) return false;
        if (level.getEntity(sword.getId()) != sword) return false;
        // Chunks between the server simulation distance and the client view distance stay loaded
        // (and keep their entities), but they no longer tick. Those "weakly loaded" entities must
        // not keep an effect alive; the sword is effectively gone until it re-enters the ticking
        // area.
        if (sword.chunkPosition().getChessboardDistance(player.chunkPosition())
                > level.getServerSimulationDistance()) {
            return false;
        }
        return level.isLoaded(sword.blockPosition());
    }

    @Override
    public void render(LightSwordEntity sword, float yaw, float partialTick,
                       PoseStack poses, MultiBufferSource buffers, int packedLight) {
        if (!isPresent(sword)) {
            stopEffect(sword);
            return;
        }
        float size = sword.swordSize() * MODEL_SCALE;
        EntityEffect effect = effects.get(sword);
        if (effect != null && effect.isStopped()) {
            stopEffect(sword);
            effect = null;
        }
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
