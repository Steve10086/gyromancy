package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** Diagnostic dump used while tuning the debug matcher; no production coupling. */
class TopoDiagnosticTest {

    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] TEMPLATES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain",
            "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana", "motion",
            "outer_circle_1", "outer_circle_2", "outer_circle_3", "revert", "shape",
            "space", "split", "star", "water", "wind"
    };
    private static final String[] IMAGES = {
            "arrow_1", "circle_outer_1", "figure_8_1", "fire_1", "fire_3_hard",
            "revert_1", "square_1", "star_1", "water_1", "water_3", "wind_1", "noise_5"
    };

    @Test
    @Disabled("Diagnostic dump; run manually while tuning the debug matcher")
    void dumpTopMatches() {
        List<Entry> templates = new ArrayList<>();
        for (String name : TEMPLATES) {
            int[][] pattern = TemplateLoader.loadNative(SYMBOL_DIR + name + ".png");
            if (!hasForeground(pattern)) continue;
            templates.add(new Entry(name, bundle(pattern)));
        }

        for (String name : IMAGES) {
            int[][] image = TemplateLoader.loadNative("/test_images/symbol/" + name + ".png");
            if (!hasForeground(image)) continue;
            Bundle input = bundle(image);
            List<Score> scores = new ArrayList<>();
            for (Entry template : templates) {
                TopoSignature a = input.preferred(template.bundle);
                TopoSignature b = template.bundle.preferred(input);
                scores.add(new Score(template.name, a.similarity(b),
                        a.wlSimilarity(b), a.featureSimilarity(b), input.kind(template.bundle)));
            }
            scores.sort(Comparator.comparingDouble(Score::score).reversed());
            System.out.printf("%-16s size=%dx%d %s%n",
                    name, image[0].length, image.length, input.summary());
            for (int i = 0; i < Math.min(5, scores.size()); i++) {
                Score score = scores.get(i);
                System.out.printf("  %d. %-18s %.3f wl=%.3f feat=%.3f %s%n",
                        i + 1, score.name, score.score, score.wl, score.feature, score.kind);
            }
        }
    }

    private static Bundle bundle(int[][] image) {
        int size = Math.max(4, Math.min(32, Math.max(image.length, image[0].length)));
        int[][] normalized = BinaryResampler.cropAndResizePreserveForeground(image, size);
        boolean thin = StrokeWidthEstimator.isThin(normalized);
        PixelGraphMap pixelMap = thin ? PixelGraphMap.extract(normalized) : null;
        TopoSignature pixel = pixelMap != null && pixelMap.edgeCount() > 0
                ? TopoSignature.of(pixelMap) : null;
        SkeletonMap skeletonMap = SkeletonMap.extract(normalized);
        TopoSignature skeleton = skeletonMap.edgeCount() > 0
                ? TopoSignature.of(skeletonMap) : null;
        TopoSignature region = TopoSignature.of(BoundaryMap.extract(normalized));
        return new Bundle(pixel, skeleton, region, thin);
    }

    private static boolean hasForeground(int[][] image) {
        for (int[] row : image) {
            for (int value : row) {
                if (value != 0) return true;
            }
        }
        return false;
    }

    private record Entry(String name, Bundle bundle) {}

    private record Score(String name, double score, double wl, double feature, String kind) {}

    private record Bundle(TopoSignature pixel,
                          TopoSignature skeleton,
                          TopoSignature region,
                          boolean thin) {
        TopoSignature preferred(Bundle other) {
            if (thin && other.thin && pixel != null && other.pixel != null) return pixel;
            return skeleton != null && other.skeleton != null ? skeleton : region;
        }

        String kind(Bundle other) {
            if (thin && other.thin && pixel != null && other.pixel != null) return "pixel";
            return skeleton != null && other.skeleton != null ? "skeleton" : "region";
        }

        String summary() {
            TopoSignature signature = thin && pixel != null ? pixel
                    : skeleton != null ? skeleton : region;
            String kind = thin && pixel != null ? "pixel "
                    : skeleton != null ? "skeleton " : "region ";
            return kind + signature.summary();
        }
    }
}
