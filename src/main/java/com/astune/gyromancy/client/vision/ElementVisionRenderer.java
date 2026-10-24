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
    private static final ResourceLocation BLUR_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_layer");
    private static final ResourceLocation FINAL_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_final");

    private static final float NEAR_POINT_WORLD_SIZE = 1.0F / 32.0F;
    private static final float FAR_SPLAT_SIZE_SCALE = 3.0F;
    private static final float FAR_FADE_TICKS = 20.0F;

    private static final NearBuffer NEAR = new NearBuffer();
    private static final SplatBuffer FAR = new SplatBuffer();
    private static final Map<PatchKey, FarPatch> PREVIOUS_FAR = new HashMap<>();
    private static final Map<PatchKey, OutgoingPatch> OUTGOING_FAR = new HashMap<>();
    private static final Map<PatchKey, Float> FADE_IN_STARTS = new HashMap<>();

    private static AdvancedFbo densityFboA;
    private static AdvancedFbo densityFboB;
    private static int densityWidth = -1;
    private static int densityHeight = -1;
    private static int builtRevision = -1;
    private static Vec3 builtPosition;
    private static boolean warnedMissingShader;
    private static boolean warnedIrisUnsupported;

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

        if (NEAR.count == 0 && FAR.count == 0) return;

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
        ShaderProgram blurShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(BLUR_SHADER);
        ShaderProgram finalShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(FINAL_SHADER);
        if (patchShader == null || nearShader == null
                || blurShader == null || finalShader == null) {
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

        if (FAR.count > 0) {
            renderFarDensity(patchShader, blurShader, finalShader,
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

        List<ElementVisionClientState.Cell> cells = new ArrayList<>(snapshot.cells());
        cells.sort(Comparator.comparingDouble(cell -> cell.pos().distToCenterSqr(
                playerPos.x, playerPos.y, playerPos.z)));

        double nearSqr = (double) snapshot.nearDistance() * snapshot.nearDistance();
        int totalNear = 0;
        Map<PatchKey, FarPatch> currentFar = new HashMap<>();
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
                currentFar.put(key, new FarPatch(
                        key, cell.pos(), lodSize * FAR_SPLAT_SIZE_SCALE,
                        ElementVisionMath.patchAlpha(count, snapshot.targetPerCell())));
            }
        }

        for (PatchKey key : PREVIOUS_FAR.keySet()) {
            if (!currentFar.containsKey(key)) {
                OUTGOING_FAR.putIfAbsent(key, new OutgoingPatch(PREVIOUS_FAR.get(key), time));
            }
        }
        OUTGOING_FAR.keySet().removeIf(currentFar::containsKey);
        OUTGOING_FAR.entrySet().removeIf(entry ->
                time - entry.getValue().start() >= FAR_FADE_TICKS);

        Map<PatchKey, Float> nextFadeIns = new HashMap<>();
        for (PatchKey key : currentFar.keySet()) {
            Float previousStart = FADE_IN_STARTS.get(key);
            if (PREVIOUS_FAR.containsKey(key)) {
                if (previousStart != null && time - previousStart < FAR_FADE_TICKS) {
                    nextFadeIns.put(key, previousStart);
                }
            } else {
                nextFadeIns.put(key, time);
            }
        }
        FADE_IN_STARTS.clear();
        FADE_IN_STARTS.putAll(nextFadeIns);
        PREVIOUS_FAR.clear();
        PREVIOUS_FAR.putAll(currentFar);

        int nearBudget = Math.min(
                totalNear, Config.ELEMENT_VISION_MAX_NEAR_POINTS.get());
        ByteBuffer nearData = allocate(nearBudget * 28);
        ByteBuffer farData = allocate(
                (currentFar.size() + OUTGOING_FAR.size()) * 36);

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

        for (FarPatch patch : currentFar.values()) {
            Float fadeInStart = FADE_IN_STARTS.get(patch.key());
            float fadeCode = fadeInStart == null ? 0.0F : fadeInStart;
            writeFarSplat(farData, patch, fadeCode, snapshot.origin());
        }
        for (OutgoingPatch outgoing : OUTGOING_FAR.values()) {
            writeFarSplat(farData, outgoing.patch(), -outgoing.start(), snapshot.origin());
        }

        NEAR.upload(nearData, nearAdded);
        FAR.upload(farData, currentFar.size() + OUTGOING_FAR.size());
    }

    private static void writeFarSplat(ByteBuffer data, FarPatch patch,
                                      float fadeCode, BlockPos origin) {
        int lodSize = patch.key().lodSize();
        data.putFloat((float) (patch.pos().getX() - origin.getX()) + lodSize * 0.5F);
        data.putFloat((float) (patch.pos().getY() - origin.getY()) + lodSize * 0.5F);
        data.putFloat((float) (patch.pos().getZ() - origin.getZ()) + lodSize * 0.5F);
        data.putFloat(patch.size());
        data.putFloat(patch.alpha());
        data.putFloat(fadeCode);
        int color = ElementType.values()[patch.key().element()].color();
        data.putFloat(((color >> 16) & 0xFF) / 255.0F);
        data.putFloat(((color >> 8) & 0xFF) / 255.0F);
        data.putFloat((color & 0xFF) / 255.0F);
    }

    private static void renderFarDensity(ShaderProgram patchShader, ShaderProgram blurShader,
                                         ShaderProgram finalShader, Vec3 originMinusCamera,
                                         Minecraft minecraft, float time) {
        ensureDensityFbos(minecraft);
        if (densityFboA == null || densityFboB == null) return;

        AdvancedFbo.getMainFramebuffer().resolveToAdvancedFbo(
                densityFboA, GL11.GL_DEPTH_BUFFER_BIT, GL11.GL_NEAREST);

        densityFboA.bind(true);
        densityFboA.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.enableDepthTest();
        RenderSystem.depthMask(false);
        RenderSystem.disableCull();
        RenderSystem.enableBlend();
        RenderSystem.blendEquation(GL14.GL_MAX);
        RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE);
        patchShader.bind();
        patchShader.setDefaultUniforms(VertexFormat.Mode.QUADS);
        patchShader.getUniform("OriginMinusCamera").setVector(
                (float) originMinusCamera.x,
                (float) originMinusCamera.y,
                (float) originMinusCamera.z);
        patchShader.getUniform("Time").setFloat(time);
        patchShader.getUniform("FadeTicks").setFloat(FAR_FADE_TICKS);
        FAR.vao.bind();
        FAR.vao.drawInstanced(FAR.count);
        VertexArray.unbind();
        ShaderProgram.unbind();

        densityFboB.bind(true);
        densityFboB.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        blurShader.bind();
        blurShader.setFramebufferSamplers(densityFboA);
        blurShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        blurShader.getUniform("Direction").setVector(1.0F / densityWidth, 0.0F);
        blurShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        blurShader.clearSamplers();
        ShaderProgram.unbind();

        densityFboA.bind(true);
        densityFboA.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        blurShader.bind();
        blurShader.setFramebufferSamplers(densityFboB);
        blurShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        blurShader.getUniform("Direction").setVector(0.0F, 1.0F / densityHeight);
        blurShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        blurShader.clearSamplers();
        ShaderProgram.unbind();

        AdvancedFbo.getMainFramebuffer().bind(true);
        RenderSystem.disableDepthTest();
        RenderSystem.depthMask(false);
        RenderSystem.enableBlend();
        RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
        RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE_MINUS_SRC_ALPHA);
        finalShader.bind();
        finalShader.setFramebufferSamplers(densityFboA);
        finalShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        finalShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        finalShader.clearSamplers();
        ShaderProgram.unbind();

        RenderSystem.defaultBlendFunc();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(true);
        RenderSystem.enableDepthTest();
        RenderSystem.enableCull();
        AdvancedFbo.getMainFramebuffer().bind(true);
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

    private static void ensureDensityFbos(Minecraft minecraft) {
        RenderTarget main = minecraft.getMainRenderTarget();
        int width = Math.max(1, main.width / 2);
        int height = Math.max(1, main.height / 2);
        if (densityFboA != null && densityFboB != null
                && densityWidth == width && densityHeight == height) {
            return;
        }
        freeDensityFbos();
        densityFboA = AdvancedFbo.withSize(width, height)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .addColorTextureBuffer()
                .setDepthTextureBuffer()
                .setDebugLabel("gyromancy:element_vision_density_a")
                .build(true);
        densityFboB = AdvancedFbo.withSize(width, height)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .addColorTextureBuffer()
                .setDebugLabel("gyromancy:element_vision_density_b")
                .build(true);
        densityWidth = width;
        densityHeight = height;
    }

    private static void freeDensityFbos() {
        if (densityFboA != null) densityFboA.free();
        if (densityFboB != null) densityFboB.free();
        densityFboA = null;
        densityFboB = null;
        densityWidth = -1;
        densityHeight = -1;
    }

    public static void onClientLevelUnload() {
        ElementVisionClientState.clear();
        PREVIOUS_FAR.clear();
        OUTGOING_FAR.clear();
        FADE_IN_STARTS.clear();
        NEAR.free();
        FAR.free();
        freeDensityFbos();
        builtRevision = -1;
        builtPosition = null;
        warnedIrisUnsupported = false;
    }

    private record PatchKey(BlockPos pos, int lodSize, int element) {}

    private record FarPatch(
            PatchKey key, BlockPos pos, float size, float alpha) {}

    private record OutgoingPatch(FarPatch patch, float start) {}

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

    private static final class SplatBuffer {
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
                        .defineVertexBuffer(1, instanceBufferIndex, 0, 36, 1)
                        .setVertexAttribute(1, 1, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 0)
                        .setVertexAttribute(2, 1, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 12)
                        .setVertexAttribute(3, 1, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 24);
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
