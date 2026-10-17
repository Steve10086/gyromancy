package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.entity.projectile.LightSwordEntity;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.blaze3d.vertex.VertexConsumer;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.client.renderer.entity.EntityRenderer;
import net.minecraft.client.renderer.entity.EntityRendererProvider;
import net.minecraft.client.renderer.texture.TextureAtlas;
import net.minecraft.resources.ResourceLocation;
import org.joml.Quaternionf;
import org.joml.Vector3f;

/** Texture-free, full-bright sword geometry with a pale gold outer glow. */
public final class LightSwordRenderer extends EntityRenderer<LightSwordEntity> {
    public LightSwordRenderer(EntityRendererProvider.Context context) {
        super(context);
        shadowRadius = 0.0F;
    }

    @Override
    public void render(LightSwordEntity sword, float yaw, float partialTick,
                       PoseStack poses, MultiBufferSource buffers, int packedLight) {
        poses.pushPose();
        poses.mulPose(new Quaternionf().rotationTo(new Vector3f(0.0F, 0.0F, 1.0F),
                sword.direction().toVector3f()));
        float size = sword.swordSize();
        poses.scale(size, size, size);
        VertexConsumer vertices = buffers.getBuffer(RenderType.lightning());
        PoseStack.Pose pose = poses.last();
        blade(pose, vertices, 0.11F, 0.045F, 0x65FFD767);
        blade(pose, vertices, 0.065F, 0.022F, 0xFFFFF6CD);
        box(pose, vertices, -0.19F, -0.045F, -0.81F, 0.19F, 0.045F, -0.74F, 0xD9FFD767);
        box(pose, vertices, -0.03F, -0.03F, -1.0F, 0.03F, 0.03F, -0.81F, 0xE6FFF6CD);
        poses.popPose();
        super.render(sword, yaw, partialTick, poses, buffers, packedLight);
    }

    private static void blade(PoseStack.Pose pose, VertexConsumer vertices,
                               float width, float depth, int color) {
        float[][] base = {{-width, 0.0F}, {0.0F, depth}, {width, 0.0F}, {0.0F, -depth}};
        for (int index = 0; index < 4; index++) {
            float[] from = base[index];
            float[] to = base[(index + 1) % 4];
            vertex(pose, vertices, 0.0F, 0.0F, 0.0F, color);
            vertex(pose, vertices, from[0], from[1], -0.76F, color);
            vertex(pose, vertices, to[0], to[1], -0.76F, color);
            vertex(pose, vertices, 0.0F, 0.0F, 0.0F, color);
        }
    }

    private static void box(PoseStack.Pose pose, VertexConsumer vertices,
                             float x0, float y0, float z0, float x1, float y1, float z1, int color) {
        float[][] points = {
                {x0, y0, z0}, {x1, y0, z0}, {x1, y1, z0}, {x0, y1, z0},
                {x0, y0, z1}, {x1, y0, z1}, {x1, y1, z1}, {x0, y1, z1}
        };
        int[][] faces = {{0, 3, 2, 1}, {4, 5, 6, 7}, {0, 1, 5, 4},
                {3, 7, 6, 2}, {0, 4, 7, 3}, {1, 2, 6, 5}};
        for (int[] face : faces) {
            for (int index : face) {
                float[] point = points[index];
                vertex(pose, vertices, point[0], point[1], point[2], color);
            }
        }
    }

    private static void vertex(PoseStack.Pose pose, VertexConsumer vertices,
                                float x, float y, float z, int color) {
        vertices.addVertex(pose, x, y, z).setColor(color);
    }

    @Override
    public ResourceLocation getTextureLocation(LightSwordEntity sword) {
        return TextureAtlas.LOCATION_BLOCKS;
    }
}
