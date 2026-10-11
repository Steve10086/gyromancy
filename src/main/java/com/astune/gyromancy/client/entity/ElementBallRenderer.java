package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.EntityEffect;
import com.astune.gyromancy.entity.ball.MagicBallEntity;
import com.astune.gyromancy.network.MagicBallStateEventPacket;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.Minecraft;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.entity.EntityRenderer;
import net.minecraft.client.renderer.entity.EntityRendererProvider;
import net.minecraft.resources.ResourceLocation;

import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;

import static com.astune.gyromancy.client.entity.FireballRenderer.RENDER_SCALE;

public class ElementBallRenderer<T extends MagicBallEntity> extends EntityRenderer<T> {
    private static final float MODEL_Y_OFFSET = 0.5F;
    private static final Set<ElementBallRenderer<?>> INSTANCES =
            Collections.newSetFromMap(new IdentityHashMap<>());
    private final ResourceLocation effectId;
    private final int color;
    private final Map<T, EntityEffect> effects = new WeakHashMap<>();
    private final Set<T> terminalEntities = Collections.newSetFromMap(new WeakHashMap<>());

    public ElementBallRenderer(EntityRendererProvider.Context context, String effect, int color) {
        this(context, ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, effect), color);
    }

    public ElementBallRenderer(EntityRendererProvider.Context context, ResourceLocation effectId, int color) {
        super(context);
        this.effectId = effectId;
        this.color = color;
        INSTANCES.add(this);
    }

    public static void clearClientState() {
        for (ElementBallRenderer<?> renderer : Set.copyOf(INSTANCES)) {
            renderer.clearEffects();
        }
    }

    protected void clearEffects() {
        effects.values().forEach(EntityEffect::stop);
        effects.clear();
        terminalEntities.clear();
    }

    /** Routes a server-authoritative state input to this ball's running FX or creates its terminal FX. */
    public static void onStateEvent(MagicBallStateEventPacket packet) {
        var client = Minecraft.getInstance();
        var level = client.level;
        if (level == null) return;

        var tracked = level.getEntity(packet.entityId());
        if (tracked instanceof MagicBallEntity ball) {
            ElementBallRenderer<?> selected = null;
            for (ElementBallRenderer<?> renderer : INSTANCES) {
                if (!renderer.effectId.equals(packet.effectId())) continue;
                if (selected == null || renderer.effects.containsKey(ball)) selected = renderer;
                if (renderer.effects.containsKey(ball)) break;
            }
            if (selected != null) {
                selected.beginStateEvent(ball, packet);
                return;
            }
        }

        startTerminalEffect(level, packet);
    }

    private static void startTerminalEffect(net.minecraft.world.level.Level level,
                                            MagicBallStateEventPacket packet) {
        float size = Math.max(0.1F, packet.ballSize());
        EntityEffect effect = new EntityEffect(level, packet.position(), packet.effectId())
                .setSize((float) (size * RENDER_SCALE))
                .setOffset(0, size * MODEL_Y_OFFSET, 0)
                .setColor(packet.color());
        effect.start();
        if (effect.sendEventAndDetach(packet.eventName(), packet.position()) == 0) effect.stop();
    }

    @SuppressWarnings("unchecked")
    private void beginStateEvent(MagicBallEntity ball, MagicBallStateEventPacket packet) {
        T entity = (T) ball;
        if (!terminalEntities.add(entity)) return;

        EntityEffect effect = effects.remove(entity);
        if (effect != null) {
            if (effect.isDetached()) return;
            float size = Math.max(0.1F, packet.ballSize());
            effect.setSize((float) (size * RENDER_SCALE))
                    .setOffset(0, size * MODEL_Y_OFFSET, 0)
                    .setColor(packet.color());
            if (effect.sendEventAndDetach(packet.eventName(), packet.position()) > 0) return;
            effect.stop();
            return;
        }

        startTerminalEffect(ball.level(), packet);
    }

    @Override
    public void render(T entity, float entityYaw, float partialTick, PoseStack poseStack,
                       MultiBufferSource bufferSource, int packedLight) {
        if (!entity.isAlive()) {
            EntityEffect effect = effects.remove(entity);
            if (effect != null) effect.stop();
            terminalEntities.remove(entity);
            return;
        }
        if (terminalEntities.contains(entity)) return;
        float size = Math.max(0.1F, entity.getBallSize());
        EntityEffect effect = effects.get(entity);
        if (effect == null) {
            effect = new EntityEffect(entity, effectId)
                    .setSize((float)(size * RENDER_SCALE))
                    .setOffset(0, size * MODEL_Y_OFFSET, 0)
                    .setColor(color(entity));
            effect.start();
            effects.put(entity, effect);
        } else {
            effect.setSize((float)(size * RENDER_SCALE)).setOffset(0, size * MODEL_Y_OFFSET, 0).setColor(color(entity));
            effect.tick();
        }
    }

    protected int color(T entity) {
        return color;
    }

    @Override
    public ResourceLocation getTextureLocation(T entity) {
        return null;
    }
}
