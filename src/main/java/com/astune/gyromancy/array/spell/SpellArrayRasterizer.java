package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.ink.InkRegistry;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.UUID;

/**
 * Bakes a configured spell array into a {@link CanvasDocument}: ring outlines
 * and oriented rune patterns are rasterized, and one {@link CanvasGlyph} per
 * node is emitted with its final front, size, footprint, and pixel cells.
 *
 * <p>All glyphs carry a huge fixed mana value, so placed arrays have no
 * elemental shortage. This class only bakes structure and pixels; operator
 * matching and compilation remain on the mainline canvas compiler.
 */
public final class SpellArrayRasterizer {
    public static final double INFINITE_MANA = 1.0E12;

    private static final int TEMPLATE_SIZE = 32;
    private static final int RING_COLOR = 0xFFFFFFFF;
    private static final int RING_INK_EFFECT = InkRegistry.CREATIVE_MANA_ID;
    private static final double RING_THICKNESS_FRACTION = 0.08;
    private static final int MIN_RING_THICKNESS = 2;

    private SpellArrayRasterizer() {}

    @FunctionalInterface
    public interface TemplateResolver {
        /** Returns the template for a symbol id, or {@code null} when unknown. */
        SymbolTemplate resolve(ResourceLocation symbolId);
    }

    /**
     * The baked document plus the glyph UUIDs in configured pre-order, so the
     * placement service can restore the user-visible sequence order.
     */
    public record Result(CanvasDocument document, List<UUID> preOrderGlyphs) {}

    public static Result rasterize(SpellArrayConfig config, TemplateResolver resolver) {
        if (config.isEmpty()) {
            throw new IllegalArgumentException("Spell array config has no children");
        }
        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        double outerCircleSize = root.radius() * 2.0;

        int physicalSize = (int) Math.clamp(
                (long) Math.ceil(outerCircleSize - 1.0E-6), 1,
                CanvasDocument.MAX_PHYSICAL_SIZE);
        int resolutionScale = (int) Math.clamp(
                (long) Math.ceil(outerCircleSize * 4.0), 2,
                CanvasDocument.MAX_RESOLUTION_SCALE);
        int resolution = CanvasDocument.PIXELS_PER_BLOCK * resolutionScale;
        double pixelsPerBlock = resolution / outerCircleSize;

        Raster raster = new Raster(resolution);
        List<CanvasGlyph> glyphs = new ArrayList<>();
        List<UUID> preOrder = new ArrayList<>();
        writeGroup(raster, root, 0.0, 0.0, outerCircleSize, pixelsPerBlock,
                resolver, glyphs, preOrder);

        CanvasDocument document = new CanvasDocument(
                physicalSize, physicalSize, resolutionScale,
                raster.colors, raster.effects, glyphs, List.of());
        return new Result(document, List.copyOf(preOrder));
    }

