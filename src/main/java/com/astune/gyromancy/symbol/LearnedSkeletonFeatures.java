package com.astune.gyromancy.symbol;

import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelEdge;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Feature layout shared with the frozen Python edge-cost and graph-verifier checkpoints. */
final class LearnedSkeletonFeatures {
    static final int SAMPLES = 33;
    static final int FEATURES = 38;
    private static final double[] GAUSSIAN = gaussian();

    private LearnedSkeletonFeatures() {}

    record Vec(double x, double y) {
        Vec add(Vec p) { return new Vec(x+p.x, y+p.y); }
        Vec minus(Vec p) { return new Vec(x-p.x, y-p.y); }
        Vec scale(double c) { return new Vec(x*c, y*c); }
        Vec perpendicular() { return new Vec(-y, x); }
        double dot(Vec p) { return x*p.x + y*p.y; }
        double cross(Vec p) { return x*p.y - y*p.x; }
        double norm() { return Math.hypot(x, y); }
        Vec unit() { return scale(1 / Math.max(1e-5, norm())); }
        Vec relative(Vec axis) { return new Vec(dot(axis), dot(axis.perpendicular())); }
    }

    private record Incident(int edge, Vec direction, double length) {}
    record EdgeInput(float[] paths, float[] context) {}
    record Graph(Vec[][] paths, List<SkelEdge> edges, double[][] traits, Vec[] center, Vec[] direction, boolean[][] adjacent) {}
    record MatchInput(float[] features, float[] links, int size) {}

    private static double[] gaussian() {
        var weights = new double[7];
        double total = 0;
        for (int i = -3; i <= 3; i++) total += weights[i+3] = Math.exp(-.5 * i*i / (.85*.85));
        for (int i = 0; i < weights.length; i++) weights[i] /= total;
        return weights;
    }

    static Vec[] sample(List<int[]> points, int x0, int y0, int scale) {
        Vec[] result = new Vec[SAMPLES];
        if (points.isEmpty()) {
            Arrays.fill(result, new Vec(0, 0));
            return result;
        }
        double[] length = new double[points.size()];
        for (int i = 1; i < points.size(); i++) {
            int[] p = points.get(i-1), q = points.get(i);
            length[i] = length[i-1] + Math.hypot(q[0]-p[0], q[1]-p[1]);
        }
        int right = 0;
        for (int i = 0; i < SAMPLES; i++) {
            double s = length[length.length-1] * i / (SAMPLES-1);
            while (right+1 < length.length && length[right] < s) right++;
            int left = Math.max(0, right-1);
            double d = length[right]-length[left];
            double a = d > 0 ? (s-length[left])/d : 0.;
            var p = points.get(left);
            var q = points.get(right);
            result[i] = new Vec((p[0]+a*(q[0]-p[0])+x0+.5)/scale, (p[1]+a*(q[1]-p[1])+y0+.5)/scale);
        }
        return result;
    }

    private static int cap(int i) { return Math.max(0, Math.min(SAMPLES-1, i)); }

    private static Vec mean(Vec[] path) {
        Vec total = new Vec(0, 0);
        for (Vec p : path) total = total.add(p);
        return total.scale(1. / path.length);
    }

