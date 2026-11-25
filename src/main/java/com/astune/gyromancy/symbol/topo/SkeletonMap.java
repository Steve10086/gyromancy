package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelEdge;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelNode;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Planar combinatorial map of the stroke skeleton.
 *
 * <p>Unlike {@link BoundaryMap}, which describes the foreground region, this
 * map keeps the stroke network: junctions, endpoints, cycles and, most
 * importantly, the cyclic order of incident strokes around every junction.
 * The cyclic order is the planar embedding; edge lengths, angles and absolute
 * positions are not part of the signature.
 *
 * <p>Skeletonization is done at the native observed resolution. No upscaling
 * and no Gaussian pre-smoothing are used. Pure cycles get one synthetic
 * degree-2 node so that they remain representable as a self-loop combinatorial
 * map.
 */
public final class SkeletonMap implements PlanarMap {

    public record Face(int id, int type, int boundaryLength, int[] darts)
            implements PlanarFace {
        public Face {
            darts = darts.clone();
        }
    }

    private final int[] dartOrigin;
    private final int[] dartTarget;
    private final int[] dartFace;
    private final int[][] rotation;
    private final List<Face> faces;
    private final int[] vertexX;
    private final int[] vertexY;
    private final List<int[]> edgePaths;
    private final int vertexCount;
    private final int edgeCount;
    private final int components;

    private SkeletonMap(int[] dartOrigin,
                        int[] dartTarget,
                        int[] dartFace,
                        int[][] rotation,
                        List<Face> faces,
                        int[] vertexX,
                        int[] vertexY,
                        List<int[]> edgePaths,
                        int vertexCount,
                        int edgeCount,
                        int components) {
        this.dartOrigin = dartOrigin;
        this.dartTarget = dartTarget;
        this.dartFace = dartFace;
        this.rotation = rotation;
        this.faces = List.copyOf(faces);
        this.vertexX = vertexX.clone();
        this.vertexY = vertexY.clone();
        this.edgePaths = List.copyOf(edgePaths);
        this.vertexCount = vertexCount;
        this.edgeCount = edgeCount;
        this.components = components;
    }

    public static SkeletonMap empty() {
        return new SkeletonMap(new int[0], new int[0], new int[0],
                new int[0][], List.of(), new int[0], new int[0], List.of(),
                0, 0, 0);
    }

    public static SkeletonMap extract(int[][] image) {
        return extractInternal(image, false);
    }

    /**
     * Same image/graph pipeline as the production {@code SkeletonMatcher}:
     * fill holes, upscale to 128 with 8-connectivity preservation, Gaussian
     * smooth, skeletonize, and prune short branches. The topo matcher must use
     * this view or it cannot compare against the graph main actually matches.
     */
    public static SkeletonMap extractMatching(int[][] image) {
        return extractInternal(image, true);
    }

