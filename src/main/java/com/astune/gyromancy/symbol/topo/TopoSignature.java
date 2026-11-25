package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * Weisfeiler-Lehman style signature of a {@link BoundaryMap}.
 *
 * <p>The graph fed to WL is the radial graph of the planar map:
 * face-vertex incidence, face-face rotation at boundary vertices, and
 * face-face boundary adjacency. This keeps the cyclic edge order around
 * junctions, which is the part of "layout" that survives bending and
 * relative-position changes.
 *
 * <p>The signature is deterministic and requires no training. It is a debug
 * heuristic, not a complete planar-map isomorphism test.
 */
public final class TopoSignature {

    private static final int WL_ITERATIONS = 3;
    private static final double[] WL_WEIGHTS = {0.20, 0.30, 0.30, 0.20};

    private static final int EDGE_INCIDENCE = 1;
    private static final int EDGE_ROTATION = 2;
    private static final int EDGE_BOUNDARY = 3;

    private final int faceCount;
    private final int vertexCount;
    private final int edgeCount;
    private final int componentCount;
    private final int foregroundFaceCount;
    private final int backgroundFaceCount;
    private final int eulerCharacteristic;
    private final int[] faceBoundaryLengths;
    private final int[] vertexDegrees;
    private final Map<Integer, Integer> faceBoundaryNgramHistogram;
    private final Map<String, Integer> rotationSignatureHistogram;
    private final Map<String, Integer> faceBoundarySignatureHistogram;
    private final int junctionCount;
    private final int leafCount;
    private final List<Map<Integer, Integer>> wlHistograms;

    private TopoSignature(int faceCount,
                          int vertexCount,
                          int edgeCount,
                          int componentCount,
                          int foregroundFaceCount,
                          int backgroundFaceCount,
                          int eulerCharacteristic,
                          int[] faceBoundaryLengths,
                          int[] vertexDegrees,
                          Map<Integer, Integer> faceBoundaryNgramHistogram,
                          Map<String, Integer> rotationSignatureHistogram,
                          Map<String, Integer> faceBoundarySignatureHistogram,
                          int junctionCount,
                          int leafCount,
                          List<Map<Integer, Integer>> wlHistograms) {
        this.faceCount = faceCount;
        this.vertexCount = vertexCount;
        this.edgeCount = edgeCount;
        this.componentCount = componentCount;
        this.foregroundFaceCount = foregroundFaceCount;
        this.backgroundFaceCount = backgroundFaceCount;
        this.eulerCharacteristic = eulerCharacteristic;
        this.faceBoundaryLengths = faceBoundaryLengths.clone();
        this.vertexDegrees = vertexDegrees.clone();
        this.faceBoundaryNgramHistogram = Map.copyOf(faceBoundaryNgramHistogram);
        this.rotationSignatureHistogram = Map.copyOf(rotationSignatureHistogram);
        this.faceBoundarySignatureHistogram = Map.copyOf(faceBoundarySignatureHistogram);
        this.junctionCount = junctionCount;
        this.leafCount = leafCount;
        this.wlHistograms = List.copyOf(wlHistograms);
    }

    public int faceCount() {
        return faceCount;
    }

    public int vertexCount() {
        return vertexCount;
    }

    public int edgeCount() {
        return edgeCount;
    }

    public int componentCount() {
        return componentCount;
    }

    public int foregroundFaceCount() {
        return foregroundFaceCount;
    }

    public int backgroundFaceCount() {
        return backgroundFaceCount;
    }

    public int eulerCharacteristic() {
        return eulerCharacteristic;
    }

    public int[] faceBoundaryLengths() {
        return faceBoundaryLengths.clone();
    }

    public int[] vertexDegrees() {
        return vertexDegrees.clone();
    }

    public List<Map<Integer, Integer>> wlHistograms() {
        return wlHistograms;
    }

    public Map<Integer, Integer> faceBoundaryNgramHistogram() {
        return faceBoundaryNgramHistogram;
    }

    public Map<String, Integer> rotationSignatureHistogram() {
        return rotationSignatureHistogram;
    }

    public Map<String, Integer> faceBoundarySignatureHistogram() {
        return faceBoundarySignatureHistogram;
    }

    public int junctionCount() {
        return junctionCount;
    }

    public int leafCount() {
        return leafCount;
    }

