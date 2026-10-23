package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.array.hint.SyntaxModel;
import com.astune.gyromancy.registry.GyromancyRegistries;
import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasDataHolder;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.IPixelMatrix;
import com.astune.painter.network.ClientCanvasCache;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.util.Mth;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

import java.util.Optional;

/** Reads the pointed rune pixel and its already-composed client structure. */
public final class WorldRuneHintProvider {
    private WorldRuneHintProvider() {}

    public static Optional<RuneHintData> acquire(Minecraft minecraft) {
        if (minecraft == null || minecraft.level == null || minecraft.player == null) {
            return Optional.empty();
        }
        HitResult target = minecraft.hitResult;
        if (!(target instanceof BlockHitResult hit) || target.getType() != HitResult.Type.BLOCK) {
            return Optional.empty();
        }

        BlockPos pos = hit.getBlockPos();
        CanvasData data = ClientCanvasCache.getCanvas(pos);
        if (data == null && minecraft.level.getBlockEntity(pos)
                instanceof CanvasDataHolder holder) {
            data = holder.painter$getCanvasData();
        }
        if (data == null) return Optional.empty();

        CanvasFace face = data.getFaceAtHit(pos, hit);
        if (face == null) return Optional.empty();
        int[] pixel = pixelAt(pos, face, hit.getLocation());
        if (pixel == null) return Optional.empty();

        int symbolValue = face.getEffectValue(
                ManaPixelDetector.SYMBOL_ID_KEY, pixel[0], pixel[1]);
        if (symbolValue <= 0) return Optional.empty();
        SymbolTemplate template = GyromancyRegistries.SYMBOL.byId(symbolValue - 1);
        if (template == null) return Optional.empty();

        int glyphId = face.getEffectValue(
                ManaPixelDetector.GLYPH_ID_KEY, pixel[0], pixel[1]);
        Optional<SyntaxModel.Hover> hint = glyphId <= 0
                ? Optional.empty()
                : ClientGlyphStructure.hintForGlyph(glyphId);
        return Optional.of(new RuneHintData(
                template.id(),
                template.defaultRole(),
                hint));
    }

    private static int[] pixelAt(BlockPos pos, CanvasFace face, Vec3 hit) {
        IPixelMatrix pixels = face.pixels();
        int width = pixels.getWidth();
        int height = pixels.getHeight();
        if (width <= 0 || height <= 0) return null;

        Vec3 origin = Vec3.atCenterOf(pos).add(face.corner0());
        Vec3 uAxis = face.corner1().subtract(face.corner0());
        Vec3 vAxis = face.corner3().subtract(face.corner0());
        double uLength = uAxis.lengthSqr();
        double vLength = vAxis.lengthSqr();
        if (uLength < 1.0E-12 || vLength < 1.0E-12) return null;

        Vec3 relative = hit.subtract(origin);
        double normalizedU = relative.dot(uAxis) / uLength;
        double normalizedV = relative.dot(vAxis) / vLength;
        if (normalizedU < 0.0 || normalizedU > 1.0
                || normalizedV < 0.0 || normalizedV > 1.0) {
            return null;
        }
        return new int[]{
                Mth.clamp((int) (normalizedU * width), 0, width - 1),
                Mth.clamp((int) (normalizedV * height), 0, height - 1)
        };
    }
}