    private static void writeGroup(Raster raster,
                                   SpellArrayLayout.PlacedGroup group,
                                   double centerU,
                                   double centerV,
                                   double outerCircleSize,
                                   double pixelsPerBlock,
                                   TemplateResolver resolver,
                                   List<CanvasGlyph> glyphs,
                                   List<UUID> preOrder) {
        SymbolTemplate circleTemplate = resolver.resolve(group.spec().circleSymbolId());
        List<Integer> circleCells = null;
        if (circleTemplate != null
                && circleTemplate.defaultRole() == SymbolRole.OUTER_CIRCLE
                && circleTemplate.pattern().length > 0) {
            int color = circleTemplate.glyphColor();
            if ((color >>> 24) == 0) color = 0xFFFFFFFF;
            circleCells = stampPattern(raster, circleTemplate, centerU, centerV,
                    group.radius() * 2.0, 0, pixelsPerBlock, color);
        }
        if (circleCells == null || circleCells.isEmpty()) {
            int centerPixelX = raster.pixelFor(0.5 + centerU / outerCircleSize);
            int centerPixelY = raster.pixelFor(0.5 - centerV / outerCircleSize);
            int radiusPixels = Math.max(1,
                    (int) Math.round(group.radius() * pixelsPerBlock));
            int thickness = Math.max(MIN_RING_THICKNESS,
                    (int) Math.round(radiusPixels * RING_THICKNESS_FRACTION));
            circleCells = drawRing(raster, centerPixelX, centerPixelY,
                    radiusPixels, thickness);
        }

        UUID groupUuid = UUID.randomUUID();
        glyphs.add(new CanvasGlyph(
                groupUuid,
                group.spec().circleSymbolId(),
                1.0F,
                SymbolRole.OUTER_CIRCLE,
                SpellSymbolOrientation.UP.frontX(),
                SpellSymbolOrientation.UP.frontY(),
                group.radius() * 2.0,
                group.radius() * 2.0,
                0.5 + (centerU - group.radius()) / outerCircleSize,
                0.5 + (centerU + group.radius()) / outerCircleSize,
                0.5 - (centerV + group.radius()) / outerCircleSize,
                0.5 - (centerV - group.radius()) / outerCircleSize,
                toCellArray(circleCells),
                infiniteMana()));
        preOrder.add(groupUuid);

        for (SpellArrayLayout.PlacedNode child : group.children()) {
            double childU = centerU + child.centerU();
            double childV = centerV + child.centerV();
            if (child instanceof SpellArrayLayout.PlacedGroup nested) {
                writeGroup(raster, nested, childU, childV, outerCircleSize,
                        pixelsPerBlock, resolver, glyphs, preOrder);
            } else if (child instanceof SpellArrayLayout.PlacedRune rune) {
                writeRune(raster, rune, childU, childV, outerCircleSize,
                        pixelsPerBlock, resolver, glyphs, preOrder);
            }
        }
    }

    private static void writeRune(Raster raster,
                                  SpellArrayLayout.PlacedRune rune,
                                  double centerU,
                                  double centerV,
                                  double outerCircleSize,
                                  double pixelsPerBlock,
                                  TemplateResolver resolver,
                                  List<CanvasGlyph> glyphs,
                                  List<UUID> preOrder) {
        SymbolTemplate template = resolver.resolve(rune.spec().symbolId());
        if (template == null || template.pattern().length == 0) return;

        double size = rune.spec().size();
        int color = template.glyphColor();
        if ((color >>> 24) == 0) color = 0xFFFFFFFF;
        List<Integer> cells = stampPattern(raster, template, centerU, centerV, size,
                rune.spec().orientation().rotationDegrees(), pixelsPerBlock, color);
        if (cells == null || cells.isEmpty()) {
            double boxLeft = raster.resolution * 0.5 + (centerU - size * 0.5) * pixelsPerBlock;
            double boxTop = raster.resolution * 0.5 - (centerV + size * 0.5) * pixelsPerBlock;
            int fallbackX = (int) Math.floor(boxLeft + size * pixelsPerBlock * 0.5);
            int fallbackY = (int) Math.floor(boxTop + size * pixelsPerBlock * 0.5);
            if (!raster.plot(fallbackX, fallbackY, color, RING_INK_EFFECT)) return;
            cells = List.of(fallbackY * raster.resolution + fallbackX);
        }

        UUID runeUuid = UUID.randomUUID();
        glyphs.add(new CanvasGlyph(
                runeUuid,
                rune.spec().symbolId(),
                1.0F,
                template.defaultRole(),
                rune.spec().orientation().frontX(),
                rune.spec().orientation().frontY(),
                size,
                size,
                0.5 + (centerU - size * 0.5) / outerCircleSize,
                0.5 + (centerU + size * 0.5) / outerCircleSize,
                0.5 - (centerV + size * 0.5) / outerCircleSize,
                0.5 - (centerV - size * 0.5) / outerCircleSize,
                toCellArray(cells),
                infiniteMana()));
        preOrder.add(runeUuid);
    }