    static EdgeInput edgeInput(Graph graph) {
        int n = graph.edges.size();
        float[] shape = new float[n * 2 * 8 * SAMPLES];
        float[] context = new float[n * 2 * 23];
        double[] lengths = new double[n];
        Vec[][] smooth = new Vec[n][SAMPLES];
        Vec center = new Vec(0, 0);
        double total = 0;
        Map<Integer, List<Incident>> incidents = new HashMap<>();
        for (int i = 0; i < n; i++) {
            for (int j = 0; j < SAMPLES; j++) {
                Vec value = new Vec(0, 0);
                for (int k = -3; k <= 3; k++) value = value.add(graph.paths[i][cap(j+k)].scale(GAUSSIAN[k+3]));
                smooth[i][j] = value;
                if (j > 0) lengths[i] += value.minus(smooth[i][j-1]).norm();
            }
            lengths[i] = Math.max(1e-4, lengths[i]);
            center = center.add(mean(smooth[i]).scale(lengths[i]));
            total += lengths[i];
            var edge = graph.edges.get(i);
            incidents.computeIfAbsent(edge.from(), ignored -> new ArrayList<>()).add(
                    new Incident(i, smooth[i][5].minus(smooth[i][0]).unit(), lengths[i]));
            incidents.computeIfAbsent(edge.to(), ignored -> new ArrayList<>()).add(
                    new Incident(i, smooth[i][27].minus(smooth[i][32]).unit(), lengths[i]));
        }
        if (n == 0) return new EdgeInput(shape, context);
        center = center.scale(1. / total);
        double radius = 0;
        for (Vec[] path : smooth)
            for (Vec p : path) radius += p.minus(center).dot(p.minus(center));
        double span = Math.max(1., 3*Math.sqrt(radius/(n*SAMPLES)));
        for (int i = 0; i < n; i++) {
            var edge = graph.edges.get(i);
            for (int r = 0; r < 2; r++) {
                Vec[] p = new Vec[SAMPLES], thin = new Vec[SAMPLES];
                for (int j = 0; j < SAMPLES; j++) p[j] = smooth[i][r == 0 ? j : 32-j];
                Vec chord = p[32].minus(p[0]);
                Vec axis = (chord.norm() > .2*lengths[i] ? chord : p[6].minus(p[0])).unit();
                for (int j = 0; j < SAMPLES; j++) thin[j] = p[cap(j+2)].minus(p[cap(j-2)]).unit().relative(axis);
                for (int j = 0; j < SAMPLES; j++) {
                    Vec local = p[j].minus(p[0]).relative(axis).scale(1/lengths[i]);
                    Vec broad = p[cap(j+5)].minus(p[cap(j-5)]).unit().relative(axis);
                    Vec before = thin[cap(j-2)], after = thin[cap(j+2)];
                    int base = (i*2+r)*8*SAMPLES + j;
                    double[] channels = {local.x, local.y, thin[j].x, thin[j].y, broad.x, broad.y,
                            before.cross(after), before.dot(after)};
                    for (int c = 0; c < channels.length; c++) shape[base+c*SAMPLES] = (float) channels[c];
                }
                int a = r == 0 ? edge.from() : edge.to(), b = r == 0 ? edge.to() : edge.from();
                Vec relative = center.minus(mean(p)).relative(axis).scale(1/span);
                int k = (i*2+r)*23;
                context[k] = (float) (lengths[i]/span);
                context[k+1] = (float) (chord.norm()/lengths[i]);
                context[k+2] = a == b ? 1 : 0;
                context[k+3] = Math.min(5, incidents.get(a).size()) / 5f;
                context[k+4] = Math.min(5, incidents.get(b).size()) / 5f;
                context[k+5] = (float) relative.x;
                context[k+6] = (float) relative.y;
                histogram(context, k+7, incidents.get(a), i, p[5].minus(p[0]).unit(), lengths[i]);
                histogram(context, k+15, incidents.get(b), i, p[27].minus(p[32]).unit(), lengths[i]);
            }
        }
        return new EdgeInput(shape, context);
    }

    private static void histogram(float[] output, int offset, List<Incident> incidents, int own, Vec axis, double length) {
        double[] bins = new double[8];
        for (var e : incidents) {
            if (e.edge == own) continue;
            Vec pos = e.direction.relative(axis);
            double angle = Math.atan2(pos.y, pos.x);
            for (int i = 0; i < bins.length; i++)
                bins[i] += Math.pow(Math.max(0., Math.cos(i * Math.PI / 4 - angle)), 6) * Math.min(2., e.length/length);
        }
        for (int i = 0; i < bins.length; i++) output[offset+i] = (float) Math.log1p(bins[i]);
    }

    static Graph graph(SkeletonMatcher.SkeletonStats stats, int x0, int y0, int k) {
        var edges = stats.preEdges();
        int n = edges.size();
        Vec[][] samples = new Vec[n][];
        Vec[] position = new Vec[n], direction = new Vec[n];
        boolean[][] adjacent = new boolean[n][n];
        double[][] traits = new double[n][9];
        if (n == 0) return new Graph(samples, edges, traits, position, direction, adjacent);
        int[] degrees = new int[stats.nodes()];
        double minX = Double.POSITIVE_INFINITY, maxX = Double.NEGATIVE_INFINITY;
        double minY = Double.POSITIVE_INFINITY, maxY = Double.NEGATIVE_INFINITY;
        Vec center = new Vec(0, 0);
        for (int i = 0; i < n; i++) {
            var edge = edges.get(i);
            degrees[edge.from()]++;
            degrees[edge.to()]++;
            samples[i] = sample(edge.path(), x0, y0, k);
            for (Vec p : samples[i]) {
                minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
                minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
                center = center.add(p);
            }
        }
        center = center.scale(1. / (n*SAMPLES));
        double span = Math.max(1, Math.hypot(maxX-minX, maxY-minY));
        for (int i = 0; i < n; i++) {
            var e = edges.get(i);
            Vec[] p = samples[i];
            Vec chord = p[p.length-1].minus(p[0]);
            double length = 0, turn = 0, peak = 0;
            int turns = 0;
            Vec prev = null;
            for (int j = 1; j < p.length; j++) {
                Vec directionStep = p[j].minus(p[j-1]);
                double step = directionStep.norm();
                length += step;
                if (step <= 1e-7) continue;
                Vec next = directionStep.scale(1/step);
                if (prev != null) {
                    double angle = Math.acos(Math.clamp(prev.dot(next), -1., 1.))/Math.PI;
                    turn += angle;
                    peak = Math.max(peak, angle);
                    turns++;
                }
                prev = next;
            }
            int a = degrees[e.from()], b = degrees[e.to()];
            position[i] = mean(p).minus(center).scale(1/span);
            direction[i] = chord.scale(1/Math.max(1e-7, chord.norm()));
            traits[i] = new double[]{length/span, chord.norm()/span, chord.norm()/Math.max(length,1e-7),
                    turn/Math.max(1, turns), peak, Math.min(a,b)/4., Math.max(a,b)/4., position[i].norm(),
                    e.from()==e.to() ? 1. : 0.};
            for (int j = 0; j < i; j++) {
                var other = edges.get(j);
                adjacent[i][j] = adjacent[j][i] = e.from() == other.from() || e.from() == other.to()
                        || e.to() == other.from() || e.to() == other.to();
            }
        }
        return new Graph(samples, edges, traits, position, direction, adjacent);
    }