    private static SkeletonMap extractInternal(int[][] image, boolean matching) {
        if (image == null || image.length < 2 || image[0].length < 2) {
            return empty();
        }
        int[][] source;
        int minBranch;
        if (matching) {
            int[][] filled = GeometryPreprocessUtils.fillSmallHoles(image);
            int minDim = Math.min(filled.length, filled[0].length);
            int upscale = (128 + minDim - 1) / minDim;
            source = GeometryPreprocessUtils.upscaleConnectivityPreserving(filled, 128);
            source = GeometryPreprocessUtils.gaussianSmoothBinary(source, upscale / 3.0);
            minBranch = Math.min(2 * upscale, 12);
        } else {
            source = image;
            int minDim = Math.min(image.length, image[0].length);
            if (minDim < 24) {
                // Native thinning on a 10x10..16x16 one-pixel drawing can split a
                // connected stroke into several components. Upscaling here does
                // not add image detail; it only gives the thinning kernel enough
                // room to preserve the observed 8-connectivity.
                source = GeometryPreprocessUtils.upscaleConnectivityPreserving(image, 32);
            }
            minBranch = Math.max(1, Math.min(source[0].length, source.length) / 16);
        }
        int h = source.length;
        int w = source[0].length;
        int[][] skeleton = GeometryPreprocessUtils.skeletonize(source);
        if (matching) {
            skeleton = com.astune.gyromancy.util.GeometryUtils.cropToForeground(skeleton);
            h = skeleton.length;
            w = skeleton[0].length;
        }

        List<SkelNode> nodes = new ArrayList<>();
        nodes.addAll(GeometryPreprocessUtils.extractNodes(skeleton));
        addPureCycleNodes(skeleton, nodes);

        List<SkelEdge> edges = traceEdgesRobust(skeleton, nodes);
        if (edges.isEmpty()) return empty();

        GeometryPreprocessUtils.mergeZeroEdges(nodes, edges);
        GeometryPreprocessUtils.pruneShortBranches(nodes, edges, minBranch);
        if (edges.isEmpty() || nodes.isEmpty()) return empty();

        Graph graph = compactGraph(nodes, edges);
        if (graph.nodes.isEmpty() || graph.edges.isEmpty()) return empty();
        nodes = graph.nodes;
        edges = graph.edges;

        int vertexCount = nodes.size();
        int edgeCount = edges.size();
        int dartCount = edgeCount * 2;
        int[] dartOrigin = new int[dartCount];
        int[] dartTarget = new int[dartCount];
        List<List<Integer>> rotationLists = new ArrayList<>(vertexCount);
        for (int i = 0; i < vertexCount; i++) rotationLists.add(new ArrayList<>());

        for (int edge = 0; edge < edgeCount; edge++) {
            SkelEdge e = edges.get(edge);
            if (e.from() < 0 || e.from() >= vertexCount
                    || e.to() < 0 || e.to() >= vertexCount) {
                continue;
            }
            int forward = edge * 2;
            int backward = forward + 1;
            dartOrigin[forward] = e.from();
            dartTarget[forward] = e.to();
            dartOrigin[backward] = e.to();
            dartTarget[backward] = e.from();
            rotationLists.get(e.from()).add(forward);
            rotationLists.get(e.to()).add(backward);
        }

        List<SkelNode> finalNodes = nodes;
        List<SkelEdge> finalEdges = edges;
        int[][] rotation = new int[vertexCount][];
        for (int vertex = 0; vertex < vertexCount; vertex++) {
            List<Integer> darts = rotationLists.get(vertex);
            final int v = vertex;
            darts.sort(Comparator.comparingDouble(d ->
                    edgeDirection(finalNodes, finalEdges, v, d)));
            rotation[vertex] = darts.stream().mapToInt(Integer::intValue).toArray();
        }

        int[] vertexX = new int[vertexCount];
        int[] vertexY = new int[vertexCount];
        for (int i = 0; i < vertexCount; i++) {
            vertexX[i] = nodes.get(i).x();
            vertexY[i] = nodes.get(i).y();
        }
        List<int[]> edgePaths = new ArrayList<>(edgeCount);
        for (SkelEdge edge : edges) {
            edgePaths.add(copyPath(edge.path()));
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
            faces.add(new Face(faceId, FACE_BACKGROUND, cycle.size(),
                    cycle.stream().mapToInt(Integer::intValue).toArray()));
        }

        return new SkeletonMap(dartOrigin, dartTarget, dartFace, rotation,
                faces, vertexX, vertexY, edgePaths, vertexCount, edgeCount,
                countComponents(vertexCount, edges));
    }

    private static int[] copyPath(List<int[]> path) {
        int[] result = new int[path.size() * 2];
        for (int i = 0; i < path.size(); i++) {
            result[i * 2] = path.get(i)[0];
            result[i * 2 + 1] = path.get(i)[1];
        }
        return result;
    }

    private static double edgeDirection(List<SkelNode> nodes, List<SkelEdge> edges,
                                        int vertex, int dart) {
        SkelEdge edge = edges.get(dart / 2);
        List<int[]> path = edge.path();
        int other = (edge.from() == vertex) ? edge.to() : edge.from();
        int[] p0;
        int[] p1;
        if (path.size() >= 2) {
            if (edge.from() == vertex) {
                p0 = path.get(0);
                p1 = path.get(1);
            } else {
                p0 = path.get(path.size() - 1);
                p1 = path.get(path.size() - 2);
            }
        } else {
            SkelNode a = nodes.get(vertex);
            SkelNode b = nodes.get(other);
            p0 = new int[]{a.x(), a.y()};
            p1 = new int[]{b.x(), b.y()};
        }
        int dx = p1[0] - p0[0];
        int dy = p1[1] - p0[1];
        if (dx == 0 && dy == 0) {
            SkelNode a = nodes.get(vertex);
            SkelNode b = nodes.get(other);
            dx = b.x() - a.x();
            dy = b.y() - a.y();
        }
        return Math.atan2(dy, dx);
    }

