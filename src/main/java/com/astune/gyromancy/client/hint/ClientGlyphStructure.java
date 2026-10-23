package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.array.hint.OpHintCatalog;
import com.astune.gyromancy.array.hint.SyntaxModel;
import com.astune.gyromancy.network.SyncGlyphPacket.GlyphData;
import net.minecraft.core.BlockPos;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Client-side mirror of server-composed glyph parent relations. It decodes the
 * existing tree and never performs glyph recognition or geometric composition.
 */
public final class ClientGlyphStructure {
    private static final UUID UUID_NAMESPACE = new UUID(0x47594D4EL, 0L);
    private static final AtomicLong REVISION = new AtomicLong();
    private static final Map<RootKey, SyntaxModel> MODELS = new ConcurrentHashMap<>();
    private static volatile Snapshot snapshot = Snapshot.EMPTY;

    private ClientGlyphStructure() {}

    public static void replace(Collection<GlyphData> glyphs) {
        Map<Integer, GlyphData> byId = new HashMap<>();
        Map<Integer, List<Integer>> children = new HashMap<>();
        for (GlyphData glyph : glyphs) {
            byId.put(glyph.glyphId(), glyph);
        }
        for (GlyphData glyph : glyphs) {
            int parent = glyph.parentCircleGlyphId();
            if (parent <= 0) continue;
            children.computeIfAbsent(parent, ignored -> new ArrayList<>())
                    .add(glyph.glyphId());
        }
        for (List<Integer> childIds : children.values()) {
            childIds.sort(Comparator.naturalOrder());
        }
        snapshot = new Snapshot(REVISION.incrementAndGet(),
                Map.copyOf(byId), copyChildren(children));
        MODELS.clear();
    }

    public static void clear() {
        snapshot = Snapshot.EMPTY;
        MODELS.clear();
        REVISION.incrementAndGet();
    }

    public static Optional<SyntaxModel.Hover> hintForGlyph(int glyphId) {
        Snapshot current = snapshot;
        if (current.isEmpty()) return Optional.empty();
        RootTree root = rootForGlyph(current, glyphId);
        if (root == null) return Optional.empty();

        RootKey key = new RootKey(current.revision(), root.rootGlyphId());
        SyntaxModel model = MODELS.computeIfAbsent(key, ignored ->
                SyntaxModel.analyze(
                        root.group(),
                        OpHintCatalog.globalDefinitions(),
                        OpHintCatalog.localDefinitions()));
        return model.hover(uuidFor(glyphId));
    }

    private static RootTree rootForGlyph(Snapshot current, int glyphId) {
        GlyphData glyph = current.glyphs().get(glyphId);
        if (glyph == null) return null;

        GlyphData root = glyph;
        Set<Integer> visited = new HashSet<>();
        while (root.parentCircleGlyphId() > 0) {
            if (!visited.add(root.glyphId())) return null;
            GlyphData parent = current.glyphs().get(root.parentCircleGlyphId());
            if (parent == null) return null;
            root = parent;
        }
        if (root.role() != SymbolRole.OUTER_CIRCLE) return null;
        List<Integer> rootChildren = current.children().get(root.glyphId());
        if (rootChildren == null || rootChildren.isEmpty()) return null;

        try {
            return new RootTree(root.glyphId(), buildGroup(current, root, new HashSet<>()));
        } catch (RuntimeException exception) {
            return null;
        }
    }

    private static GroupNode buildGroup(
            Snapshot current, GlyphData boundary, Set<Integer> visited) {
        if (!visited.add(boundary.glyphId())) {
            return new GroupNode(toGlyph(boundary), new SequenceNode(List.of()));
        }
        List<ArrayNode> children = new ArrayList<>();
        for (int childId : current.children().getOrDefault(boundary.glyphId(), List.of())) {
            GlyphData child = current.glyphs().get(childId);
            if (child == null) continue;
            children.add(child.role() == SymbolRole.OUTER_CIRCLE
                    ? buildGroup(current, child, visited)
                    : new SymbolNode(toGlyph(child)));
        }
        return new GroupNode(toGlyph(boundary), new SequenceNode(List.copyOf(children)));
    }

    private static PositionedGlyph toGlyph(GlyphData glyph) {
        SurfaceFrame surface = SurfaceFrame.fromBlockFace(glyph.samplePos(), glyph.face());
        return new PositionedGlyph(
                uuidFor(glyph.glyphId()),
                glyph.glyphId(),
                glyph.symbolId(),
                glyph.confidence(),
                glyph.role(),
                glyph.front(),
                glyph.length(),
                glyph.width(),
                glyph.samplePos(),
                glyph.minWorldX(),
                glyph.maxWorldX(),
                glyph.minWorldY(),
                glyph.maxWorldY(),
                Set.<PixelPos>of(),
                Optional.<UUID>empty(),
                surface);
    }

    private static UUID uuidFor(int glyphId) {
        return new UUID(UUID_NAMESPACE.getMostSignificantBits(), glyphId);
    }

    private static Map<Integer, List<Integer>> copyChildren(
            Map<Integer, List<Integer>> children) {
        Map<Integer, List<Integer>> result = new HashMap<>();
        children.forEach((key, value) -> result.put(key, List.copyOf(value)));
        return Map.copyOf(result);
    }

    private record RootKey(long revision, int rootGlyphId) {}

    private record RootTree(int rootGlyphId, GroupNode group) {}

    private record Snapshot(
            long revision,
            Map<Integer, GlyphData> glyphs,
            Map<Integer, List<Integer>> children
    ) {
        private static final Snapshot EMPTY = new Snapshot(
                0L,
                Map.of(),
                Map.of());

        private boolean isEmpty() {
            return glyphs.isEmpty();
        }
    }
}