    private record Pair(int template, int input, double cost) {}

    static MatchInput aligned(Graph a, Graph b, SkeletonMatcher.LiveEdges live, double[][] cost, int[] assignment) {
        var left = live.template();
        var right = live.input();
        List<Pair> pairs = new ArrayList<>();
        boolean[] matchedA = new boolean[a.edges.size()], matchedB = new boolean[b.edges.size()];
        for (int i = 0; i < Math.min(assignment.length,left.size()); i++) {
            int j = assignment[i];
            if (j >= right.size()) continue;
            int x = left.get(i), y = right.get(j);
            pairs.add(new Pair(x, y, cost[i][j]));
            matchedA[x] = matchedB[y] = true;
        }
        for (int i = 0; i < matchedA.length; i++) if (!matchedA[i]) pairs.add(new Pair(i, -1, 0.));
        for (int i = 0; i < matchedB.length; i++) if (!matchedB[i]) pairs.add(new Pair(-1, i, 0.));
        int n = Math.max(1, pairs.size());
        float[] features = new float[n*FEATURES], links = new float[2*n*n];
        for (int i = 0; i < pairs.size(); i++) {
            Pair own = pairs.get(i);
            int x = own.template, y = own.input;
            int start = i*FEATURES;
            for (int field = 0; field < 9; field++) {
                double u = x >= 0 ? a.traits[x][field] : 0.;
                double v = y >= 0 ? b.traits[y][field] : 0.;
                features[start+field] = (float) u;
                features[start+9+field] = (float) v;
                if (x >= 0 && y >= 0) features[start+18+field] = (float) Math.abs(u-v);
            }
            features[start+27] = x >= 0 ? 1 : 0;
            features[start+28] = y >= 0 ? 1 : 0;
            features[start+29] = left.contains(x) ? 1 : 0;
            features[start+30] = right.contains(y) ? 1 : 0;
            features[start+31] = (float) own.cost;
            int degreeA = 0, degreeB = 0, different = 0, comparable = 0;
            double distance = 0, maxDistance = 0, parallel = 0;
            for (int j = 0; j < pairs.size(); j++) {
                Pair other = pairs.get(j);
                int p = other.template, q = other.input;
                boolean linkA = x >= 0 && p >= 0 && a.adjacent[x][p];
                boolean linkB = y >= 0 && q >= 0 && b.adjacent[y][q];
                if (linkA) { degreeA++; links[i*n+j] = 1f; }
                if (linkB) { degreeB++; links[n*n+i*n+j] = 1f; }
                if (linkA != linkB) different++;
                if (i == j || x < 0 || y < 0 || p < 0 || q < 0) continue;
                comparable++;
                double gap = Math.abs(a.center[x].minus(a.center[p]).norm() - b.center[y].minus(b.center[q]).norm());
                distance += gap;
                maxDistance = Math.max(maxDistance, gap);
                parallel += Math.abs(Math.abs(a.direction[x].dot(a.direction[p])) - Math.abs(b.direction[y].dot(b.direction[q])));
            }
            features[start+32] = degreeA/4f;
            features[start+33] = degreeB/4f;
            features[start+34] = different/4f;
            features[start+35] = (float) (distance/Math.max(1, comparable));
            features[start+36] = (float) maxDistance;
            features[start+37] = (float) (parallel/Math.max(1, comparable));
        }
        return new MatchInput(features, links, n);
    }
}
