package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Planar boundary map of a binary image.
 *
 * <p>The map is built from the inter-pixel boundaries between foreground and
 * background pixels. Every boundary edge is directed so that foreground is on
 * its right; this gives a consistent rotation system at every corner. Faces are
 * traced with the rotation system, so the result encodes the planar embedding
 * (cyclic edge order, face nesting and face adjacency) rather than pixel
 * coordinates or stroke geometry.
 *
 * <p>This is intentionally a debug-side representation. It does not replace the
 * production symbol matcher.
 */
public final class BoundaryMap implements PlanarMap {

    public static final int FACE_UNKNOWN = -1;
    public static final int FACE_BACKGROUND = 0;
    public static final int FACE_FOREGROUND = 1;

    public record Face(int id, int type, int boundaryLength, int[] darts)
            implements PlanarFace {
        public Face {
            darts = darts.clone();
        }
    }

    private final int width;
    private final int height;
    private final int[] dartOrigin;
    private final int[] dartTarget;
    private final int[] dartFace;
    private final int[][] rotation;
    private final int[] vertexX;
    private final int[] vertexY;
    private final List<Face> faces;
    private final int components;

    private BoundaryMap(int width,
                        int height,
                        int[] dartOrigin,
                        int[] dartTarget,
                        int[] dartFace,
                        int[][] rotation,
                        int[] vertexX,
                        int[] vertexY,
                        List<Face> faces,
                        int components) {
        this.width = width;
        this.height = height;
        this.dartOrigin = dartOrigin;
        this.dartTarget = dartTarget;
        this.dartFace = dartFace;
        this.rotation = rotation;
        this.vertexX = vertexX;
        this.vertexY = vertexY;
        this.faces = List.copyOf(faces);
        this.components = components;
    }

    public int width() {
        return width;
    }

    public int height() {
        return height;
    }

    public int dartCount() {
        return dartOrigin.length;
    }

    public int edgeCount() {
        return dartOrigin.length / 2;
    }

    public int vertexCount() {
        return rotation.length;
    }

    public int[] dartOrigin() {
        return dartOrigin;
    }

    @Override
    public int[] dartTarget() {
        return dartTarget;
    }

    public int[] dartFace() {
        return dartFace;
    }

    public int[][] rotation() {
        return rotation;
    }

    public int[] vertexX() {
        return vertexX;
    }

    public int[] vertexY() {
        return vertexY;
    }

    public List<Face> faces() {
        return faces;
    }

    public int components() {
        return components;
    }

    public int faceCount() {
        return faces.size();
    }

    public int foregroundFaceCount() {
        int count = 0;
        for (Face face : faces) {
            if (face.type() == FACE_FOREGROUND) count++;
        }
        return count;
    }

    public int backgroundFaceCount() {
        int count = 0;
        for (Face face : faces) {
            if (face.type() == FACE_BACKGROUND) count++;
        }
        return count;
    }

    public int eulerCharacteristic() {
        return vertexCount() - edgeCount() + faceCount();
    }

