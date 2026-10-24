package com.astune.gyromancy.client.vision;

import com.astune.gyromancy.Config;
import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.client.compat.iris.IrisRenderBridge;
import com.astune.gyromancy.element.vision.ElementVisionMath;
import com.astune.gyromancy.hint.RuneHintState;
import com.mojang.blaze3d.pipeline.RenderTarget;
import com.mojang.blaze3d.systems.RenderSystem;
import com.mojang.blaze3d.vertex.BufferBuilder;
import com.mojang.blaze3d.vertex.DefaultVertexFormat;
import com.mojang.blaze3d.vertex.MeshData;
import com.mojang.blaze3d.vertex.VertexFormat;
import foundry.veil.api.client.render.VeilRenderSystem;
import foundry.veil.api.client.render.framebuffer.AdvancedFbo;
import foundry.veil.api.client.render.framebuffer.FramebufferAttachmentDefinition;
import foundry.veil.api.client.render.shader.program.ShaderProgram;
import foundry.veil.api.client.render.vertex.VertexArray;
import foundry.veil.api.client.render.vertex.VertexArrayBuilder;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.client.event.RenderLevelStageEvent;
import org.lwjgl.opengl.GL11;
import org.lwjgl.opengl.GL14;
import org.lwjgl.opengl.GL32;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public final class ElementVisionRenderer {

    private static final ResourceLocation PATCH_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_patch");
    private static final ResourceLocation NEAR_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_near");
    private static final ResourceLocation LAYER_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_layer");
    private static final ResourceLocation FINAL_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_final");

    private static final float NEAR_POINT_WORLD_SIZE = 1.0F / 32.0F;
    private static final float PATCH_DIAMETER_SCALE = 3.0F;
    private static final float FAR_FADE_TICKS = 80.0F;

    private static final NearBuffer NEAR = new NearBuffer();
    private static final PatchBuffer[] PATCHES = new PatchBuffer[ElementType.COUNT];
    private static final Map<PatchKey, FarFade> FAR_FADES = new HashMap<>();

    private static AdvancedFbo scratchFbo;
    private static AdvancedFbo accumulationFbo;
    private static int fboWidth = -1;
    private static int fboHeight = -1;
    private static int builtRevision = -1;
    private static Vec3 builtPosition;
    private static boolean warnedMissingShader;
    private static boolean warnedIrisUnsupported;

    static {
        for (int i = 0; i < PATCHES.length; i++) PATCHES[i] = new PatchBuffer();
    }

    private ElementVisionRenderer() {}

    public static void onRenderLevelStage(RenderLevelStageEvent event) {
        if (event.getStage() != RenderLevelStageEvent.Stage.AFTER_PARTICLES) return;
        Minecraft minecraft = Minecraft.getInstance();
        if (minecraft.level == null || minecraft.player == null) return;
        if (!Config.ENABLE_ELEMENT_VISION.get()) return;
        if (!RuneHintState.isElementVisionEnabled(minecraft.player)) return;

        ElementVisionClientState.Snapshot snapshot = ElementVisionClientState.current();
        if (snapshot.revision() < 0) return;

        float partialTick = event.getPartialTick().getGameTimeDeltaPartialTick(false);
        float time = minecraft.level.getGameTime() + partialTick;
        if (snapshot.revision() != builtRevision) {
            rebuild(snapshot, minecraft.player.position(), time);
        }

        if (NEAR.count == 0 && !hasFarPatches()) return;

        IrisRenderBridge.Target irisTarget = IrisRenderBridge.currentTarget();
        if (irisTarget != null) {
            if (!warnedIrisUnsupported) {
                warnedIrisUnsupported = true;
                Gyromancy.LOGGER.warn(
                        "[Gyromancy] Element vision is disabled while an Iris shader target is active");
            }
            return;
        }

        ShaderProgram patchShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(PATCH_SHADER);
        ShaderProgram nearShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(NEAR_SHADER);
        ShaderProgram layerShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(LAYER_SHADER);
        ShaderProgram finalShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(FINAL_SHADER);
        if (patchShader == null || nearShader == null
                || layerShader == null || finalShader == null) {
            if (!warnedMissingShader) {
                warnedMissingShader = true;
                Gyromancy.LOGGER.warn(
                        "[Gyromancy] Element vision shaders are not loaded");
            }
            return;
        }

        Vec3 cameraPos = event.getCamera().getPosition();
        Vec3 originMinusCamera = new Vec3(
                snapshot.origin().getX() - cameraPos.x,
                snapshot.origin().getY() - cameraPos.y,
                snapshot.origin().getZ() - cameraPos.z);

        if (hasFarPatches()) {
            renderFar(patchShader, layerShader, finalShader,
                    originMinusCamera, minecraft, time);
        }
        if (NEAR.count > 0) {
            renderNear(event, nearShader, originMinusCamera, minecraft, time);
        }
    }

    private static void rebuild(ElementVisionClientState.Snapshot snapshot,
                                Vec3 playerPos, float time) {
        builtRevision = snapshot.revision();
        builtPosition = playerPos;

        List<ElementVisionClientState.Cell> cells =
                new ArrayList<>(snapshot.cells());
        cells.sort(Comparator.comparingDouble(cell -> cell.pos().distToCenterSqr(
                playerPos.x, playerPos.y, playerPos.z)));

        double nearSqr = (double) snapshot.nearDistance() * snapshot.nearDistance();
        int totalNear = 0;
        Map<PatchKey, CurrentFarPatch> currentFar = new HashMap<>();
        for (ElementVisionClientState.Cell cell : cells) {
            if (isNear(cell, snapshot, nearSqr)) {
                totalNear += sumCounts(cell.counts());
                continue;
            }
            for (int element = 0; element < ElementType.COUNT; element++) {
                int count = count(cell.counts(), element);
                if (count <= 0) continue;
                int lodSize = cell.lodSize();
                PatchKey key = new PatchKey(cell.pos(), lodSize, element);
                currentFar.put(key, new CurrentFarPatch(
                        key, cell.pos(), lodSize * PATCH_DIAMETER_SCALE,
                        ElementVisionMath.patchAlpha(count, snapshot.targetPerCell())));
            }
        }

        Map<PatchKey, FarFade> nextFades = new HashMap<>();
        for (CurrentFarPatch patch : currentFar.values()) {
            FarFade old = FAR_FADES.get(patch.key());
            FarFade state;
            if (old == null) {
                state = new FarFade(patch.key(), patch.pos(), patch.size(),
                        time, 0.0F, patch.targetAlpha());
            } else if (old.to() <= 0.001F) {
                state = new FarFade(old.key(), patch.pos(), patch.size(),
                        time, old.alphaAt(time), patch.targetAlpha());
            } else if (Math.abs(old.to() - patch.targetAlpha()) <= 0.005F) {
                state = new FarFade(old.key(), patch.pos(), patch.size(),
                        old.start(), old.from(), old.to());
            } else {
                state = new FarFade(old.key(), patch.pos(), patch.size(),
                        time, old.alphaAt(time), patch.targetAlpha());
            }
            nextFades.put(state.key(), state);
        }
        for (FarFade old : FAR_FADES.values()) {
            if (currentFar.containsKey(old.key())) continue;
            float current = old.alphaAt(time);
            if (old.to() > 0.001F) {
                nextFades.put(old.key(), new FarFade(
                        old.key(), old.pos(), old.size(), time, current, 0.0F));
            } else if (current > 0.01F) {
                nextFades.put(old.key(), old);
            }
        }
        FAR_FADES.clear();
        FAR_FADES.putAll(nextFades);

        int[] farCounts = new int[ElementType.COUNT];
        for (FarFade fade : nextFades.values()) {
            farCounts[fade.key().element()]++;
        }

        int nearBudget = Math.min(
                totalNear, Config.ELEMENT_VISION_MAX_NEAR_POINTS.get());
        ByteBuffer nearData = allocate(nearBudget * 28);
        ByteBuffer[] farData = new ByteBuffer[ElementType.COUNT];
        for (int element = 0; element < ElementType.COUNT; element++) {
            farData[element] = allocate(farCounts[element] * 28);
        }

        int nearAdded = 0;
        for (ElementVisionClientState.Cell cell : cells) {
            if (!isNear(cell, snapshot, nearSqr)) continue;
            for (int element = 0; element < ElementType.COUNT && nearAdded < nearBudget; element++) {
                int count = count(cell.counts(), element);
                if (count <= 0) continue;
                int add = Math.min(count, nearBudget - nearAdded);
                int color = ElementType.values()[element].color();
                float red = ((color >> 16) & 0xFF) / 255.0F;
                float green = ((color >> 8) & 0xFF) / 255.0F;
                float blue = (color & 0xFF) / 255.0F;
                long base = cell.pos().asLong();
                for (int i = 0; i < add; i++) {
                    long seed = base + 0x9E3779B97F4A7C15L * (element + 1L)
                            + 0xBF58476D1CE4E5B9L * i;
                    nearData.putFloat((float) (cell.pos().getX() - snapshot.origin().getX())
                            + 0.05F + 0.9F * hash01(seed));
                    nearData.putFloat((float) (cell.pos().getY() - snapshot.origin().getY())
                            + 0.05F + 0.9F * hash01(seed ^ 0x94D049BB133111EBL));
                    nearData.putFloat((float) (cell.pos().getZ() - snapshot.origin().getZ())
                            + 0.05F + 0.9F * hash01(seed ^ 0xD6E8FEB86659FD93L));
                    nearData.putFloat(red);
                    nearData.putFloat(green);
                    nearData.putFloat(blue);
                    nearData.putFloat(hash01(seed ^ 0xA5A5A5A5A5A5A5A5L) * 1024.0F);
                }
                nearAdded += add;
            }
        }

        for (FarFade fade : nextFades.values()) {
            int element = fade.key().element();
            int lodSize = fade.key().lodSize();
            farData[element].putFloat(
                    (float) (fade.pos().getX() - snapshot.origin().getX())
                            + lodSize * 0.5F);
            farData[element].putFloat(
                    (float) (fade.pos().getY() - snapshot.origin().getY())
                            + lodSize * 0.5F);
            farData[element].putFloat(
                    (float) (fade.pos().getZ() - snapshot.origin().getZ())
                            + lodSize * 0.5F);
            farData[element].putFloat(fade.size());
            farData[element].putFloat(fade.start());
            farData[element].putFloat(fade.from());
            farData[element].putFloat(fade.to());
        }

        NEAR.upload(nearData, nearAdded);
        for (int element = 0; element < ElementType.COUNT; element++) {
            PATCHES[element].upload(farData[element], farCounts[element]);
        }
    }

    private static void renderFar(ShaderProgram patchShader,
                                  ShaderProgram layerShader, ShaderProgram finalShader,
                                  Vec3 originMinusCamera, Minecraft minecraft,
                                  float time) {
        ensureFbos(minecraft);
        if (scratchFbo == null || accumulationFbo == null) return;

        AdvancedFbo.getMainFramebuffer().resolveToAdvancedFbo(
                scratchFbo, GL11.GL_DEPTH_BUFFER_BIT, GL11.GL_NEAREST);
        accumulationFbo.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);

        try {
            for (int element = 0; element < ElementType.COUNT; element++) {
                PatchBuffer patches = PATCHES[element];
                if (patches.count <= 0) continue;

                scratchFbo.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
                scratchFbo.bind(true);
                RenderSystem.enableDepthTest();
                RenderSystem.depthMask(false);
                RenderSystem.disableCull();
                RenderSystem.enableBlend();
                RenderSystem.blendEquation(GL14.GL_MAX);
                RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE);

                int color = ElementType.values()[element].color();
                patchShader.bind();
                patchShader.setDefaultUniforms(VertexFormat.Mode.QUADS);
                patchShader.getUniform("OriginMinusCamera").setVector(
                        (float) originMinusCamera.x,
                        (float) originMinusCamera.y,
                        (float) originMinusCamera.z);
                patchShader.getUniform("Time").setFloat(time);
                patchShader.getUniform("FadeTicks").setFloat(FAR_FADE_TICKS);
                patchShader.getUniform("ElementColor").setVector(
                        ((color >> 16) & 0xFF) / 255.0F,
                        ((color >> 8) & 0xFF) / 255.0F,
                        (color & 0xFF) / 255.0F,
                        1.0F);
                patches.vao.bind();
                patches.vao.drawInstanced(patches.count);
                VertexArray.unbind();
                ShaderProgram.unbind();

                accumulationFbo.bind(true);
                RenderSystem.disableDepthTest();
                RenderSystem.depthMask(false);
                RenderSystem.enableBlend();
                RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
                RenderSystem.blendFuncSeparate(
                        GL11.GL_SRC_ALPHA, GL11.GL_ONE_MINUS_SRC_ALPHA,
                        GL11.GL_ONE, GL11.GL_ONE_MINUS_SRC_ALPHA);
                layerShader.bind();
                layerShader.setFramebufferSamplers(scratchFbo);
                layerShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
                layerShader.bindSamplers(0);
                VeilRenderSystem.drawScreenQuad();
                layerShader.clearSamplers();
                ShaderProgram.unbind();
            }

            AdvancedFbo.getMainFramebuffer().bind(true);
            RenderSystem.disableDepthTest();
            RenderSystem.depthMask(false);
            RenderSystem.enableBlend();
            RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
            RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE_MINUS_SRC_ALPHA);
            finalShader.bind();
            finalShader.setFramebufferSamplers(accumulationFbo);
            finalShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
            finalShader.bindSamplers(0);
            VeilRenderSystem.drawScreenQuad();
            finalShader.clearSamplers();
            ShaderProgram.unbind();
        } finally {
            RenderSystem.defaultBlendFunc();
            RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
            RenderSystem.disableBlend();
            RenderSystem.depthMask(true);
            RenderSystem.enableDepthTest();
            RenderSystem.enableCull();
            AdvancedFbo.getMainFramebuffer().bind(true);
        }
    }

    private static void renderNear(RenderLevelStageEvent event, ShaderProgram nearShader,
                                   Vec3 originMinusCamera, Minecraft minecraft,
                                   float time) {
        AdvancedFbo.getMainFramebuffer().bind(true);
        RenderSystem.enableDepthTest();
        RenderSystem.depthMask(false);
        RenderSystem.enableBlend();
        RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
        RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE);
        RenderSystem.disableCull();

        float pointScale = NEAR_POINT_WORLD_SIZE
                * event.getProjectionMatrix().m11()
                * minecraft.getWindow().getHeight() * 0.5F;

        GL32.glEnable(GL32.GL_PROGRAM_POINT_SIZE);
        try {
            nearShader.bind();
            nearShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLES);
            nearShader.getUniform("OriginMinusCamera").setVector(
                    (float) originMinusCamera.x,
                    (float) originMinusCamera.y,
                    (float) originMinusCamera.z);
            nearShader.getUniform("PointScale").setFloat(pointScale);
            nearShader.getUniform("Time").setFloat(time);
            NEAR.vao.bind();
            GL11.glDrawArrays(GL11.GL_POINTS, 0, NEAR.count);
            VertexArray.unbind();
            ShaderProgram.unbind();
        } finally {
            GL32.glDisable(GL32.GL_PROGRAM_POINT_SIZE);
            RenderSystem.defaultBlendFunc();
            RenderSystem.disableBlend();
            RenderSystem.depthMask(true);
            RenderSystem.enableDepthTest();
            RenderSystem.enableCull();
        }
    }

    private static boolean hasFarPatches() {
        for (PatchBuffer patch : PATCHES) {
            if (patch.count > 0) return true;
        }
        return false;
    }

    private static boolean isNear(ElementVisionClientState.Cell cell,
                                  ElementVisionClientState.Snapshot snapshot,
                                  double nearSqr) {
        if (cell.lodSize() != 1) return false;
        return cell.pos().distToCenterSqr(
                builtPosition.x, builtPosition.y, builtPosition.z) <= nearSqr;
    }

    private static int sumCounts(byte[] counts) {
        int total = 0;
        for (int element = 0; element < ElementType.COUNT; element++) {
            total += count(counts, element);
        }
        return total;
    }

    private static int count(byte[] counts, int element) {
        return counts[element] & 0xFF;
    }

    private static ByteBuffer allocate(int bytes) {
        return ByteBuffer.allocateDirect(Math.max(16, bytes))
                .order(ByteOrder.nativeOrder());
    }

    private static float hash01(long value) {
        long z = value + 0x9E3779B97F4A7C15L;
        z = (z ^ (z >>> 30)) * 0xBF58476D1CE4E5B9L;
        z = (z ^ (z >>> 27)) * 0x94D049BB133111EBL;
        z ^= z >>> 31;
        return (z >>> 40) / (float) (1 << 24);
    }

    private static void ensureFbos(Minecraft minecraft) {
        RenderTarget main = minecraft.getMainRenderTarget();
        if (scratchFbo != null && accumulationFbo != null
                && fboWidth == main.width && fboHeight == main.height) {
            return;
        }
        freeFbos();
        scratchFbo = AdvancedFbo.withSize(main.width, main.height)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .addColorTextureBuffer()
                .setDepthTextureBuffer()
                .setDebugLabel("gyromancy:element_vision_scratch")
                .build(true);
        accumulationFbo = AdvancedFbo.withSize(main.width, main.height)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .addColorTextureBuffer()
                .setDebugLabel("gyromancy:element_vision_accum")
                .build(true);
        fboWidth = main.width;
        fboHeight = main.height;
    }

    private static void freeFbos() {
        if (scratchFbo != null) scratchFbo.free();
        if (accumulationFbo != null) accumulationFbo.free();
        scratchFbo = null;
        accumulationFbo = null;
        fboWidth = -1;
        fboHeight = -1;
    }

    public static void onClientLevelUnload() {
        ElementVisionClientState.clear();
        FAR_FADES.clear();
        NEAR.free();
        for (PatchBuffer patch : PATCHES) patch.free();
        freeFbos();
        builtRevision = -1;
        builtPosition = null;
        warnedIrisUnsupported = false;
    }

    private record PatchKey(BlockPos pos, int lodSize, int element) {}

    private record CurrentFarPatch(
            PatchKey key, BlockPos pos, float size, float targetAlpha) {}

    private record FarFade(
            PatchKey key, BlockPos pos, float size,
            float start, float from, float to) {
        private float alphaAt(float time) {
            float progress = (time - start) / FAR_FADE_TICKS;
            progress = Math.max(0.0F, Math.min(1.0F, progress));
            return from + (to - from) * progress;
        }
    }

    private static final class NearBuffer {
        private VertexArray vao;
        private int bufferIndex;
        private int count;

        private void upload(ByteBuffer data, int newCount) {
            count = newCount;
            if (newCount <= 0) return;
            if (vao == null) {
                vao = VertexArray.create();
                bufferIndex = vao.getOrCreateBuffer(0);
                vao.editFormat()
                        .defineVertexBuffer(0, bufferIndex, 0, 28, 0)
                        .setVertexAttribute(0, 0, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 0)
                        .setVertexAttribute(1, 0, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 12)
                        .setVertexAttribute(2, 0, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 24);
            }
            data.flip();
            VertexArray.upload(bufferIndex, data, VertexArray.DrawUsage.STREAM);
        }

        private void free() {
            count = 0;
            if (vao != null) vao.free();
            vao = null;
            bufferIndex = 0;
        }
    }

    private static final class PatchBuffer {
        private VertexArray vao;
        private int instanceBufferIndex;
        private int count;

        private void upload(ByteBuffer data, int newCount) {
            count = newCount;
            if (newCount <= 0) return;
            if (vao == null) {
                vao = VertexArray.create();
                BufferBuilder builder = RenderSystem.renderThreadTesselator()
                        .begin(VertexFormat.Mode.QUADS, DefaultVertexFormat.POSITION);
                builder.addVertex(-0.5F, -0.5F, 0.0F);
                builder.addVertex(0.5F, -0.5F, 0.0F);
                builder.addVertex(0.5F, 0.5F, 0.0F);
                builder.addVertex(-0.5F, 0.5F, 0.0F);
                MeshData mesh = builder.buildOrThrow();
                vao.upload(mesh, VertexArray.DrawUsage.STATIC);
                instanceBufferIndex = vao.getOrCreateBuffer(1);
                vao.editFormat()
                        .defineVertexBuffer(1, instanceBufferIndex, 0, 28, 1)
                        .setVertexAttribute(1, 1, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 0)
                        .setVertexAttribute(2, 1, 4,
                                VertexArrayBuilder.DataType.FLOAT, false, 12);
            }
            data.flip();
            VertexArray.upload(
                    instanceBufferIndex, data, VertexArray.DrawUsage.STREAM);
        }

        private void free() {
            count = 0;
            if (vao != null) vao.free();
            vao = null;
            instanceBufferIndex = 0;
        }
    }
}