    public double specificity() {
        int complexity = junctionCount * 2 + leafCount
                + rotationSignatureHistogram.size()
                + faceBoundarySignatureHistogram.size();
        return clamp01(complexity / 12.0);
    }

    public static TopoSignature of(PlanarMap map) {
        int faceNodes = map.faceCount();
        int vertexNodes = map.vertexCount();
        int nodes = faceNodes + vertexNodes;

        List<List<LabeledNeighbor>> graph = new ArrayList<>(nodes);
        for (int i = 0; i < nodes; i++) graph.add(new ArrayList<>());

        int[] dartFace = map.dartFace();
        for (int dart = 0; dart < map.dartCount(); dart++) {
            int face = dartFace[dart];
            int vertex = map.dartOrigin()[dart];
            if (face < 0 || vertex < 0) continue;
            connect(graph, face, faceNodes + vertex, EDGE_INCIDENCE);
        }

        int[][] rotation = map.rotation();
        for (int vertex = 0; vertex < rotation.length; vertex++) {
            int[] darts = rotation[vertex];
            if (darts.length < 2) continue;
            for (int i = 0; i < darts.length; i++) {
                int a = dartFace[darts[i]];
                int b = dartFace[darts[(i + 1) % darts.length]];
                if (a >= 0 && b >= 0 && a != b) {
                    connect(graph, a, b, EDGE_ROTATION);
                }
            }
        }

        for (int edge = 0; edge < map.edgeCount(); edge++) {
            int a = dartFace[edge * 2];
            int b = dartFace[edge * 2 + 1];
            if (a >= 0 && b >= 0 && a != b) {
                connect(graph, a, b, EDGE_BOUNDARY);
            }
        }

        int[] labels = new int[nodes];
        for (int face = 0; face < faceNodes; face++) {
            PlanarFace f = map.faces().get(face);
            labels[face] = 1000 + (f.type() + 1) * 100
                    + Math.min(31, lengthBucket(f.boundaryLength()));
        }
        for (int vertex = 0; vertex < vertexNodes; vertex++) {
            labels[faceNodes + vertex] = 2000
                    + Math.min(31, rotation[vertex].length);
        }

        List<Map<Integer, Integer>> histograms = new ArrayList<>(WL_ITERATIONS + 1);
        histograms.add(histogram(labels));

        for (int iteration = 0; iteration < WL_ITERATIONS; iteration++) {
            Map<String, Integer> dictionary = new HashMap<>();
            int[] next = new int[nodes];
            for (int node = 0; node < nodes; node++) {
                List<LabeledNeighbor> neighbors = graph.get(node);
                neighbors.sort((a, b) -> {
                    int byLabel = Integer.compare(a.label, b.label);
                    if (byLabel != 0) return byLabel;
                    return Integer.compare(a.node, b.node);
                });
                StringBuilder key = new StringBuilder(32);
                key.append(labels[node]);
                for (LabeledNeighbor neighbor : neighbors) {
                    key.append('|').append(neighbor.label).append(':').append(labels[neighbor.node]);
                }
                next[node] = dictionary.computeIfAbsent(key.toString(),
                        ignored -> dictionary.size() + 1);
            }
            labels = next;
            histograms.add(histogram(labels));
        }

        int[] faceLengths = new int[faceNodes];
        for (int face = 0; face < faceNodes; face++) {
            faceLengths[face] = map.faces().get(face).boundaryLength();
        }
        int[] degrees = new int[vertexNodes];
        for (int vertex = 0; vertex < vertexNodes; vertex++) {
            degrees[vertex] = rotation[vertex].length;
        }

        Map<Integer, Integer> faceNgrams = faceBoundaryNgrams(map);

        int junctions = 0;
        int leaves = 0;
        Map<String, Integer> rotationSignatures = new HashMap<>();
        int[] dartTarget = map.dartTarget();
        for (int vertex = 0; vertex < vertexNodes; vertex++) {
            int[] darts = rotation[vertex];
            if (darts.length == 1) leaves++;
            if (darts.length < 3) continue;
            junctions++;
            String[] rotationLabels = new String[darts.length];
            for (int i = 0; i < darts.length; i++) {
                int other = dartTarget[darts[i]];
                int otherDegree = other >= 0 && other < vertexNodes
                        ? rotation[other].length : 0;
                rotationLabels[i] = otherDegree == 1 ? "E" : Integer.toString(Math.min(9, otherDegree));
            }
            rotationSignatures.merge(canonicalCyclic(rotationLabels), 1, Integer::sum);
        }

        Map<String, Integer> faceSignatures = new HashMap<>();
        for (PlanarFace face : map.faces()) {
            int[] darts = face.darts();
            if (darts.length == 0) continue;
            String[] faceLabels = new String[darts.length];
            for (int i = 0; i < darts.length; i++) {
                int vertex = map.dartOrigin()[darts[i]];
                faceLabels[i] = Integer.toString(Math.min(9, rotation[vertex].length));
            }
            faceSignatures.merge(canonicalCyclic(faceLabels), 1, Integer::sum);
        }

        return new TopoSignature(
                faceNodes,
                vertexNodes,
                map.edgeCount(),
                map.components(),
                map.foregroundFaceCount(),
                map.backgroundFaceCount(),
                map.eulerCharacteristic(),
                faceLengths,
                degrees,
                faceNgrams,
                rotationSignatures,
                faceSignatures,
                junctions,
                leaves,
                histograms);
    }

