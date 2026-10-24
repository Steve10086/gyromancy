package com.astune.gyromancy.client.vision;

import com.astune.gyromancy.Config;
import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.client.compat.iris.IrisRenderBridge;
import com.astune.gyromancy.element.vision.ElementVisionMath;
import com.astune.gyromancy.hint.RuneHintState;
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
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ThreadLocalRandom;

public final class ElementVisionRenderer {

    private static final ResourceLocation PATCH_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_patch");
    private static final ResourceLocation NEAR_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_near");
    private static final ResourceLocation ERODE_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_erode");
    private static final ResourceLocation DILATE_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_dilate");
    private static final ResourceLocation RESOLVE_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_resolve");
    private static final ResourceLocation MIX_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_mix");
    private static final ResourceLocation TEMPORAL_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_temporal");
    private static final ResourceLocation BLUR_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_layer");
    private static final ResourceLocation FINAL_SHADER =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_vision_final");

    private static final float NEAR_POINT_WORLD_SIZE = 1.0F / 32.0F;
    private static final float TRANSITION_TICKS = 20.0F;
    private static final int CELL_STRIDE = 52;
    private static final int FIELD_WIDTH = 320;
    private static final int FIELD_HEIGHT = 180;
    private static final float STAMP_RADIUS = 5.0F;
    private static final float TEMPORAL_CURRENT_WEIGHT = 0.4F;
    private static final float NEAR_SPAWN_CHANCE = 0.5F;
    private static final int NEAR_STRIDE = 36;

    private static final NearBuffer NEAR = new NearBuffer();
    private static final Map<NearKey, List<NearParticle>> NEAR_PARTICLES = new HashMap<>();
    private static final CellBuffer CURRENT_CELLS = new CellBuffer();
    private static final CellBuffer OUTGOING_CELLS = new CellBuffer();
    private static final Map<CellKey, Cell> PREVIOUS_FIELD = new HashMap<>();
    private static final Map<CellKey, Cell> OUTGOING_FIELD = new HashMap<>();

    private static AdvancedFbo coverageFbo;
    private static AdvancedFbo erodedCoverageFbo;
    private static AdvancedFbo openedCoverageFbo;
    private static AdvancedFbo currentColorFbo;
    private static AdvancedFbo outgoingColorFbo;
    private static AdvancedFbo fieldFboA;
    private static AdvancedFbo fieldFboB;
    private static AdvancedFbo historyFieldFbo;
    private static int fieldWidth = -1;
    private static int fieldHeight = -1;

    private static int builtRevision = -1;
    private static Vec3 builtPosition;
    private static long fieldSignature;
    private static boolean outgoingActive;
    private static float outgoingStart;
    private static boolean historyValid;
    private static boolean warnedMissingShader;
    private static boolean warnedIrisUnsupported;

    private ElementVisionRenderer() {}

