package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.SymbolMatch;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.FloodFillExtractor;
import com.astune.gyromancy.symbol.SkeletonMatcher;
import net.minecraft.core.Registry;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Debug-only topological matcher.
 *
 * <p>Every input goes through exactly one representation:
 * {@link SkeletonMap#extractMatching(int[][])}, followed by the planar
 * {@link TopoSignature} and {@link TopoGeometry} descriptors. There are no
 * size branches and no hard structural rejection. Candidate ranking combines
 * only these template descriptors with a continuous graph-shape score.
 */
public final class TopoDebugMatcher {

    public enum Verdict {
        INDEXABLE,
        DISTORTED,
        AMBIGUOUS,
        NO_MATCH
    }

    public record Match(ResourceLocation symbolId,
                        double score,
                        double wlScore,
                        double featureScore,
                        double geometryScore,
                        double shapeScore,
                        Verdict verdict,
                        int size,
                        String mapKind,
                        TopoSignature signature) {
        public String shortName() {
            return symbolId.getPath();
        }
    }

    private static final AtomicBoolean ENABLED = new AtomicBoolean(false);
    private static final Map<ResourceLocation, TemplateView> TEMPLATE_CACHE =
            new ConcurrentHashMap<>();
    private static final Map<ResourceLocation, Set<ResourceLocation>> TOPOLOGY_EQUIVALENCE =
            new ConcurrentHashMap<>();
    private static volatile boolean topologyEquivalenceReady;
    private static final double WL_WEIGHT = 0.138;
    private static final double FEATURE_WEIGHT = 0.105;
    private static final double GEOMETRY_WEIGHT = 0.581;
    private static final double SHAPE_WEIGHT = 0.176;

    private TopoDebugMatcher() {}

    public static boolean isEnabled() {
        return ENABLED.get();
    }

    public static void setEnabled(boolean enabled) {
        ENABLED.set(enabled);
    }

    public static void clearCache() {
        TEMPLATE_CACHE.clear();
        TOPOLOGY_EQUIVALENCE.clear();
        topologyEquivalenceReady = false;
    }

    public static List<Match> recognize(int[][] rawMatrix,
                                        Registry<SymbolTemplate> registry) {
        if (!hasForeground(rawMatrix)) return List.of();

        SkeletonMap inputMap = SkeletonMap.extractMatching(rawMatrix);
        TopoSignature inputSignature = TopoSignature.of(inputMap);
        TopoGeometry inputGeometry = TopoGeometry.of(inputMap);
        int size = targetSize(rawMatrix);

        List<SymbolTemplate> candidates = new ArrayList<>();
        for (SymbolTemplate template : registry) {
            if (isSecretTextTemplate(template)) continue;
            if (!hasForeground(template.pattern())) continue;
            candidates.add(template);
        }
        if (candidates.isEmpty()) return List.of();

        Map<ResourceLocation, Double> shapes =
                SkeletonMatcher.topoShapeScores(rawMatrix, candidates);
        List<RawMatch> raw = new ArrayList<>(candidates.size());
        for (SymbolTemplate template : candidates) {
            TemplateView view = templateView(template);
            double wl = inputSignature.wlSimilarity(view.signature());
            double features = inputSignature.featureSimilarity(view.signature());
            double geometry = inputGeometry == null || view.geometry() == null
                    ? 0.5 : inputGeometry.similarity(view.geometry());
            double shape = shapes.getOrDefault(template.id(), 0.0);
            double score = WL_WEIGHT * wl
                    + FEATURE_WEIGHT * features
                    + GEOMETRY_WEIGHT * geometry
                    + SHAPE_WEIGHT * shape;
            raw.add(new RawMatch(template.id(), score, wl, features, geometry,
                    shape, view.signature()));
        }

        raw.sort(Comparator.comparingDouble(RawMatch::score).reversed());
        Map<ResourceLocation, RawMatch> byId = new HashMap<>();
        for (RawMatch entry : raw) byId.put(entry.id(), entry);
        boolean topologyAmbiguous = isTopologyAmbiguous(
                raw.getFirst(), byId, equivalentsFor(raw.getFirst().id(), registry));

        double topScore = raw.getFirst().score();
        double secondScore = raw.size() > 1 ? raw.get(1).score() : 0.0;
        double margin = raw.size() > 1 ? topScore - secondScore : 1.0;

        List<Match> matches = new ArrayList<>(raw.size());
        for (int i = 0; i < raw.size(); i++) {
            RawMatch entry = raw.get(i);
            Verdict verdict = i == 0
                    ? verdictFor(entry.score(), margin, entry.geometry(),
                            entry.shape(), topologyAmbiguous)
                    : Verdict.NO_MATCH;
            matches.add(new Match(entry.id(), entry.score(), entry.wl(),
                    entry.feature(), entry.geometry(), entry.shape(), verdict,
                    size, "skeleton", entry.signature()));
        }
        return List.copyOf(matches);
    }

    public static void observe(ServerLevel level,
                               FloodFillExtractor.ExtractedGlyph glyph,
                               List<SymbolMatch> productionMatches,
                               Registry<SymbolTemplate> registry) {
        if (!isEnabled() || glyph.pixels().isEmpty()) return;

        int[][] raw = FloodFillExtractor.rawGlyphMatrix(glyph);
        List<Match> matches = recognize(raw, registry);
        int width = raw.length == 0 ? 0 : raw[0].length;
        int height = raw.length;
        int pixels = glyph.pixels().size();

        String mainline = productionMatches.isEmpty()
                ? "none"
                : productionMatches.getFirst().symbolId().getPath()
                  + " " + format(productionMatches.getFirst().confidence());

        StringBuilder first = new StringBuilder();
        first.append("[Topo] in=").append(width).append('x').append(height)
                .append(" px=").append(pixels)
                .append(" main=").append(mainline);

        if (matches.isEmpty()) {
            first.append(" topo=none");
            broadcast(level, first.toString());
            Gyromancy.LOGGER.info(first.toString());
            return;
        }

        Match best = matches.getFirst();
        double margin = matches.size() > 1 ? best.score() - matches.get(1).score() : 1.0;
        boolean accepted = best.verdict() == Verdict.INDEXABLE
                || best.verdict() == Verdict.DISTORTED;
        first.append(accepted ? " topo=" : " candidate=").append(best.shortName())
                .append(' ').append(format(best.score()))
                .append(" [").append(best.verdict()).append(']')
                .append(" index=").append(accepted ? "yes" : "no");

        TopoSignature signature = best.signature();
        StringBuilder second = new StringBuilder();
        second.append("[Topo] map=").append(best.mapKind())
                .append(" size=").append(best.size()).append(' ')
                .append(signature.summary())
                .append(" | wl=").append(format(best.wlScore()))
                .append(" feat=").append(format(best.featureScore()))
                .append(" geo=").append(format(best.geometryScore()))
                .append(" shape=").append(format(best.shapeScore()))
                .append(" margin=").append(format(margin));
        if (matches.size() > 1) {
            Match next = matches.get(1);
            second.append(" next=").append(next.shortName())
                    .append(' ').append(format(next.score()));
        }

        broadcast(level, first.toString());
        broadcast(level, second.toString());
        Gyromancy.LOGGER.info("{} | {}", first, second);
    }

    private static TemplateView templateView(SymbolTemplate template) {
        return TEMPLATE_CACHE.computeIfAbsent(template.id(), ignored -> {
            SkeletonMap map = SkeletonMap.extractMatching(template.pattern());
            return new TemplateView(TopoSignature.of(map), TopoGeometry.of(map));
        });
    }

    private static boolean isTopologyAmbiguous(RawMatch top,
                                                Map<ResourceLocation, RawMatch> byId,
                                                Set<ResourceLocation> equivalents) {
        for (ResourceLocation equivalent : equivalents) {
            RawMatch other = byId.get(equivalent);
            if (other == null) continue;
            if (other.score() < top.score() - 0.05) continue;
            if (top.geometry() - other.geometry() < 0.10) return true;
        }
        return false;
    }

    private static Set<ResourceLocation> equivalentsFor(ResourceLocation id,
                                                         Registry<SymbolTemplate> registry) {
        if (!topologyEquivalenceReady) buildTopologyEquivalence(registry);
        return TOPOLOGY_EQUIVALENCE.getOrDefault(id, Set.of());
    }

    private static synchronized void buildTopologyEquivalence(Registry<SymbolTemplate> registry) {
        if (topologyEquivalenceReady) return;
        List<TemplateViewEntry> entries = new ArrayList<>();
        for (SymbolTemplate template : registry) {
            if (isSecretTextTemplate(template)) continue;
            int[][] pattern = template.pattern();
            if (!hasForeground(pattern)) continue;
            entries.add(new TemplateViewEntry(template.id(), templateView(template)));
        }
        for (int i = 0; i < entries.size(); i++) {
            for (int j = i + 1; j < entries.size(); j++) {
                TemplateViewEntry a = entries.get(i);
                TemplateViewEntry b = entries.get(j);
                double wl = a.view().signature().wlSimilarity(b.view().signature());
                double features = a.view().signature().featureSimilarity(b.view().signature());
                if (0.70 * wl + 0.30 * features >= 0.985) {
                    TOPOLOGY_EQUIVALENCE.computeIfAbsent(a.id(), ignored -> new HashSet<>())
                            .add(b.id());
                    TOPOLOGY_EQUIVALENCE.computeIfAbsent(b.id(), ignored -> new HashSet<>())
                            .add(a.id());
                }
            }
        }
        topologyEquivalenceReady = true;
    }

    private static Verdict verdictFor(double score, double margin,
                                      double geometry, double shape,
                                      boolean topologyAmbiguous) {
        if (topologyAmbiguous) return Verdict.AMBIGUOUS;
        if (score >= 0.82 && margin >= 0.060 && geometry >= 0.55 && shape >= 0.68) {
            return Verdict.INDEXABLE;
        }
        if (score >= 0.64 && margin >= 0.025 && geometry >= 0.35 && shape >= 0.55) {
            return Verdict.DISTORTED;
        }
        if (score < 0.48 || margin < 0.012 || geometry < 0.30) {
            return Verdict.NO_MATCH;
        }
        return Verdict.AMBIGUOUS;
    }

    private static int targetSize(int[][] raw) {
        int h = raw.length;
        int w = h == 0 ? 0 : raw[0].length;
        return Math.max(w, h);
    }

    private static boolean isSecretTextTemplate(SymbolTemplate template) {
        if (template.id().getPath().startsWith("secret_text_")) return true;
        int[][] pattern = template.pattern();
        return pattern.length > 0 && pattern.length <= 3 && pattern[0].length <= 3;
    }

    private static boolean hasForeground(int[][] image) {
        if (image == null) return false;
        for (int[] row : image) {
            if (row == null) continue;
            for (int value : row) {
                if (value != 0) return true;
            }
        }
        return false;
    }

    private static void broadcast(ServerLevel level, String message) {
        Component component = Component.literal(message);
        for (ServerPlayer player : level.players()) {
            player.sendSystemMessage(component);
        }
    }

    private static String format(double value) {
        return String.format(java.util.Locale.ROOT, "%.3f", value);
    }

    private record TemplateView(TopoSignature signature, TopoGeometry geometry) {}

    private record TemplateViewEntry(ResourceLocation id, TemplateView view) {}

    private record RawMatch(ResourceLocation id,
                            double score,
                            double wl,
                            double feature,
                            double geometry,
                            double shape,
                            TopoSignature signature) {}
}