    public double similarity(TopoSignature other) {
        double wl = wlSimilarity(other);
        double features = featureSimilarity(other);
        return clamp01(0.70 * wl + 0.30 * features);
    }

    public double wlSimilarity(TopoSignature other) {
        double total = 0.0;
        double weightSum = 0.0;
        int n = Math.min(wlHistograms.size(), other.wlHistograms.size());
        for (int i = 0; i < n; i++) {
            double weight = i < WL_WEIGHTS.length ? WL_WEIGHTS[i] : 0.1;
            total += weight * multisetSimilarity(wlHistograms.get(i), other.wlHistograms.get(i));
            weightSum += weight;
        }
        return weightSum == 0.0 ? 0.0 : total / weightSum;
    }

    public double featureSimilarity(TopoSignature other) {
        double[] values = {
                numericSimilarity(faceCount, other.faceCount),
                numericSimilarity(vertexCount, other.vertexCount),
                numericSimilarity(edgeCount, other.edgeCount),
                numericSimilarity(componentCount, other.componentCount),
                numericSimilarity(foregroundFaceCount, other.foregroundFaceCount),
                numericSimilarity(backgroundFaceCount, other.backgroundFaceCount),
                eulerCharacteristic == other.eulerCharacteristic ? 1.0 : 0.0,
                histogramSimilarity(bucketHistogram(faceBoundaryLengths),
                        bucketHistogram(other.faceBoundaryLengths)),
                histogramSimilarity(degreeHistogram(vertexDegrees),
                        degreeHistogram(other.vertexDegrees)),
                histogramSimilarity(faceBoundaryNgramHistogram,
                        other.faceBoundaryNgramHistogram),
                stringHistogramSimilarity(rotationSignatureHistogram,
                        other.rotationSignatureHistogram),
                stringHistogramSimilarity(faceBoundarySignatureHistogram,
                        other.faceBoundarySignatureHistogram),
                numericSimilarity(junctionCount, other.junctionCount),
                numericSimilarity(leafCount, other.leafCount)
        };
        double sum = 0.0;
        for (double value : values) sum += value;
        return sum / values.length;
    }

    public String summary() {
        return "F=" + faceCount
                + " V=" + vertexCount
                + " E=" + edgeCount
                + " C=" + componentCount
                + " fgF=" + foregroundFaceCount
                + " bgF=" + backgroundFaceCount
                + " chi=" + eulerCharacteristic
                + " J=" + junctionCount
                + " L=" + leafCount
                + " S=" + String.format(java.util.Locale.ROOT, "%.2f", specificity());
    }

    private static Map<Integer, Integer> faceBoundaryNgrams(PlanarMap map) {
        Map<Integer, Integer> result = new HashMap<>();
        int[] dartOrigin = map.dartOrigin();
        int[][] rotation = map.rotation();
        for (PlanarFace face : map.faces()) {
            int[] darts = face.darts();
            int length = darts.length;
            if (length < 3) continue;
            for (int i = 0; i < length; i++) {
                int a = rotation[dartOrigin[darts[i]]].length;
                int b = rotation[dartOrigin[darts[(i + 1) % length]]].length;
                int c = rotation[dartOrigin[darts[(i + 2) % length]]].length;
                int key = (a * 31 + b) * 31 + c;
                result.merge(key, 1, Integer::sum);
            }
        }
        return result;
    }