    public static void onRenderLevelStage(RenderLevelStageEvent event) {
        if (event.getStage() != RenderLevelStageEvent.Stage.AFTER_PARTICLES) return;
        Minecraft minecraft = Minecraft.getInstance();
        if (minecraft.level == null || minecraft.player == null) return;
        if (!Config.ENABLE_ELEMENT_VISION.get()) {
            historyValid = false;
            return;
        }
        if (!RuneHintState.isElementVisionEnabled(minecraft.player)) {
            historyValid = false;
            return;
        }

        ElementVisionClientState.Snapshot snapshot = ElementVisionClientState.current();
        if (snapshot.revision() < 0) {
            historyValid = false;
            return;
        }

        float partialTick = event.getPartialTick().getGameTimeDeltaPartialTick(false);
        float time = minecraft.level.getGameTime() + partialTick;
        if (snapshot.revision() != builtRevision) {
            rebuild(snapshot, minecraft.player.position(), time);
        }
        if (outgoingActive && time - outgoingStart >= TRANSITION_TICKS) {
            outgoingActive = false;
            OUTGOING_FIELD.clear();
            OUTGOING_CELLS.clear();
        }

        if (NEAR.count == 0 && CURRENT_CELLS.count == 0
                && (!outgoingActive || OUTGOING_CELLS.count == 0)) {
            historyValid = false;
            return;
        }

        IrisRenderBridge.Target irisTarget = IrisRenderBridge.currentTarget();
        if (irisTarget != null) {
            historyValid = false;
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
        ShaderProgram erodeShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(ERODE_SHADER);
        ShaderProgram dilateShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(DILATE_SHADER);
        ShaderProgram resolveShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(RESOLVE_SHADER);
        ShaderProgram mixShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(MIX_SHADER);
        ShaderProgram temporalShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(TEMPORAL_SHADER);
        ShaderProgram blurShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(BLUR_SHADER);
        ShaderProgram finalShader = VeilRenderSystem.renderer()
                .getShaderManager().getShader(FINAL_SHADER);
        if (patchShader == null || nearShader == null
                || erodeShader == null || dilateShader == null
                || resolveShader == null || mixShader == null
                || temporalShader == null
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
        Vec3 playerMinusCamera = minecraft.player.position().subtract(cameraPos);
        float nearFadeEnd = snapshot.nearDistance();
        float nearFadeStart = nearFadeEnd * 0.5F;

        if (CURRENT_CELLS.count > 0 || outgoingActive) {
            renderFarField(patchShader, erodeShader, dilateShader, resolveShader,
                    mixShader, temporalShader, blurShader, finalShader,
                    originMinusCamera, playerMinusCamera,
                    nearFadeStart, nearFadeEnd, time);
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
        Map<CellKey, Cell> currentField = new HashMap<>();
        for (ElementVisionClientState.Cell cell : cells) {
            if (isNear(cell, snapshot, nearSqr)) {
                totalNear += sumCounts(cell.counts());
            }
            float[] alphas = new float[ElementType.COUNT];
            boolean any = false;
            for (int element = 0; element < ElementType.COUNT; element++) {
                int count = count(cell.counts(), element);
                if (count <= 0) continue;
                alphas[element] = ElementVisionMath.patchAlpha(
                        count, snapshot.targetPerCell());
                any |= alphas[element] > 0.0F;
            }
            if (any) {
                currentField.put(new CellKey(cell.pos(), cell.lodSize()),
                        new Cell(cell.pos(), cell.lodSize(), alphas));
            }
        }

        long signature = signature(currentField);
        if (signature != fieldSignature) {
            OUTGOING_FIELD.clear();
            OUTGOING_FIELD.putAll(PREVIOUS_FIELD);
            outgoingActive = true;
            outgoingStart = time;
            fieldSignature = signature;
        }

        PREVIOUS_FIELD.clear();
        PREVIOUS_FIELD.putAll(currentField);

        CURRENT_CELLS.upload(currentField.values(), snapshot.origin());
        OUTGOING_CELLS.upload(outgoingActive
                ? OUTGOING_FIELD.values() : List.of(), snapshot.origin());

        int nearBudget = Math.min(
                totalNear, Config.ELEMENT_VISION_MAX_NEAR_POINTS.get());
        Map<NearKey, Integer> nearTargets = new HashMap<>();
        int nearAdded = 0;
        for (ElementVisionClientState.Cell cell : cells) {
            if (!isNear(cell, snapshot, nearSqr)) continue;
            for (int element = 0; element < ElementType.COUNT && nearAdded < nearBudget; element++) {
                int count = count(cell.counts(), element);
                if (count <= 0) continue;
                int add = Math.min(count, nearBudget - nearAdded);
                if (add <= 0) continue;
                nearTargets.merge(new NearKey(cell.pos(), element), add, Integer::sum);
                nearAdded += add;
            }
        }

        Iterator<Map.Entry<NearKey, List<NearParticle>>> iterator =
                NEAR_PARTICLES.entrySet().iterator();
        while (iterator.hasNext()) {
            Map.Entry<NearKey, List<NearParticle>> entry = iterator.next();
            List<NearParticle> particles = entry.getValue();
            particles.removeIf(particle -> time - particle.birthTime >= particle.lifetime);
            if (particles.isEmpty() && !nearTargets.containsKey(entry.getKey())) {
                iterator.remove();
            }
        }

        ThreadLocalRandom random = ThreadLocalRandom.current();
        for (Map.Entry<NearKey, Integer> target : nearTargets.entrySet()) {
            List<NearParticle> particles = NEAR_PARTICLES.computeIfAbsent(
                    target.getKey(), ignored -> new ArrayList<>());
            int missing = target.getValue() - particles.size();
            for (int i = 0; i < missing; i++) {
                if (random.nextFloat() < NEAR_SPAWN_CHANCE) {
                    particles.add(createNearParticle(target.getKey(), time, random));
                }
            }
        }

        int nearTotal = 0;
        for (List<NearParticle> particles : NEAR_PARTICLES.values()) {
            nearTotal += particles.size();
        }
        ByteBuffer nearData = allocate(nearTotal * NEAR_STRIDE);
        for (List<NearParticle> particles : NEAR_PARTICLES.values()) {
            for (NearParticle particle : particles) {
                nearData.putFloat((float) (particle.x - snapshot.origin().getX()));
                nearData.putFloat((float) (particle.y - snapshot.origin().getY()));
                nearData.putFloat((float) (particle.z - snapshot.origin().getZ()));
                nearData.putFloat(particle.red);
                nearData.putFloat(particle.green);
                nearData.putFloat(particle.blue);
                nearData.putFloat(particle.seed);
                nearData.putFloat(particle.birthTime);
                nearData.putFloat(particle.lifetime);
            }
        }
        NEAR.upload(nearData, nearTotal);
    }

    private static NearParticle createNearParticle(NearKey key, float time,
                                                   ThreadLocalRandom random) {
        int color = ElementType.values()[key.element()].color();
        return new NearParticle(
                key.pos().getX() + 0.05F + 0.9F * random.nextFloat(),
                key.pos().getY() + 0.05F + 0.9F * random.nextFloat(),
                key.pos().getZ() + 0.05F + 0.9F * random.nextFloat(),
                ((color >> 16) & 0xFF) / 255.0F,
                ((color >> 8) & 0xFF) / 255.0F,
                (color & 0xFF) / 255.0F,
                random.nextFloat() * 1024.0F,
                time,
                24.0F + random.nextFloat() * 40.0F);
    }

    private static long signature(Map<CellKey, Cell> field) {
        long signature = 0L;
        for (Map.Entry<CellKey, Cell> entry : field.entrySet()) {
            signature += entry.getKey().hashCode() * 0x9E3779B97F4A7C15L
                    + entry.getValue().hashCode() * 0xBF58476D1CE4E5B9L;
        }
        return signature;
    }

    private static void renderFarField(ShaderProgram patchShader, ShaderProgram erodeShader,
                                       ShaderProgram dilateShader, ShaderProgram resolveShader,
                                       ShaderProgram mixShader, ShaderProgram temporalShader,
                                       ShaderProgram blurShader, ShaderProgram finalShader,
                                       Vec3 originMinusCamera, Vec3 playerMinusCamera,
                                       float nearFadeStart, float nearFadeEnd, float time) {
        ensureFieldFbos();
        if (coverageFbo == null || erodedCoverageFbo == null || openedCoverageFbo == null
                || currentColorFbo == null || outgoingColorFbo == null
                || fieldFboA == null || fieldFboB == null || historyFieldFbo == null) {
            return;
        }

        renderCoverage(patchShader, CURRENT_CELLS, originMinusCamera,
                playerMinusCamera, nearFadeStart, nearFadeEnd);
        openCoverage(erodeShader, dilateShader);

        if (outgoingActive) {
            resolveCoverage(resolveShader, currentColorFbo);
            renderCoverage(patchShader, OUTGOING_CELLS, originMinusCamera,
                    playerMinusCamera, nearFadeStart, nearFadeEnd);
            openCoverage(erodeShader, dilateShader);
            resolveCoverage(resolveShader, outgoingColorFbo);

            float progress = Math.min(1.0F, (time - outgoingStart) / TRANSITION_TICKS);
            progress = progress * progress * (3.0F - 2.0F * progress);
            mixFields(mixShader, currentColorFbo, outgoingColorFbo, fieldFboA, progress);
        } else {
            resolveCoverage(resolveShader, fieldFboA);
        }

        blurField(blurShader, fieldFboA, fieldFboB,
                1.0F / fieldWidth, 0.0F);
        blurField(blurShader, fieldFboB, fieldFboA,
                0.0F, 1.0F / fieldHeight);

        AdvancedFbo output = fieldFboA;
        if (historyValid) {
            temporalBlend(temporalShader, fieldFboA, historyFieldFbo, fieldFboB);
            output = fieldFboB;
        }

        AdvancedFbo.getMainFramebuffer().bind(true);
        RenderSystem.disableDepthTest();
        RenderSystem.depthMask(false);
        RenderSystem.enableBlend();
        RenderSystem.blendEquation(GL14.GL_FUNC_ADD);
        RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE_MINUS_SRC_ALPHA);
        finalShader.bind();
        finalShader.setFramebufferSamplers(output);
        finalShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        finalShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        finalShader.clearSamplers();
        ShaderProgram.unbind();

        output.resolveToAdvancedFbo(
                historyFieldFbo, GL11.GL_COLOR_BUFFER_BIT, GL11.GL_NEAREST);
        historyValid = true;

        RenderSystem.defaultBlendFunc();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(true);
        RenderSystem.enableDepthTest();
        RenderSystem.enableCull();
        AdvancedFbo.getMainFramebuffer().bind(true);
    }

    private static void renderCoverage(ShaderProgram patchShader, CellBuffer cells,
                                       Vec3 originMinusCamera, Vec3 playerMinusCamera,
                                       float nearFadeStart, float nearFadeEnd) {
        coverageFbo.bind(true);
        coverageFbo.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.depthMask(false);
        RenderSystem.enableCull();
        GL11.glFrontFace(GL11.GL_CCW);
        RenderSystem.enableBlend();
        RenderSystem.blendEquation(GL14.GL_MAX);
        RenderSystem.blendFunc(GL11.GL_ONE, GL11.GL_ONE);
        patchShader.bind();
        patchShader.setDefaultUniforms(VertexFormat.Mode.QUADS);
        patchShader.getUniform("OriginMinusCamera").setVector(
                (float) originMinusCamera.x,
                (float) originMinusCamera.y,
                (float) originMinusCamera.z);
        patchShader.getUniform("PlayerMinusCamera").setVector(
                (float) playerMinusCamera.x,
                (float) playerMinusCamera.y,
                (float) playerMinusCamera.z);
        patchShader.getUniform("NearFadeStart").setFloat(nearFadeStart);
        patchShader.getUniform("NearFadeEnd").setFloat(nearFadeEnd);
        if (cells.count > 0) {
            cells.vao.bind();
            cells.vao.drawInstanced(cells.count);
            VertexArray.unbind();
        }
        ShaderProgram.unbind();
    }

    private static void openCoverage(ShaderProgram erodeShader, ShaderProgram dilateShader) {
        erodeCoverage(erodeShader);
        dilateCoverage(dilateShader);
    }

    private static void erodeCoverage(ShaderProgram erodeShader) {
        erodedCoverageFbo.bind(true);
        erodedCoverageFbo.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        erodeShader.bind();
        erodeShader.setFramebufferSamplers(coverageFbo);
        erodeShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        setOpenUniforms(erodeShader);
        erodeShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        erodeShader.clearSamplers();
        ShaderProgram.unbind();
    }

    private static void dilateCoverage(ShaderProgram dilateShader) {
        openedCoverageFbo.bind(true);
        openedCoverageFbo.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        dilateShader.bind();
        dilateShader.setFramebufferSamplers(erodedCoverageFbo);
        dilateShader.setTexture("RawSampler0",
                GL11.GL_TEXTURE_2D, coverageFbo.getColorTextureAttachment(0).getId(), 3);
        dilateShader.setTexture("RawSampler1",
                GL11.GL_TEXTURE_2D, coverageFbo.getColorTextureAttachment(1).getId(), 4);
        dilateShader.setTexture("RawSampler2",
                GL11.GL_TEXTURE_2D, coverageFbo.getColorTextureAttachment(2).getId(), 5);
        dilateShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        setOpenUniforms(dilateShader);
        dilateShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        dilateShader.clearSamplers();
        ShaderProgram.unbind();
    }

    private static void setOpenUniforms(ShaderProgram shader) {
        shader.getUniform("StampRadius").setFloat(STAMP_RADIUS);
        shader.getUniform("InvSize").setVector(
                1.0F / fieldWidth, 1.0F / fieldHeight);
    }

    private static void resolveCoverage(ShaderProgram resolveShader, AdvancedFbo target) {
        target.bind(true);
        target.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        resolveShader.bind();
        resolveShader.setFramebufferSamplers(openedCoverageFbo);
        resolveShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        resolveShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        resolveShader.clearSamplers();
        ShaderProgram.unbind();
    }

    private static void mixFields(ShaderProgram mixShader, AdvancedFbo current, AdvancedFbo outgoing,
                                  AdvancedFbo target, float progress) {
        target.bind(true);
        target.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        mixShader.bind();
        mixShader.setTexture("CurrentSampler",
                GL11.GL_TEXTURE_2D, current.getColorTextureAttachment(0).getId(), 0);
        mixShader.setTexture("PreviousSampler",
                GL11.GL_TEXTURE_2D, outgoing.getColorTextureAttachment(0).getId(), 1);
        mixShader.getUniform("MixWeight").setFloat(progress);
        mixShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        mixShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        mixShader.clearSamplers();
        ShaderProgram.unbind();
    }

    private static void temporalBlend(ShaderProgram temporalShader, AdvancedFbo current,
                                      AdvancedFbo history, AdvancedFbo target) {
        target.bind(true);
        target.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        temporalShader.bind();
        temporalShader.setTexture("CurrentSampler",
                GL11.GL_TEXTURE_2D, current.getColorTextureAttachment(0).getId(), 0);
        temporalShader.setTexture("HistorySampler",
                GL11.GL_TEXTURE_2D, history.getColorTextureAttachment(0).getId(), 1);
        temporalShader.getUniform("CurrentWeight").setFloat(TEMPORAL_CURRENT_WEIGHT);
        temporalShader.getUniform("InvSize").setVector(
                1.0F / fieldWidth, 1.0F / fieldHeight);
        temporalShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        temporalShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        temporalShader.clearSamplers();
        ShaderProgram.unbind();
    }

    private static void blurField(ShaderProgram blurShader, AdvancedFbo source, AdvancedFbo target,
                                  float x, float y) {
        target.bind(true);
        target.clear(0.0F, 0.0F, 0.0F, 0.0F, GL11.GL_COLOR_BUFFER_BIT);
        RenderSystem.disableDepthTest();
        RenderSystem.disableBlend();
        RenderSystem.depthMask(false);
        blurShader.bind();
        blurShader.setFramebufferSamplers(source);
        blurShader.setDefaultUniforms(VertexFormat.Mode.TRIANGLE_STRIP);
        blurShader.getUniform("Direction").setVector(x, y);
        blurShader.bindSamplers(0);
        VeilRenderSystem.drawScreenQuad();
        blurShader.clearSamplers();
        ShaderProgram.unbind();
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

    private static void ensureFieldFbos() {
        if (coverageFbo != null && erodedCoverageFbo != null && openedCoverageFbo != null
                && currentColorFbo != null && outgoingColorFbo != null
                && fieldFboA != null && fieldFboB != null && historyFieldFbo != null
                && fieldWidth == FIELD_WIDTH && fieldHeight == FIELD_HEIGHT) {
            return;
        }
        freeFieldFbos();
        coverageFbo = createCoverageFbo(
                "gyromancy:element_vision_coverage");
        erodedCoverageFbo = createCoverageFbo(
                "gyromancy:element_vision_eroded");
        openedCoverageFbo = createCoverageFbo(
                "gyromancy:element_vision_opened");
        currentColorFbo = createColorFbo(
                "gyromancy:element_vision_current");
        outgoingColorFbo = createColorFbo(
                "gyromancy:element_vision_outgoing");
        fieldFboA = createColorFbo(
                "gyromancy:element_vision_field_a");
        fieldFboB = createColorFbo(
                "gyromancy:element_vision_field_b");
        historyFieldFbo = createColorFbo(
                "gyromancy:element_vision_history");
        fieldWidth = FIELD_WIDTH;
        fieldHeight = FIELD_HEIGHT;
        historyValid = false;
    }

    private static AdvancedFbo createCoverageFbo(String label) {
        return AdvancedFbo.withSize(FIELD_WIDTH, FIELD_HEIGHT)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .setFilter(true, true)
                .addColorTextureBuffer()
                .addColorTextureBuffer()
                .addColorTextureBuffer()
                .setDebugLabel(label)
                .build(true);
    }

    private static AdvancedFbo createColorFbo(String label) {
        return AdvancedFbo.withSize(FIELD_WIDTH, FIELD_HEIGHT)
                .setFormat(FramebufferAttachmentDefinition.Format.RGBA16F)
                .setFilter(true, true)
                .addColorTextureBuffer()
                .setDebugLabel(label)
                .build(true);
    }

    private static void freeFieldFbos() {
        if (coverageFbo != null) coverageFbo.free();
        if (erodedCoverageFbo != null) erodedCoverageFbo.free();
        if (openedCoverageFbo != null) openedCoverageFbo.free();
        if (currentColorFbo != null) currentColorFbo.free();
        if (outgoingColorFbo != null) outgoingColorFbo.free();
        if (fieldFboA != null) fieldFboA.free();
        if (fieldFboB != null) fieldFboB.free();
        if (historyFieldFbo != null) historyFieldFbo.free();
        coverageFbo = null;
        erodedCoverageFbo = null;
        openedCoverageFbo = null;
        currentColorFbo = null;
        outgoingColorFbo = null;
        fieldFboA = null;
        fieldFboB = null;
        historyFieldFbo = null;
        fieldWidth = -1;
        fieldHeight = -1;
    }

    public static void onClientLevelUnload() {
        ElementVisionClientState.clear();
        PREVIOUS_FIELD.clear();
        OUTGOING_FIELD.clear();
        NEAR_PARTICLES.clear();
        NEAR.free();
        CURRENT_CELLS.free();
        OUTGOING_CELLS.free();
        freeFieldFbos();
        builtRevision = -1;
        builtPosition = null;
        fieldSignature = 0L;
        outgoingActive = false;
        outgoingStart = 0.0F;
        historyValid = false;
        warnedIrisUnsupported = false;
    }

    private record NearKey(BlockPos pos, int element) {}

    private static final class NearParticle {
        private final double x;
        private final double y;
        private final double z;
        private final float red;
        private final float green;
        private final float blue;
        private final float seed;
        private final float birthTime;
        private final float lifetime;

        private NearParticle(double x, double y, double z,
                             float red, float green, float blue,
                             float seed, float birthTime, float lifetime) {
            this.x = x;
            this.y = y;
            this.z = z;
            this.red = red;
            this.green = green;
            this.blue = blue;
            this.seed = seed;
            this.birthTime = birthTime;
            this.lifetime = lifetime;
        }
    }

    private record CellKey(BlockPos pos, int lodSize) {}

    private static final class Cell {
        private final BlockPos pos;
        private final int lodSize;
        private final float[] alphas;

        private Cell(BlockPos pos, int lodSize, float[] alphas) {
            this.pos = pos;
            this.lodSize = lodSize;
            this.alphas = alphas;
        }

        private float totalAlpha() {
            float total = 0.0F;
            for (float alpha : alphas) total += alpha;
            return total;
        }

        @Override
        public boolean equals(Object obj) {
            if (this == obj) return true;
            if (!(obj instanceof Cell other)) return false;
            return lodSize == other.lodSize
                    && pos.equals(other.pos)
                    && Arrays.equals(alphas, other.alphas);
        }

        @Override
        public int hashCode() {
            return 31 * (31 * pos.hashCode() + lodSize) + Arrays.hashCode(alphas);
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
                        .defineVertexBuffer(0, bufferIndex, 0, NEAR_STRIDE, 0)
                        .setVertexAttribute(0, 0, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 0)
                        .setVertexAttribute(1, 0, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 12)
                        .setVertexAttribute(2, 0, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 24)
                        .setVertexAttribute(3, 0, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 28)
                        .setVertexAttribute(4, 0, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 32);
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

    private static final class CellBuffer {
        private VertexArray vao;
        private int instanceBufferIndex;
        private int count;

        private void upload(Iterable<Cell> cells, BlockPos origin) {
            List<Cell> sorted = new ArrayList<>();
            for (Cell cell : cells) sorted.add(cell);
            sorted.sort(Comparator.comparingDouble(Cell::totalAlpha).reversed());
            count = sorted.size();
            if (count <= 0) return;

            ByteBuffer data = allocate(count * CELL_STRIDE);
            for (Cell cell : sorted) {
                writeCell(data, cell, origin);
            }
            data.flip();

            if (vao == null) {
                vao = VertexArray.create();
                BufferBuilder builder = RenderSystem.renderThreadTesselator()
                        .begin(VertexFormat.Mode.QUADS, DefaultVertexFormat.POSITION);
                addCube(builder);
                MeshData mesh = builder.buildOrThrow();
                vao.upload(mesh, VertexArray.DrawUsage.STATIC);
                instanceBufferIndex = vao.getOrCreateBuffer(1);
                vao.editFormat()
                        .defineVertexBuffer(1, instanceBufferIndex, 0, CELL_STRIDE, 1)
                        .setVertexAttribute(1, 1, 3,
                                VertexArrayBuilder.DataType.FLOAT, false, 0)
                        .setVertexAttribute(2, 1, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 12)
                        .setVertexAttribute(3, 1, 4,
                                VertexArrayBuilder.DataType.FLOAT, false, 16)
                        .setVertexAttribute(4, 1, 4,
                                VertexArrayBuilder.DataType.FLOAT, false, 32)
                        .setVertexAttribute(5, 1, 1,
                                VertexArrayBuilder.DataType.FLOAT, false, 48);
            }
            VertexArray.upload(
                    instanceBufferIndex, data, VertexArray.DrawUsage.STREAM);
        }

        private static void writeCell(ByteBuffer data, Cell cell, BlockPos origin) {
            float half = cell.lodSize * 0.5F;
            data.putFloat((float) (cell.pos.getX() - origin.getX()) + half);
            data.putFloat((float) (cell.pos.getY() - origin.getY()) + half);
            data.putFloat((float) (cell.pos.getZ() - origin.getZ()) + half);
            data.putFloat(cell.lodSize);
            for (int element = 0; element < ElementType.COUNT; element++) {
                data.putFloat(cell.alphas[element]);
            }
        }

        private static void addCube(BufferBuilder builder) {
            addQuad(builder,
                    0.5F, -0.5F, -0.5F,
                    0.5F, 0.5F, -0.5F,
                    0.5F, 0.5F, 0.5F,
                    0.5F, -0.5F, 0.5F);
            addQuad(builder,
                    -0.5F, -0.5F, 0.5F,
                    -0.5F, 0.5F, 0.5F,
                    -0.5F, 0.5F, -0.5F,
                    -0.5F, -0.5F, -0.5F);
            addQuad(builder,
                    -0.5F, 0.5F, 0.5F,
                    0.5F, 0.5F, 0.5F,
                    0.5F, 0.5F, -0.5F,
                    -0.5F, 0.5F, -0.5F);
            addQuad(builder,
                    -0.5F, -0.5F, -0.5F,
                    0.5F, -0.5F, -0.5F,
                    0.5F, -0.5F, 0.5F,
                    -0.5F, -0.5F, 0.5F);
            addQuad(builder,
                    -0.5F, -0.5F, 0.5F,
                    0.5F, -0.5F, 0.5F,
                    0.5F, 0.5F, 0.5F,
                    -0.5F, 0.5F, 0.5F);
            addQuad(builder,
                    0.5F, -0.5F, -0.5F,
                    -0.5F, -0.5F, -0.5F,
                    -0.5F, 0.5F, -0.5F,
                    0.5F, 0.5F, -0.5F);
        }

        private static void addQuad(BufferBuilder builder,
                                    float x0, float y0, float z0,
                                    float x1, float y1, float z1,
                                    float x2, float y2, float z2,
                                    float x3, float y3, float z3) {
            builder.addVertex(x0, y0, z0);
            builder.addVertex(x1, y1, z1);
            builder.addVertex(x2, y2, z2);
            builder.addVertex(x3, y3, z3);
        }

        private void clear() {
            count = 0;
        }

        private void free() {
            count = 0;
            if (vao != null) vao.free();
            vao = null;
            instanceBufferIndex = 0;
        }
    }
}
