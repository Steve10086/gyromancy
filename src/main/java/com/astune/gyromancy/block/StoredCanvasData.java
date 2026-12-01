package com.astune.gyromancy.block;

import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.PixelMatrix;
import com.mojang.serialization.Codec;
import net.minecraft.core.Direction;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * Immutable, value-equal snapshot of a Pigmentum {@link CanvasData} stored as
 * a Minecraft item {@code DataComponentType}. Two items with identical canvas
 * contents (or both empty/absent) share equal components and stack together.
 */
public final class StoredCanvasData {
    public static final StoredCanvasData EMPTY = new StoredCanvasData(List.of());

    public static final Codec<StoredCanvasData> CODEC = CanvasData.CODEC.xmap(
            StoredCanvasData::fromCanvasData,
            StoredCanvasData::toCanvasData);

    public static final StreamCodec<RegistryFriendlyByteBuf, StoredCanvasData> STREAM_CODEC =
            CanvasData.STREAM_CODEC.map(
                    StoredCanvasData::fromCanvasData,
                    StoredCanvasData::toCanvasData);

    private final List<StoredFace> faces;
    private final int hashCode;

    private StoredCanvasData(List<StoredFace> faces) {
        this.faces = List.copyOf(faces);
        this.hashCode = Objects.hashCode(this.faces);
    }

    public static StoredCanvasData fromCanvasData(CanvasData data) {
        if (data == null || data.isEmpty()) return EMPTY;
        List<StoredFace> storedFaces = new ArrayList<>();
        for (CanvasFace face : data.faces()) {
            StoredFace stored = StoredFace.fromCanvasFace(face);
            if (stored != null) {
                storedFaces.add(stored);
            }
        }
        if (storedFaces.isEmpty()) return EMPTY;
        storedFaces.sort(Comparator
                .comparingInt((StoredFace f) -> f.primaryFace.ordinal())
                .thenComparingDouble(f -> f.corner0.x)
                .thenComparingDouble(f -> f.corner0.y)
                .thenComparingDouble(f -> f.corner0.z));
        return new StoredCanvasData(storedFaces);
    }

    public CanvasData toCanvasData() {
        if (faces.isEmpty()) return CanvasData.empty();
        List<CanvasFace> out = new ArrayList<>(faces.size());
        for (StoredFace face : faces) {
            out.add(face.toCanvasFace());
        }
        return new CanvasData(out);
    }

    public boolean isEmpty() {
        return faces.isEmpty();
    }

    public List<StoredFace> faces() {
        return faces;
    }

    @Override
    public boolean equals(Object obj) {
        if (this == obj) return true;
        if (!(obj instanceof StoredCanvasData other)) return false;
        return this.hashCode == other.hashCode && Objects.equals(this.faces, other.faces);
    }

    @Override
    public int hashCode() {
        return hashCode;
    }

    public static final class StoredFace {
        private final Direction primaryFace;
        private final Vec3 corner0;
        private final Vec3 corner1;
        private final Vec3 corner2;
        private final Vec3 corner3;
        private final int width;
        private final int height;
        private final int[] pixels;
        private final List<EffectLayer> effectLayers;
        private final int hashCode;

        private StoredFace(Direction primaryFace,
                           Vec3 corner0, Vec3 corner1, Vec3 corner2, Vec3 corner3,
                           int width, int height, int[] pixels,
                           List<EffectLayer> effectLayers) {
            this.primaryFace = primaryFace;
            this.corner0 = corner0;
            this.corner1 = corner1;
            this.corner2 = corner2;
            this.corner3 = corner3;
            this.width = width;
            this.height = height;
            this.pixels = pixels.clone();
            this.effectLayers = List.copyOf(effectLayers);
            this.hashCode = computeHashCode();
        }

        private int computeHashCode() {
            int result = Objects.hash(primaryFace, corner0, corner1, corner2, corner3, width, height, effectLayers);
            result = 31 * result + Arrays.hashCode(pixels);
            return result;
        }

        private static StoredFace fromCanvasFace(CanvasFace face) {
            if (face == null) return null;
            int w = face.pixels().getWidth();
            int h = face.pixels().getHeight();
            int[] rawPixels = face.pixels().getPixels();
            boolean hasAnyContent = hasNonZero(rawPixels);

            List<EffectLayer> layers = new ArrayList<>();
            for (Map.Entry<String, int[]> entry : face.getEffectLayers().entrySet()) {
                String key = entry.getKey();
                if (ManaPixelDetector.GLYPH_ID_KEY.equals(key)
                        || ManaPixelDetector.SYMBOL_ID_KEY.equals(key)) {
                    continue;
                }
                int[] values = entry.getValue();
                if (values != null && hasNonZero(values)) {
                    hasAnyContent = true;
                    layers.add(new EffectLayer(key, values.clone()));
                }
            }
            if (!hasAnyContent) return null;
            layers.sort(Comparator.comparing(EffectLayer::key));
            return new StoredFace(
                    face.primaryFace(),
                    face.corner0(),
                    face.corner1(),
                    face.corner2(),
                    face.corner3(),
                    w, h,
                    rawPixels,
                    layers);
        }

        private static boolean hasNonZero(int[] values) {
            if (values == null) return false;
            for (int v : values) {
                if (v != 0) return true;
            }
            return false;
        }

        private CanvasFace toCanvasFace() {
            PixelMatrix matrix = new PixelMatrix(width, height);
            int[] copy = pixels.clone();
            System.arraycopy(copy, 0, matrix.getPixels(), 0, Math.min(copy.length, matrix.getPixels().length));
            Map<String, int[]> effects = new HashMap<>(effectLayers.size());
            for (EffectLayer layer : effectLayers) {
                effects.put(layer.key(), layer.values().clone());
            }
            return new CanvasFace(primaryFace, corner0, corner1, corner2, corner3, matrix, effects);
        }

        @Override
        public boolean equals(Object obj) {
            if (this == obj) return true;
            if (!(obj instanceof StoredFace other)) return false;
            return this.hashCode == other.hashCode
                    && this.width == other.width
                    && this.height == other.height
                    && this.primaryFace == other.primaryFace
                    && Objects.equals(this.corner0, other.corner0)
                    && Objects.equals(this.corner1, other.corner1)
                    && Objects.equals(this.corner2, other.corner2)
                    && Objects.equals(this.corner3, other.corner3)
                    && Arrays.equals(this.pixels, other.pixels)
                    && Objects.equals(this.effectLayers, other.effectLayers);
        }

        @Override
        public int hashCode() {
            return hashCode;
        }
    }

    public static final class EffectLayer {
        private final String key;
        private final int[] values;
        private final int hashCode;

        private EffectLayer(String key, int[] values) {
            this.key = key;
            this.values = values.clone();
            this.hashCode = 31 * Objects.hashCode(key) + Arrays.hashCode(this.values);
        }

        public String key() {
            return key;
        }

        public int[] values() {
            return values;
        }

        @Override
        public boolean equals(Object obj) {
            if (this == obj) return true;
            if (!(obj instanceof EffectLayer other)) return false;
            return this.hashCode == other.hashCode
                    && Objects.equals(this.key, other.key)
                    && Arrays.equals(this.values, other.values);
        }

        @Override
        public int hashCode() {
            return hashCode;
        }
    }
}