    private static String canonicalCyclic(String[] values) {
        if (values.length == 0) return "";
        if (values.length == 1) return values[0];
        String best = null;
        for (int shift = 0; shift < values.length; shift++) {
            StringBuilder builder = new StringBuilder(values.length * 3);
            for (int i = 0; i < values.length; i++) {
                int index = (shift + i) % values.length;
                if (i > 0) builder.append('|');
                builder.append(values[index]);
            }
            String candidate = builder.toString();
            if (best == null || candidate.compareTo(best) < 0) best = candidate;
        }
        return best == null ? "" : best;
    }

    private static double stringHistogramSimilarity(Map<String, Integer> a,
                                                    Map<String, Integer> b) {
        int intersection = 0;
        int union = 0;
        for (Map.Entry<String, Integer> entry : a.entrySet()) {
            int ca = entry.getValue();
            int cb = b.getOrDefault(entry.getKey(), 0);
            intersection += Math.min(ca, cb);
            union += Math.max(ca, cb);
        }
        for (Map.Entry<String, Integer> entry : b.entrySet()) {
            if (!a.containsKey(entry.getKey())) union += entry.getValue();
        }
        return union == 0 ? 1.0 : (double) intersection / union;
    }

    private static void connect(List<List<LabeledNeighbor>> graph, int a, int b, int label) {
        graph.get(a).add(new LabeledNeighbor(b, label));
        graph.get(b).add(new LabeledNeighbor(a, label));
    }

    private static Map<Integer, Integer> histogram(int[] labels) {
        Map<Integer, Integer> result = new HashMap<>();
        for (int label : labels) result.merge(label, 1, Integer::sum);
        return result;
    }

    private static double multisetSimilarity(Map<Integer, Integer> a, Map<Integer, Integer> b) {
        int intersection = 0;
        int union = 0;
        for (Map.Entry<Integer, Integer> entry : a.entrySet()) {
            int ca = entry.getValue();
            int cb = b.getOrDefault(entry.getKey(), 0);
            intersection += Math.min(ca, cb);
            union += Math.max(ca, cb);
        }
        for (Map.Entry<Integer, Integer> entry : b.entrySet()) {
            if (!a.containsKey(entry.getKey())) union += entry.getValue();
        }
        return union == 0 ? 1.0 : (double) intersection / union;
    }

    private static double numericSimilarity(int a, int b) {
        if (a == b) return 1.0;
        int max = Math.max(Math.max(a, b), 1);
        return clamp01(1.0 - (double) Math.abs(a - b) / max);
    }

    private static double histogramSimilarity(Map<Integer, Integer> a, Map<Integer, Integer> b) {
        int intersection = 0;
        int union = 0;
        for (Map.Entry<Integer, Integer> entry : a.entrySet()) {
            int ca = entry.getValue();
            int cb = b.getOrDefault(entry.getKey(), 0);
            intersection += Math.min(ca, cb);
            union += Math.max(ca, cb);
        }
        for (Map.Entry<Integer, Integer> entry : b.entrySet()) {
            if (!a.containsKey(entry.getKey())) union += entry.getValue();
        }
        return union == 0 ? 1.0 : (double) intersection / union;
    }

    private static Map<Integer, Integer> bucketHistogram(int[] lengths) {
        Map<Integer, Integer> result = new TreeMap<>();
        for (int length : lengths) {
            result.merge(lengthBucket(length), 1, Integer::sum);
        }
        return result;
    }

    private static int lengthBucket(int length) {
        return Math.min(31, (int) Math.floor(Math.log(Math.max(1, length)) / Math.log(1.6)));
    }

    private static Map<Integer, Integer> degreeHistogram(int[] degrees) {
        Map<Integer, Integer> result = new TreeMap<>();
        for (int degree : degrees) result.merge(Math.min(31, degree), 1, Integer::sum);
        return result;
    }

    private static double clamp01(double value) {
        return Math.max(0.0, Math.min(1.0, value));
    }

    private record LabeledNeighbor(int node, int label) {}
}
