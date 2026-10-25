package com.astune.gyromancy.client.particle;

import com.astune.gyromancy.particle.ElementParticleOptions;
import com.mojang.blaze3d.platform.GlStateManager;
import com.mojang.blaze3d.systems.RenderSystem;
import com.mojang.blaze3d.vertex.BufferBuilder;
import com.mojang.blaze3d.vertex.DefaultVertexFormat;
import com.mojang.blaze3d.vertex.Tesselator;
import com.mojang.blaze3d.vertex.VertexConsumer;
import com.mojang.blaze3d.vertex.VertexFormat;
import net.minecraft.client.Camera;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.client.particle.Particle;
import net.minecraft.client.particle.ParticleProvider;
import net.minecraft.client.particle.ParticleRenderType;
import net.minecraft.client.particle.SpriteSet;
import net.minecraft.client.particle.TextureSheetParticle;
import net.minecraft.client.renderer.GameRenderer;
import net.minecraft.client.renderer.LightTexture;
import net.minecraft.client.renderer.texture.TextureAtlas;
import net.minecraft.client.renderer.texture.TextureManager;
import net.minecraft.util.Mth;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.api.distmarker.OnlyIn;
import org.joml.Quaternionf;

import javax.annotation.Nullable;

/**
 * Replicates the element vision near-field point sprite with the vanilla
 * particle system: the same world size, lifetime, growth, fade and emission.
 */
@OnlyIn(Dist.CLIENT)
public final class ElementConcentrationParticle extends TextureSheetParticle {
    private static final double EMISSION_STRENGTH = 3.0;
    private static final double DRIFT_SPEED = 0.009;
    private static final double JITTER_SIZE = 0.012;
    private static final float BASE_ALPHA = 0.5F;
    private static final float MIN_LIFETIME = 24.0F;
    private static final float LIFETIME_RANGE = 40.0F;

    private static final ParticleRenderType ADDITIVE = new ParticleRenderType() {
        @Override
        public @Nullable BufferBuilder begin(Tesselator tesselator, TextureManager textureManager) {
            RenderSystem.depthMask(false);
            RenderSystem.enableBlend();
            RenderSystem.blendFunc(GlStateManager.SourceFactor.ONE, GlStateManager.DestFactor.ONE);
            RenderSystem.setShader(GameRenderer::getParticleShader);
            RenderSystem.setShaderTexture(0, TextureAtlas.LOCATION_PARTICLES);
            return tesselator.begin(VertexFormat.Mode.QUADS, DefaultVertexFormat.PARTICLE);
        }

        @Override
        public String toString() {
            return "gyromancy:element_concentration";
        }
    };

    private final float baseRed;
    private final float baseGreen;
    private final float baseBlue;
    private final float baseSize;
    private final double originX;
    private final double originY;
    private final double originZ;
    private final double driftX;
    private final double driftY;
    private final double driftZ;
    private final double seed;

    private ElementConcentrationParticle(ClientLevel level, double x, double y, double z,
                                         ElementParticleOptions options, SpriteSet sprites) {
        super(level, x, y, z);
        int color = options.color();
        this.baseRed = ((color >> 16) & 0xFF) / 255.0F;
        this.baseGreen = ((color >> 8) & 0xFF) / 255.0F;
        this.baseBlue = (color & 0xFF) / 255.0F;
        this.baseSize = options.size();
        this.originX = x;
        this.originY = y;
        this.originZ = z;
        this.seed = this.random.nextDouble() * 1024.0;
        this.driftX = (this.random.nextDouble() * 2.0 - 1.0) * DRIFT_SPEED;
        this.driftY = (this.random.nextDouble() * 2.0 - 1.0) * DRIFT_SPEED;
        this.driftZ = (this.random.nextDouble() * 2.0 - 1.0) * DRIFT_SPEED;
        this.lifetime = (int) (MIN_LIFETIME + this.random.nextFloat() * LIFETIME_RANGE);
        this.hasPhysics = false;
        this.friction = 1.0F;
        this.pickSprite(sprites);
        this.updateAppearance(0.0F);
    }

    @Override
    public void tick() {
        this.xo = this.x;
        this.yo = this.y;
        this.zo = this.z;
        if (this.age++ >= this.lifetime) {
            this.remove();
        }
    }

    @Override
    public void render(VertexConsumer buffer, Camera camera, float partialTick) {
        this.updateAppearance(partialTick);
        float age = this.age + partialTick;
        double renderX = this.originX + this.driftX * age
                + Math.sin(age * 0.21 + this.seed * 6.283) * JITTER_SIZE;
        double renderY = this.originY + this.driftY * age
                + Math.cos(age * 0.17 + this.seed * 4.712) * JITTER_SIZE;
        double renderZ = this.originZ + this.driftZ * age
                + Math.sin(age * 0.19 + this.seed * 5.123) * JITTER_SIZE;
        Vec3 cameraPos = camera.getPosition();
        Quaternionf rotation = new Quaternionf();
        this.getFacingCameraMode().setRotation(rotation, camera, partialTick);
        if (this.roll != 0.0F) {
            rotation.rotateZ(Mth.lerp(partialTick, this.oRoll, this.roll));
        }
        this.renderRotatedQuad(buffer, rotation,
                (float) (renderX - cameraPos.x),
                (float) (renderY - cameraPos.y),
                (float) (renderZ - cameraPos.z),
                partialTick);
    }

    @Override
    public float getQuadSize(float partialTick) {
        float life = Mth.clamp(
                ((float) this.age + partialTick) / (float) this.lifetime, 0.0F, 1.0F);
        return this.baseSize * smoothstep(0.0F, 0.3F, life);
    }

    @Override
    protected int getLightColor(float partialTick) {
        return LightTexture.FULL_BRIGHT;
    }

    @Override
    public ParticleRenderType getRenderType() {
        return ADDITIVE;
    }

    private void updateAppearance(float partialTick) {
        float life = Mth.clamp(
                ((float) this.age + partialTick) / (float) this.lifetime, 0.0F, 1.0F);
        float fadeIn = smoothstep(0.0F, 0.08F, life);
        float fadeOut = 1.0F - smoothstep(0.62F, 1.0F, life);
        float alpha = BASE_ALPHA * fadeIn * fadeOut;
        float brightness = (float) (alpha * EMISSION_STRENGTH);
        this.setColor(
                Math.min(1.0F, this.baseRed * brightness),
                Math.min(1.0F, this.baseGreen * brightness),
                Math.min(1.0F, this.baseBlue * brightness));
        this.setAlpha(1.0F);
    }

    private static float smoothstep(float edge0, float edge1, float value) {
        float t = Mth.clamp((value - edge0) / (edge1 - edge0), 0.0F, 1.0F);
        return t * t * (3.0F - 2.0F * t);
    }

    public static final class Provider implements ParticleProvider<ElementParticleOptions> {
        private final SpriteSet sprites;

        public Provider(SpriteSet sprites) {
            this.sprites = sprites;
        }

        @Nullable
        @Override
        public Particle createParticle(ElementParticleOptions type, ClientLevel level,
                                       double x, double y, double z,
                                       double xSpeed, double ySpeed, double zSpeed) {
            return new ElementConcentrationParticle(level, x, y, z, type, sprites);
        }
    }
}