    private static List<SkelEdge> traceEdgesRobust(int[][] skeleton, List<SkelNode> nodes) {
        int h = skeleton.length;
        int w = skeleton[0].length;
        int[][] nodeAt = new int[h][w];
        for (int y = 0; y < h; y++) Arrays.fill(nodeAt[y], -1);
        for (SkelNode node : nodes) {
            if (node.x() < 0 || node.x() >= w || node.y() < 0 || node.y() >= h) continue;
            nodeAt[node.y()][node.x()] = node.id();
        }

        Set<Long> used = new HashSet<>();
        List<SkelEdge> edges = new ArrayList<>();
        for (SkelNode node : nodes) {
            if (node.x() < 0 || node.x() >= w || node.y() < 0 || node.y() >= h) continue;
            for (int dy = -1; dy <= 1; dy++) {
                for (int dx = -1; dx <= 1; dx++) {
                    if (dx == 0 && dy == 0) continue;
                    int nx = node.x() + dx;
                    int ny = node.y() + dy;
                    if (nx < 0 || nx >= w || ny < 0 || ny >= h) continue;
                    if (skeleton[ny][nx] == 0) continue;
                    if (used.contains(pairKey(w, node.x(), node.y(), nx, ny))) continue;

                    List<int[]> path = new ArrayList<>();
                    int prevX = node.x();
                    int prevY = node.y();
                    int cx = nx;
                    int cy = ny;
                    used.add(pairKey(w, prevX, prevY, cx, cy));
                    path.add(new int[]{cx, cy});

                    int guard = 0;
                    while (nodeAt[cy][cx] < 0 && guard++ < w * h) {
                        int nextX = -1;
                        int nextY = -1;
                        boolean ambiguous = false;
                        for (int ddy = -1; ddy <= 1; ddy++) {
                            for (int ddx = -1; ddx <= 1; ddx++) {
                                if (ddx == 0 && ddy == 0) continue;
                                int tx = cx + ddx;
                                int ty = cy + ddy;
                                if (tx < 0 || tx >= w || ty < 0 || ty >= h) continue;
                                if (tx == prevX && ty == prevY) continue;
                                if (skeleton[ty][tx] == 0) continue;
                                if (used.contains(pairKey(w, cx, cy, tx, ty))) continue;
                                if (nextX >= 0) {
                                    ambiguous = true;
                                    break;
                                }
                                nextX = tx;
                                nextY = ty;
                            }
                            if (ambiguous) break;
                        }
                        if (ambiguous || nextX < 0) break;
                        used.add(pairKey(w, cx, cy, nextX, nextY));
                        prevX = cx;
                        prevY = cy;
                        cx = nextX;
                        cy = nextY;
                        path.add(new int[]{cx, cy});
                    }

                    if (nodeAt[cy][cx] >= 0) {
                        edges.add(new SkelEdge(node.id(), nodeAt[cy][cx], path));
                    }
                }
            }
        }
        return edges;
    }

    private static long pairKey(int width, int ax, int ay, int bx, int by) {
        int a = ay * width + ax;
        int b = by * width + bx;
        int low = Math.min(a, b);
        int high = Math.max(a, b);
        return (((long) low) << 32) ^ (high & 0xFFFF_FFFFL);
    }

    private static Graph compactGraph(List<SkelNode> nodes, List<SkelEdge> edges) {
        boolean[] used = new boolean[nodes.size()];
        for (SkelEdge edge : edges) {
            if (edge.from() >= 0 && edge.from() < used.length) used[edge.from()] = true;
            if (edge.to() >= 0 && edge.to() < used.length) used[edge.to()] = true;
        }
        int[] oldToNew = new int[nodes.size()];
        Arrays.fill(oldToNew, -1);
        List<SkelNode> compactedNodes = new ArrayList<>();
        for (int i = 0; i < nodes.size(); i++) {
            if (!used[i]) continue;
            oldToNew[i] = compactedNodes.size();
            SkelNode old = nodes.get(i);
            compactedNodes.add(new SkelNode(oldToNew[i], old.x(), old.y(),
                    old.degree(), old.isEndpoint()));
        }
        List<SkelEdge> compactedEdges = new ArrayList<>();
        for (SkelEdge edge : edges) {
            if (edge.from() < 0 || edge.from() >= oldToNew.length
                    || edge.to() < 0 || edge.to() >= oldToNew.length) {
                continue;
            }
            int from = oldToNew[edge.from()];
            int to = oldToNew[edge.to()];
            if (from < 0 || to < 0) continue;
            compactedEdges.add(new SkelEdge(from, to, edge.path()));
        }
        return new Graph(compactedNodes, compactedEdges);
    }