    public static BoundaryMap extract(int[][] image) {
        if (image == null || image.length == 0 || image[0].length == 0) {
            return new BoundaryMap(0, 0, new int[0], new int[0], new int[0],
                    new int[0][], new int[0], new int[0], List.of(), 0);
        }

        int h = image.length;
        int w = image[0].length;
        Map<Long, Integer> vertexIds = new HashMap<>();
        List<Integer> vertexXs = new ArrayList<>();
        List<Integer> vertexYs = new ArrayList<>();
        Set<Long> undirectedEdges = new HashSet<>();
        List<int[]> directedEdges = new ArrayList<>();

        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                if (image[y][x] == 0) continue;
                // The four boundary edges are directed so that the foreground
                // pixel is on the right-hand side in screen coordinates.
                if (y == 0 || image[y - 1][x] == 0) {
                    addEdge(vertexIds, vertexXs, vertexYs, undirectedEdges, directedEdges,
                            x, y, x + 1, y);
                }
                if (x == w - 1 || image[y][x + 1] == 0) {
                    addEdge(vertexIds, vertexXs, vertexYs, undirectedEdges, directedEdges,
                            x + 1, y, x + 1, y + 1);
                }
                if (y == h - 1 || image[y + 1][x] == 0) {
                    addEdge(vertexIds, vertexXs, vertexYs, undirectedEdges, directedEdges,
                            x + 1, y + 1, x, y + 1);
                }
                if (x == 0 || image[y][x - 1] == 0) {
                    addEdge(vertexIds, vertexXs, vertexYs, undirectedEdges, directedEdges,
                            x, y + 1, x, y);
                }
            }
        }

        int vertexCount = vertexXs.size();
        int[] vx = new int[vertexCount];
        int[] vy = new int[vertexCount];
        for (int i = 0; i < vertexCount; i++) {
            vx[i] = vertexXs.get(i);
            vy[i] = vertexYs.get(i);
        }

        int edgeCount = directedEdges.size();
        int dartCount = edgeCount * 2;
        int[] dartOrigin = new int[dartCount];
        int[] dartTarget = new int[dartCount];
        List<List<Integer>> rotationLists = new ArrayList<>(vertexCount);
        for (int i = 0; i < vertexCount; i++) rotationLists.add(new ArrayList<>());

        for (int edge = 0; edge < edgeCount; edge++) {
            int[] e = directedEdges.get(edge);
            int u = e[0];
            int v = e[1];
            int forward = edge * 2;
            int backward = forward + 1;
            dartOrigin[forward] = u;
            dartTarget[forward] = v;
            dartOrigin[backward] = v;
            dartTarget[backward] = u;
            rotationLists.get(u).add(forward);
            rotationLists.get(v).add(backward);
        }

        int[][] rotation = new int[vertexCount][];
        for (int v = 0; v < vertexCount; v++) {
            List<Integer> darts = rotationLists.get(v);
            final int vertex = v;
            darts.sort(Comparator.comparingDouble(d -> {
                int ox = vx[vertex];
                int oy = vy[vertex];
                int tx = vx[dartTarget[d]];
                int ty = vy[dartTarget[d]];
                return Math.atan2(ty - oy, tx - ox);
            }));
            rotation[v] = darts.stream().mapToInt(Integer::intValue).toArray();
        }

        int[] dartFace = new int[dartCount];
        Arrays.fill(dartFace, -1);
        List<Face> faces = new ArrayList<>();

        for (int start = 0; start < dartCount; start++) {
            if (dartFace[start] >= 0) continue;
            int faceId = faces.size();
            List<Integer> cycle = new ArrayList<>();
            int dart = start;
            int guard = 0;
            do {
                dartFace[dart] = faceId;
                cycle.add(dart);
                int reverse = dart ^ 1;
                int target = dartTarget[dart];
                int[] around = rotation[target];
                int index = indexOf(around, reverse);
                if (index < 0) break;
                dart = around[(index + 1) % around.length];
            } while (dart != start && ++guard <= dartCount * 2);

            if (cycle.isEmpty()) continue;
            faces.add(new Face(faceId, FACE_UNKNOWN, cycle.size(),
                    cycle.stream().mapToInt(Integer::intValue).toArray()));
        }

        int[] fgVotes = new int[faces.size()];
        int[] bgVotes = new int[faces.size()];
        for (int edge = 0; edge < edgeCount; edge++) {
            int left = dartFace[edge * 2];
            int right = dartFace[edge * 2 + 1];
            if (left >= 0 && left < bgVotes.length) bgVotes[left]++;
            if (right >= 0 && right < fgVotes.length) fgVotes[right]++;
        }

        List<Face> typedFaces = new ArrayList<>(faces.size());
        for (Face face : faces) {
            int type = FACE_UNKNOWN;
            if (fgVotes[face.id()] > 0 && bgVotes[face.id()] == 0) {
                type = FACE_FOREGROUND;
            } else if (bgVotes[face.id()] > 0 && fgVotes[face.id()] == 0) {
                type = FACE_BACKGROUND;
            }
            typedFaces.add(new Face(face.id(), type, face.boundaryLength(), face.darts()));
        }

        // A thin ring has an outer and an inner boundary cycle. The boundary
        // graph therefore has two "foreground sides" even though both belong
        // to one foreground region. Merge faces by the connected component of
        // the adjacent pixel region so the planar map represents image regions,
        // not disconnected boundary cycles.
        int[][] fgLabels = labelForeground(image);
        int[][] bgLabels = labelBackground(image);
        int[] edgeFgComponent = new int[edgeCount];
        int[] edgeBgComponent = new int[edgeCount];
        for (int edge = 0; edge < edgeCount; edge++) {
            int[] e = directedEdges.get(edge);
            int ux = vx[e[0]];
            int uy = vy[e[0]];
            int vxx = vx[e[1]];
            int vyy = vy[e[1]];
            int px = Math.min(ux, vxx);
            int py = Math.min(uy, vyy);
            int dx = vxx - ux;
            int dy = vyy - uy;
            int fgX;
            int fgY;
            int bx;
            int by;
            if (dx > 0 && dy == 0) {
                // Top edge: foreground is below it.
                fgX = px;
                fgY = py;
                bx = px + 1;
                by = py;
            } else if (dx == 0 && dy > 0) {
                // Right edge: foreground is to its left.
                fgX = px - 1;
                fgY = py;
                bx = px + 1;
                by = py + 1;
            } else if (dx < 0 && dy == 0) {
                // Bottom edge: foreground is above it.
                fgX = px;
                fgY = py - 1;
                bx = px + 1;
                by = py + 1;
            } else {
                // Left edge: foreground is to its right.
                fgX = px;
                fgY = py;
                bx = px;
                by = py + 1;
            }
            edgeFgComponent[edge] = fgLabels[fgY + 1][fgX + 1];
            edgeBgComponent[edge] = bgLabels[by][bx];
        }

        int[] parent = new int[typedFaces.size()];
        for (int i = 0; i < parent.length; i++) parent[i] = i;
        Map<Integer, Integer> foregroundRepresentative = new HashMap<>();
        Map<Integer, Integer> backgroundRepresentative = new HashMap<>();
        for (int edge = 0; edge < edgeCount; edge++) {
            int fgFace = dartFace[edge * 2 + 1];
            int bgFace = dartFace[edge * 2];
            unionByComponent(parent, foregroundRepresentative,
                    edgeFgComponent[edge], fgFace);
            unionByComponent(parent, backgroundRepresentative,
                    edgeBgComponent[edge], bgFace);
        }

        Map<Integer, Integer> rootToMergedFace = new HashMap<>();
        List<List<Integer>> mergedDarts = new ArrayList<>();
        List<Integer> mergedTypes = new ArrayList<>();
        for (Face face : typedFaces) {
            int root = find(parent, face.id());
            Integer mergedId = rootToMergedFace.get(root);
            if (mergedId == null) {
                mergedId = rootToMergedFace.size();
                rootToMergedFace.put(root, mergedId);
                mergedDarts.add(new ArrayList<>());
                mergedTypes.add(face.type());
            } else if (mergedTypes.get(mergedId) != face.type()) {
                mergedTypes.set(mergedId, FACE_UNKNOWN);
            }
            for (int dart : face.darts()) mergedDarts.get(mergedId).add(dart);
        }

        Arrays.fill(dartFace, -1);
        List<Face> mergedFaces = new ArrayList<>(mergedDarts.size());
        for (int mergedId = 0; mergedId < mergedDarts.size(); mergedId++) {
            int[] darts = mergedDarts.get(mergedId).stream()
                    .mapToInt(Integer::intValue).toArray();
            for (int dart : darts) dartFace[dart] = mergedId;
            mergedFaces.add(new Face(mergedId, mergedTypes.get(mergedId),
                    darts.length, darts));
        }

        int components = countComponents(vertexCount, directedEdges);
        return new BoundaryMap(w, h, dartOrigin, dartTarget, dartFace, rotation,
                vx, vy, mergedFaces, components);
    }

    private static void unionByComponent(int[] parent,
                                         Map<Integer, Integer> representatives,
                                         int component,
                                         int face) {
        Integer representative = representatives.putIfAbsent(component, face);
        if (representative != null) union(parent, representative, face);
    }

    private static int[][] labelForeground(int[][] image) {
        int h = image.length;
        int w = image[0].length;
        int[][] padded = new int[h + 2][w + 2];
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                padded[y + 1][x + 1] = image[y][x] != 0 ? 1 : 0;
            }
        }
        return labelRegions(padded, 1);
    }

    private static int[][] labelBackground(int[][] image) {
        int h = image.length;
        int w = image[0].length;
        int[][] padded = new int[h + 2][w + 2];
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                padded[y + 1][x + 1] = image[y][x] != 0 ? 1 : 0;
            }
        }
        return labelRegions(padded, 0);
    }

    private static int[][] labelRegions(int[][] image, int value) {
        int h = image.length;
        int w = image[0].length;
        int[][] labels = new int[h][w];
        int next = 1;
        java.util.ArrayDeque<int[]> queue = new java.util.ArrayDeque<>();
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                if (image[y][x] != value || labels[y][x] != 0) continue;
                int label = next++;
                labels[y][x] = label;
                queue.add(new int[]{x, y});
                while (!queue.isEmpty()) {
                    int[] p = queue.poll();
                    int cx = p[0];
                    int cy = p[1];
                    if (cx > 0 && image[cy][cx - 1] == value && labels[cy][cx - 1] == 0) {
                        labels[cy][cx - 1] = label;
                        queue.add(new int[]{cx - 1, cy});
                    }
                    if (cx + 1 < w && image[cy][cx + 1] == value && labels[cy][cx + 1] == 0) {
                        labels[cy][cx + 1] = label;
                        queue.add(new int[]{cx + 1, cy});
                    }
                    if (cy > 0 && image[cy - 1][cx] == value && labels[cy - 1][cx] == 0) {
                        labels[cy - 1][cx] = label;
                        queue.add(new int[]{cx, cy - 1});
                    }
                    if (cy + 1 < h && image[cy + 1][cx] == value && labels[cy + 1][cx] == 0) {
                        labels[cy + 1][cx] = label;
                        queue.add(new int[]{cx, cy + 1});
                    }
                }
            }
        }
        return labels;
    }
    private static void addEdge(Map<Long, Integer> vertexIds,
                                List<Integer> vertexXs,
                                List<Integer> vertexYs,
                                Set<Long> undirectedEdges,
                                List<int[]> directedEdges,
                                int ux, int uy, int vx, int vy) {
        int u = vertexId(vertexIds, vertexXs, vertexYs, ux, uy);
        int v = vertexId(vertexIds, vertexXs, vertexYs, vx, vy);
        if (u == v) return;
        long key = edgeKey(u, v);
        if (!undirectedEdges.add(key)) return;
        directedEdges.add(new int[]{u, v});
    }

    private static int vertexId(Map<Long, Integer> vertexIds,
                                List<Integer> vertexXs,
                                List<Integer> vertexYs,
                                int x, int y) {
        long key = (((long) x) << 32) ^ (y & 0xFFFF_FFFFL);
        Integer existing = vertexIds.get(key);
        if (existing != null) return existing;
        int id = vertexXs.size();
        vertexIds.put(key, id);
        vertexXs.add(x);
        vertexYs.add(y);
        return id;
    }

    private static long edgeKey(int u, int v) {
        int a = Math.min(u, v);
        int b = Math.max(u, v);
        return (((long) a) << 32) ^ (b & 0xFFFF_FFFFL);
    }

    private static int indexOf(int[] values, int value) {
        for (int i = 0; i < values.length; i++) {
            if (values[i] == value) return i;
        }
        return -1;
    }

    private static int countComponents(int vertexCount, List<int[]> edges) {
        if (vertexCount == 0) return 0;
        int[] parent = new int[vertexCount];
        for (int i = 0; i < vertexCount; i++) parent[i] = i;
        for (int[] edge : edges) union(parent, edge[0], edge[1]);
        Set<Integer> roots = new HashSet<>();
        for (int i = 0; i < vertexCount; i++) roots.add(find(parent, i));
        return roots.size();
    }

    private static int find(int[] parent, int x) {
        int root = x;
        while (parent[root] != root) root = parent[root];
        while (parent[x] != x) {
            int next = parent[x];
            parent[x] = root;
            x = next;
        }
        return root;
    }

    private static void union(int[] parent, int a, int b) {
        int ra = find(parent, a);
        int rb = find(parent, b);
        if (ra != rb) parent[rb] = ra;
    }
}