    private static List<Integer> stampPattern(Raster raster,
                                              SymbolTemplate template,
                                              double centerU,
                                              double centerV,
                                              double size,
                                              int rotationDegrees,
                                              double pixelsPerBlock,
                                              int color) {
        if (template == null || template.pattern().length == 0) return null;
        double boxLeft = raster.resolution * 0.5 + (centerU - size * 0.5) * pixelsPerBlock;
        double boxTop = raster.resolution * 0.5 - (centerV + size * 0.5) * pixelsPerBlock;
        double boxSize = size * pixelsPerBlock;

        int[][] pattern = rotatePattern(template.pattern(), rotationDegrees);
        int patternHeight = pattern.length;
        int patternWidth = patternHeight == 0 ? 0 : pattern[0].length;
        if (patternHeight == 0 || patternWidth == 0) return null;

        int left = (int) Math.floor(boxLeft);
        int top = (int) Math.floor(boxTop);
        int right = (int) Math.ceil(boxLeft + boxSize);
        int bottom = (int) Math.ceil(boxTop + boxSize);
        List<Integer> cells = new ArrayList<>();
        for (int y = top; y < bottom; y++) {
            double sampleY = (y + 0.5 - boxTop) / boxSize;
            if (sampleY < 0.0 || sampleY >= 1.0) continue;
            int patternY = Math.clamp((int) (sampleY * patternHeight), 0, patternHeight - 1);
            for (int x = left; x < right; x++) {
                double sampleX = (x + 0.5 - boxLeft) / boxSize;
                if (sampleX < 0.0 || sampleX >= 1.0) continue;
                int patternX = Math.clamp((int) (sampleX * patternWidth), 0, patternWidth - 1);
                if (pattern[patternY][patternX] == 0) continue;
                if (raster.plot(x, y, color, RING_INK_EFFECT)) {
                    cells.add(y * raster.resolution + x);
                }
            }
        }
        return List.copyOf(cells);
    }

    private static List<Integer> drawRing(Raster raster,
                                          int centerX,
                                          int centerY,
                                          int radius,
                                          int thickness) {
        List<Integer> cells = new ArrayList<>();
        double outer = radius + thickness * 0.5;
        int extent = (int) Math.ceil(outer);
        for (int dy = -extent; dy <= extent; dy++) {
            for (int dx = -extent; dx <= extent; dx++) {
                double distance = Math.sqrt((double) dx * dx + (double) dy * dy);
                if (Math.abs(distance - radius) > thickness * 0.5) continue;
                if (raster.plot(centerX + dx, centerY + dy, RING_COLOR, RING_INK_EFFECT)) {
                    cells.add((centerY + dy) * raster.resolution + centerX + dx);
                }
            }
        }
        return cells;
    }

    private static int[][] rotatePattern(int[][] pattern, int degrees) {
        int[][] current = pattern;
        int steps = Math.floorDiv(Math.floorMod(degrees, 360), 90);
        for (int step = 0; step < steps; step++) {
            current = rotateClockwise(current);
        }
        return current;
    }

    private static int[][] rotateClockwise(int[][] source) {
        int height = source.length;
        int width = height == 0 ? 0 : source[0].length;
        if (height == 0 || width == 0) return source;
        int[][] rotated = new int[width][height];
        for (int y = 0; y < height; y++) {
            for (int x = 0; x < width; x++) {
                rotated[x][height - 1 - y] = source[y][x];
            }
        }
        return rotated;
    }

    private static int[] toCellArray(List<Integer> cells) {
        int[] result = new int[cells.size()];
        for (int index = 0; index < result.length; index++) {
            result[index] = cells.get(index);
        }
        return result;
    }

    private static ManaElements infiniteMana() {
        double[] values = new double[ManaElements.SLOT_COUNT];
        Arrays.fill(values, INFINITE_MANA);
        return new ManaElements(values);
    }

    private static final class Raster {
        final int resolution;
        final int[] colors;
        final int[] effects;

        Raster(int resolution) {
            this.resolution = resolution;
            this.colors = new int[resolution * resolution];
            this.effects = new int[resolution * resolution];
        }

        int pixelFor(double normalized) {
            return (int) Math.round(normalized * resolution);
        }

        boolean plot(int x, int y, int color, int effect) {
            if (x < 0 || y < 0 || x >= resolution || y >= resolution) return false;
            int index = y * resolution + x;
            colors[index] = color;
            effects[index] = effect;
            return true;
        }
    }
}