    private static void addPureCycleNodes(int[][] skeleton, List<SkelNode> nodes) {
        int h = skeleton.length;
        int w = skeleton[0].length;
        boolean[][] visited = new boolean[h][w];
        Set<Long> nodePositions = new HashSet<>();
        for (SkelNode node : nodes) {
            nodePositions.add(positionKey(node.x(), node.y()));
        }
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                if (skeleton[y][x] == 0 || visited[y][x]) continue;
                List<int[]> component = new ArrayList<>();
                boolean hasNode = false;
                ArrayDeque<int[]> queue = new ArrayDeque<>();
                queue.add(new int[]{x, y});
                visited[y][x] = true;
                while (!queue.isEmpty()) {
                    int[] p = queue.poll();
                    int cx = p[0];
                    int cy = p[1];
                    component.add(p);
                    if (nodePositions.contains(positionKey(cx, cy))) hasNode = true;
                    for (int dy = -1; dy <= 1; dy++) {
                        for (int dx = -1; dx <= 1; dx++) {
                            if (dx == 0 && dy == 0) continue;
                            int nx = cx + dx;
                            int ny = cy + dy;
                            if (nx < 0 || nx >= w || ny < 0 || ny >= h) continue;
                            if (skeleton[ny][nx] == 0 || visited[ny][nx]) continue;
                            visited[ny][nx] = true;
                            queue.add(new int[]{nx, ny});
                        }
                    }
                }
                if (!hasNode && component.size() >= 4) {
                    int[] first = component.getFirst();
                    int id = nodes.size();
                    nodes.add(new SkelNode(id, first[0], first[1], 2, false));
                    nodePositions.add(positionKey(first[0], first[1]));
                }
            }
        }
    }

    private static long positionKey(int x, int y) {
        return (((long) x) << 32) ^ (y & 0xFFFF_FFFFL);
    }

    private static int indexOf(int[] values, int value) {
        for (int i = 0; i < values.length; i++) {
            if (values[i] == value) return i;
        }
        return -1;
    }

    private static int countComponents(int vertexCount, List<SkelEdge> edges) {
        if (vertexCount == 0) return 0;
        int[] parent = new int[vertexCount];
        for (int i = 0; i < vertexCount; i++) parent[i] = i;
        for (SkelEdge edge : edges) union(parent, edge.from(), edge.to());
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

    @Override
    public int vertexCount() {
        return vertexCount;
    }

    @Override
    public int edgeCount() {
        return edgeCount;
    }

    @Override
    public int dartCount() {
        return dartOrigin.length;
    }

    @Override
    public int faceCount() {
        return faces.size();
    }

    @Override
    public int components() {
        return components;
    }

    @Override
    public int foregroundFaceCount() {
        return 0;
    }

    @Override
    public int backgroundFaceCount() {
        return faces.size();
    }

    @Override
    public int eulerCharacteristic() {
        return vertexCount - edgeCount + faces.size();
    }

    @Override
    public int[] dartOrigin() {
        return dartOrigin;
    }

    @Override
    public int[] dartTarget() {
        return dartTarget;
    }

    @Override
    public int[] dartFace() {
        return dartFace;
    }

    @Override
    public int[][] rotation() {
        return rotation;
    }

    @Override
    public List<? extends PlanarFace> faces() {
        return faces;
    }

    @Override
    public int[] vertexX() {
        return vertexX.clone();
    }

    @Override
    public int[] vertexY() {
        return vertexY.clone();
    }

    @Override
    public List<int[]> edgePaths() {
        return edgePaths;
    }

    private static final int FACE_BACKGROUND = 0;

    private record Graph(List<SkelNode> nodes, List<SkelEdge> edges) {}
}
