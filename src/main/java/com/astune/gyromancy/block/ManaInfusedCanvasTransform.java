package com.astune.gyromancy.block;

import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.PixelMatrix;
import net.minecraft.core.Direction;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Pure canvas-data transformation helpers for {@link ManaInfusedStoneBricksBlock}:
 * stripping compiled glyph/symbol marks and rotating painted faces around the Y axis.
 */
public final class ManaInfusedCanvasTransform {
    private ManaInfusedCanvasTransform() {}

    /**
     * Returns the number of 90-degree clockwise Y-axis steps (0..3) from
     * {@code from} to {@code to} for horizontal directions.
     */
    public static int clockwiseSteps(Direction from, Direction to) {
        return Math.floorMod(horizontalIndex(to) - horizontalIndex(from), 4);
    }

    private static int horizontalIndex(Direction dir) {
        if (dir == null) return 0;
        return switch (dir) {
            case NORTH -> 0;
            case EAST -> 1;
            case SOUTH -> 2;
            case WEST -> 3;
            default -> 0;
        };
    }

    /**
     * Deep-copies {@code data} while clearing compiled glyph/symbol effect
     * layers so ink strokes and mana layers remain intact for re-recognition.
     */
    public static CanvasData stripGlyphMarks(CanvasData data) {
        if (data == null || data.isEmpty()) return CanvasData.empty();
        List<CanvasFace> copiedFaces = new ArrayList<>(data.faces().size());
        for (CanvasFace face : data.faces()) {
            PixelMatrix pixels = face.pixels().copy();
            Map<String, int[]> effects = new HashMap<>();
            for (Map.Entry<String, int[]> entry : face.getEffectLayers().entrySet()) {
                String key = entry.getKey();
                if (ManaPixelDetector.GLYPH_ID_KEY.equals(key)
                        || ManaPixelDetector.SYMBOL_ID_KEY.equals(key)) {
                    continue;
                }
                int[] layer = entry.getValue();
                if (layer != null) {
                    effects.put(key, layer.clone());
                }
            }
            copiedFaces.add(new CanvasFace(
                    face.primaryFace(),
                    face.corner0(),
                    face.corner1(),
                    face.corner2(),
                    face.corner3(),
                    pixels,
                    effects));
        }
        return new CanvasData(copiedFaces);
    }

    /**
     * Rotates every face of {@code data} clockwise around the Y axis by
     * {@code clockwiseSteps * 90} degrees while preserving canonical face corners.
     */
    public static CanvasData rotateCanvasData(CanvasData data, int clockwiseSteps) {
        if (data == null || data.isEmpty()) return CanvasData.empty();
        int steps = Math.floorMod(clockwiseSteps, 4);
        if (steps == 0) return stripGlyphMarks(data);

        List<CanvasFace> rotatedFaces = new ArrayList<>(data.faces().size());
        for (CanvasFace oldFace : data.faces()) {
            rotatedFaces.add(rotateFace(oldFace, steps));
        }
        return new CanvasData(rotatedFaces);
    }

    private static CanvasFace rotateFace(CanvasFace oldFace, int steps) {
        Direction newDir = rotateDirectionCW(oldFace.primaryFace(), steps);
        Vec3 newCenter = rotateVecYCW(oldFace.centerOffset(), steps);

        int oldW = oldFace.pixels().getWidth();
        int oldH = oldFace.pixels().getHeight();
        boolean swapDims = (oldFace.primaryFace() == Direction.UP || oldFace.primaryFace() == Direction.DOWN)
                && (steps % 2 == 1);
        int newW = swapDims ? oldH : oldW;
        int newH = swapDims ? oldW : oldH;

        PixelMatrix newPixels = new PixelMatrix(newW, newH);
        Map<String, int[]> newEffects = new HashMap<>();
        for (String key : oldFace.getEffectLayers().keySet()) {
            if (ManaPixelDetector.GLYPH_ID_KEY.equals(key)
                    || ManaPixelDetector.SYMBOL_ID_KEY.equals(key)) {
                continue;
            }
            newEffects.put(key, new int[newW * newH]);
        }

        CanvasFace canonical = new CanvasFace(newDir, newCenter, newPixels, newEffects);

        Vec3 oldOrigin = oldFace.corner0();
        Vec3 oldAxisU = oldFace.corner1().subtract(oldOrigin);
        Vec3 oldAxisV = oldFace.corner3().subtract(oldOrigin);

        Vec3 newOrigin = canonical.corner0();
        Vec3 newAxisU = canonical.corner1().subtract(newOrigin);
        Vec3 newAxisV = canonical.corner3().subtract(newOrigin);
        double newULenSq = Math.max(1.0E-9, newAxisU.lengthSqr());
        double newVLenSq = Math.max(1.0E-9, newAxisV.lengthSqr());

        for (int py = 0; py < oldH; py++) {
            double v = (py + 0.5) / oldH;
            for (int px = 0; px < oldW; px++) {
                int pixel = oldFace.pixels().getPixel(px, py);
                double u = (px + 0.5) / oldW;

                Vec3 oldPoint = oldOrigin.add(oldAxisU.scale(u)).add(oldAxisV.scale(v));
                Vec3 rotPoint = rotateVecYCW(oldPoint, steps);
                Vec3 rel = rotPoint.subtract(newOrigin);

                double nu = rel.dot(newAxisU) / newULenSq;
                double nv = rel.dot(newAxisV) / newVLenSq;
                int npx = Math.clamp((int) Math.floor(nu * newW), 0, newW - 1);
                int npy = Math.clamp((int) Math.floor(nv * newH), 0, newH - 1);

                if (pixel != 0) {
                    newPixels.setPixel(npx, npy, pixel);
                }
                int oldIdx = py * oldW + px;
                int newIdx = npy * newW + npx;
                for (Map.Entry<String, int[]> entry : newEffects.entrySet()) {
                    int[] oldLayer = oldFace.getEffectLayer(entry.getKey());
                    if (oldLayer != null && oldIdx < oldLayer.length) {
                        entry.getValue()[newIdx] = oldLayer[oldIdx];
                    }
                }
            }
        }
        return canonical;
    }

    private static Direction rotateDirectionCW(Direction dir, int steps) {
        Direction result = dir;
        if (result == Direction.UP || result == Direction.DOWN) return result;
        for (int i = 0; i < steps; i++) {
            result = result.getClockWise();
        }
        return result;
    }

    private static Vec3 rotateVecYCW(Vec3 vec, int steps) {
        double x = vec.x;
        double y = vec.y;
        double z = vec.z;
        for (int i = 0; i < steps; i++) {
            double nextX = -z;
            double nextZ = x;
            x = nextX;
            z = nextZ;
        }
        return new Vec3(x, y, z);
    }
}
