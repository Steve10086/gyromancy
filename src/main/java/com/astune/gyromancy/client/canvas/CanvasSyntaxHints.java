package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayAstBuilder;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.hint.OpHintCatalog;
import com.astune.gyromancy.array.hint.SyntaxModel;
import com.astune.gyromancy.client.hint.RuneHintData;
import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

/** Canvas-local structure adapter feeding the shared {@link SyntaxModel}. */
final class CanvasSyntaxHints {
    private static final SurfaceFrame LOCAL_SURFACE = new SurfaceFrame(
            Vec3.ZERO,
            new Vec3(1.0, 0.0, 0.0),
            new Vec3(0.0, 1.0, 0.0),
            new Vec3(0.0, 0.0, -1.0));
    private static final CanvasSyntaxHints EMPTY = new CanvasSyntaxHints(Map.of());

    private final Map<UUID, SyntaxModel.Hover> hints;

    private CanvasSyntaxHints(Map<UUID, SyntaxModel.Hover> hints) {
        this.hints = Map.copyOf(hints);
    }

    static CanvasSyntaxHints empty() {
        return EMPTY;
    }

    static CanvasSyntaxHints analyze(
            CanvasRunePreview preview, int physicalWidth, int physicalHeight) {
        List<CanvasRunePreview.RuneMatch> runes = preview.runes();
        if (runes.isEmpty()) return EMPTY;

        List<PositionedGlyph> glyphs = new ArrayList<>(runes.size());
        for (int index = 0; index < runes.size(); index++) {
            glyphs.add(toGlyph(
                    runes.get(index), index + 1,
                    physicalWidth, physicalHeight));
        }
        MagicArrayManager manager = new MagicArrayManager();
        manager.registerGlyphs(glyphs);

        List<PositionedGlyph> circles = glyphs.stream()
                .filter(glyph -> glyph.role() == SymbolRole.OUTER_CIRCLE)
                .sorted(Comparator.comparingDouble(
                                (PositionedGlyph glyph) -> glyph.bounds().area())
                        .thenComparingInt(PositionedGlyph::glyphId))
                .toList();
        if (circles.isEmpty()) return EMPTY;

        Map<UUID, SyntaxModel.Hover> hints = new LinkedHashMap<>();
        for (PositionedGlyph circle : circles) {
            GroupNode ast = ArrayAstBuilder.build(circle, manager);
            SyntaxModel model = SyntaxModel.analyze(
                    ast,
                    OpHintCatalog.globalDefinitions(),
                    OpHintCatalog.localDefinitions());
            for (CanvasRunePreview.RuneMatch rune : runes) {
                if (hints.containsKey(rune.glyphUuid())) continue;
                model.hover(rune.glyphUuid())
                        .ifPresent(hint -> hints.put(rune.glyphUuid(), hint));
            }
        }
        return hints.isEmpty() ? EMPTY : new CanvasSyntaxHints(hints);
    }

    RuneHintData hintAt(CanvasRunePreview.RuneMatch rune) {
        return new RuneHintData(
                rune.symbolId(),
                rune.role(),
                Optional.ofNullable(hints.get(rune.glyphUuid())));
    }

    private static PositionedGlyph toGlyph(
            CanvasRunePreview.RuneMatch rune, int glyphId,
            int physicalWidth, int physicalHeight) {
        double minU = (rune.minX() - 0.5) * physicalWidth;
        double maxU = (rune.maxX() - 0.5) * physicalWidth;
        double minV = (0.5 - rune.maxY()) * physicalHeight;
        double maxV = (0.5 - rune.minY()) * physicalHeight;
        return new PositionedGlyph(
                rune.glyphUuid(),
                glyphId,
                rune.symbolId(),
                rune.confidence(),
                rune.role(),
                rune.front(),
                rune.length(),
                rune.width(),
                BlockPos.ZERO,
                minU,
                maxU,
                minV,
                maxV,
                Set.<PixelPos>of(),
                Optional.<UUID>empty(),
                LOCAL_SURFACE);
    }
}
