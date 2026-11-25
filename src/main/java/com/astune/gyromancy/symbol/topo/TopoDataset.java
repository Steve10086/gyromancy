package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.FloodFillExtractor;
import net.minecraft.core.Registry;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;

public final class TopoDataset {

    public static final String NONE_LABEL = "none";

    private static final Object LOCK = new Object();
    private static final Path ROOT = Path.of("topo_dataset").toAbsolutePath();
    private static final Path CAPTURES_DIR = ROOT.resolve("captures");
    private static final Path CAPTURES_INDEX = ROOT.resolve("captures.tsv");
    private static final Path LABELS_INDEX = ROOT.resolve("labels.tsv");
    private static final Path REPORTS_DIR = ROOT.resolve("reports");
    private static final DateTimeFormatter STAMP =
            DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss-SSS", Locale.ROOT);
    private static final AtomicLong SEQUENCE = new AtomicLong();

    private static String session = "default";
    private static String pendingLabel;
    private static int auditPercent;
    private static LastCapture lastCapture;
    private static long captureCount;

    private TopoDataset() {}

    public record LastCapture(String id, String label, int width, int height) {}

    public record Status(boolean capturePending,
                         String pendingLabel,
                         int auditPercent,
                         String session,
                         long captures,
                         Path root) {}

    public record Report(int labeled,
                         int runeCaptures,
                         int noneCaptures,
                         int top1,
                         int top3,
                         int falseAccepts,
                         int falseRejects,
                         double macroTop1,
                         Path path) {}

    public static Path root() {
        return ROOT;
    }

    public static void setPendingLabel(String label) {
        synchronized (LOCK) {
            pendingLabel = label;
        }
    }

    public static void clearPendingLabel() {
        synchronized (LOCK) {
            pendingLabel = null;
        }
    }

    public static void setAuditPercent(int percent) {
        synchronized (LOCK) {
            auditPercent = Math.max(0, Math.min(100, percent));
        }
    }

    public static void setSession(String value) {
        synchronized (LOCK) {
            session = value;
        }
    }

    public static Status status() {
        synchronized (LOCK) {
            return new Status(pendingLabel != null, pendingLabel, auditPercent,
                    session, captureCount, ROOT);
        }
    }

    public static boolean beforeRecognition(ServerLevel level,
                                            FloodFillExtractor.ExtractedGlyph glyph) {
        String label;
        boolean audit;
        synchronized (LOCK) {
            if (pendingLabel == null && auditPercent == 0) return false;
        }

        int[][] raw = FloodFillExtractor.rawGlyphMatrix(glyph);
        if (!hasForeground(raw)) return false;

        synchronized (LOCK) {
            if (pendingLabel != null) {
                label = pendingLabel;
                pendingLabel = null;
                audit = false;
            } else {
                if (auditPercent == 0 || level.random.nextInt(100) >= auditPercent) return false;
                label = null;
                audit = true;
            }
        }

        LastCapture captured;
        try {
            captured = write(raw, label, audit ? "audit" : "manual",
                    audit ? "audit" : "manual");
        } catch (IOException e) {
            Gyromancy.LOGGER.error("[TopoDataset] Failed to write capture", e);
            broadcast(level, "[TopoDataset] Capture failed: " + e.getMessage());
            return audit;
        }

        if (audit) {
            broadcast(level, "[TopoDataset] Audit sample " + captured.id()
                    + " saved unlabeled (" + captured.width() + "x" + captured.height()
                    + "). Label: /gyromancy test topo label " + captured.id()
                    + " <symbol|none>");
        } else {
            broadcast(level, "[TopoDataset] Captured " + captured.id() + " as "
                    + captured.label() + " (" + captured.width() + "x"
                    + captured.height() + ")");
        }
        return audit;
    }

    public static LastCapture captureGlyph(ServerLevel level,
                                           FloodFillExtractor.ExtractedGlyph glyph,
                                           String label,
                                           String source,
                                           String style) {
        int[][] raw = FloodFillExtractor.rawGlyphMatrix(glyph);
        if (!hasForeground(raw)) return null;
        synchronized (LOCK) {
            try {
                return write(raw, label, source, style);
            } catch (IOException e) {
                Gyromancy.LOGGER.error("[TopoDataset] Failed to write guided capture", e);
                broadcast(level, "[TopoDataset] Capture failed: " + e.getMessage());
                return null;
            }
        }
    }

    public static boolean labelLast(String label) {
        synchronized (LOCK) {
            if (lastCapture == null) return false;
            return labelLocked(lastCapture.id(), label);
        }
    }

    public static boolean label(String id, String label) {
        synchronized (LOCK) {
            return labelLocked(id, label);
        }
    }

    private static boolean labelLocked(String id, String label) {
        if (id == null || !id.matches("[A-Za-z0-9_.-]+")
                || !Files.isRegularFile(CAPTURES_DIR.resolve(id + ".txt"))) {
            return false;
        }
        try {
            appendLabel(id, label);
            if (lastCapture != null && lastCapture.id().equals(id)) {
                lastCapture = new LastCapture(id, label,
                        lastCapture.width(), lastCapture.height());
            }
            return true;
        } catch (IOException e) {
            Gyromancy.LOGGER.error("[TopoDataset] Failed to label capture {}", id, e);
            return false;
        }
    }

    public static String lastCaptureId() {
        synchronized (LOCK) {
            return lastCapture == null ? null : lastCapture.id();
        }
    }

    public static boolean discard(String id) {
        if (id == null || !id.matches("[A-Za-z0-9_.-]+")) return false;
        synchronized (LOCK) {
            Path file = CAPTURES_DIR.resolve(id + ".txt");
            if (!Files.isRegularFile(file)) return false;
            try {
                removeRows(CAPTURES_INDEX, id);
                removeRows(LABELS_INDEX, id);
                Files.deleteIfExists(file);
                if (captureCount > 0) captureCount--;
                if (lastCapture != null && lastCapture.id().equals(id)) lastCapture = null;
                return true;
            } catch (IOException e) {
                Gyromancy.LOGGER.error("[TopoDataset] Failed to discard capture {}", id, e);
                return false;
            }
        }
    }

    public static Report evaluate(Registry<SymbolTemplate> registry) throws IOException {
        if (!Files.isRegularFile(CAPTURES_INDEX)) return null;

        Map<String, CaptureRow> captures = readCaptures();
        Map<String, String> labels = readLabels();
        if (captures.isEmpty() || labels.isEmpty()) return null;

        Map<String, int[]> perLabel = new LinkedHashMap<>();
        Map<String, int[]> confusion = new LinkedHashMap<>();
        int runeCaptures = 0;
        int noneCaptures = 0;
        int top1 = 0;
        int top3 = 0;
        int falseAccepts = 0;
        int falseRejects = 0;

        for (CaptureRow capture : captures.values()) {
            String label = labels.get(capture.id());
            if (label == null) continue;
            int[][] raw = readMatrix(capture);
            List<TopoDebugMatcher.Match> matches =
                    TopoDebugMatcher.recognize(raw, registry);
            boolean accepted = !matches.isEmpty()
                    && (matches.getFirst().verdict() == TopoDebugMatcher.Verdict.INDEXABLE
                    || matches.getFirst().verdict() == TopoDebugMatcher.Verdict.DISTORTED);

            if (NONE_LABEL.equals(label)) {
                noneCaptures++;
                if (accepted) falseAccepts++;
                continue;
            }

            runeCaptures++;
            int[] stats = perLabel.computeIfAbsent(label, ignored -> new int[3]);
            stats[0]++;
            boolean own = false;
            boolean ownTop3 = false;
            for (int i = 0; i < matches.size(); i++) {
                TopoDebugMatcher.Match match = matches.get(i);
                if (!match.symbolId().toString().equals(label)) continue;
                if (i < 3) ownTop3 = true;
                if (i == 0 && accepted) own = true;
                break;
            }
            if (own) {
                stats[1]++;
                top1++;
            }
            if (ownTop3) {
                stats[2]++;
                top3++;
            }
            if (!accepted) {
                falseRejects++;
            } else {
                String predicted = matches.getFirst().symbolId().toString();
                String key = label + "\t" + predicted;
                confusion.merge(key, new int[]{1}, (a, b) -> {
                    a[0] += b[0];
                    return a;
                });
            }
        }

        double macro = perLabel.values().stream()
                .mapToDouble(stats -> stats[0] == 0 ? 0.0 : (double) stats[1] / stats[0])
                .average()
                .orElse(0.0);

        Path report = writeReport(perLabel, confusion, runeCaptures, noneCaptures,
                top1, top3, falseAccepts, falseRejects, macro);
        return new Report(runeCaptures + noneCaptures, runeCaptures, noneCaptures,
                top1, top3, falseAccepts, falseRejects, macro, report);
    }

    public static String normalizeLabel(String value) {
        if (value == null) return null;
        String trimmed = value.trim();
        if (trimmed.isEmpty()) return null;
        if (NONE_LABEL.equalsIgnoreCase(trimmed)) return NONE_LABEL;
        ResourceLocation id = ResourceLocation.tryParse(
                trimmed.contains(":") ? trimmed : Gyromancy.MODID + ":" + trimmed);
        return id == null ? null : id.toString();
    }

    private static LastCapture write(int[][] raw, String label,
                                     String source, String style) throws IOException {
        synchronized (LOCK) {
            Files.createDirectories(CAPTURES_DIR);
            ensureHeader(CAPTURES_INDEX,
                    "id\tfile\tsession\tcreated\twidth\theight\tpixels\tsource\tstyle\n");

            String id = "c-" + OffsetDateTime.now().format(STAMP)
                    + "-" + SEQUENCE.incrementAndGet();
            String fileName = id + ".txt";
            Path file = CAPTURES_DIR.resolve(fileName);
            Files.writeString(file, matrixText(raw), StandardCharsets.UTF_8,
                    StandardOpenOption.CREATE_NEW);

            int width = raw.length == 0 ? 0 : raw[0].length;
            int height = raw.length;
            int pixels = countPixels(raw);
            append(CAPTURES_INDEX, String.join("\t",
                    id, fileName, session, OffsetDateTime.now().toString(),
                    Integer.toString(width), Integer.toString(height),
                    Integer.toString(pixels), source, style) + "\n");
            if (label != null) appendLabel(id, label);

            captureCount++;
            lastCapture = new LastCapture(id, label, width, height);
            return lastCapture;
        }
    }

    private static void appendLabel(String id, String label) throws IOException {
        ensureHeader(LABELS_INDEX, "id\tlabel\n");
        append(LABELS_INDEX, id + "\t" + label + "\n");
    }

    private static void ensureHeader(Path file, String header) throws IOException {
        if (!Files.isRegularFile(file) || Files.size(file) == 0) {
            Files.writeString(file, header, StandardCharsets.UTF_8,
                    StandardOpenOption.CREATE, StandardOpenOption.TRUNCATE_EXISTING);
        }
    }

    private static void append(Path file, String line) throws IOException {
        Files.writeString(file, line, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }

    private static void removeRows(Path file, String id) throws IOException {
        if (!Files.isRegularFile(file)) return;
        List<String> lines = Files.readAllLines(file, StandardCharsets.UTF_8);
        List<String> kept = new ArrayList<>(lines.size());
        for (int i = 0; i < lines.size(); i++) {
            if (i == 0 || !lines.get(i).startsWith(id + "\t")) kept.add(lines.get(i));
        }
        String content = String.join("\n", kept);
        if (!content.isEmpty()) content += "\n";
        Files.writeString(file, content, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.TRUNCATE_EXISTING);
    }

    private static String matrixText(int[][] raw) {
        StringBuilder out = new StringBuilder(raw.length * (raw.length == 0 ? 0 : raw[0].length + 1));
        for (int[] row : raw) {
            for (int value : row) out.append(value == 0 ? '0' : '1');
            out.append('\n');
        }
        return out.toString();
    }

    private static Map<String, CaptureRow> readCaptures() throws IOException {
        Map<String, CaptureRow> rows = new LinkedHashMap<>();
        List<String> lines = Files.readAllLines(CAPTURES_INDEX, StandardCharsets.UTF_8);
        for (int i = 1; i < lines.size(); i++) {
            String[] parts = lines.get(i).split("\t", -1);
            if (parts.length < 8) continue;
            try {
                rows.put(parts[0], new CaptureRow(parts[0], CAPTURES_DIR.resolve(parts[1]),
                        Integer.parseInt(parts[4]), Integer.parseInt(parts[5])));
            } catch (NumberFormatException ignored) {
                Gyromancy.LOGGER.warn("[TopoDataset] Skipping malformed capture row {}", i + 1);
            }
        }
        return rows;
    }

    private static Map<String, String> readLabels() throws IOException {
        Map<String, String> labels = new LinkedHashMap<>();
        if (!Files.isRegularFile(LABELS_INDEX)) return labels;
        List<String> lines = Files.readAllLines(LABELS_INDEX, StandardCharsets.UTF_8);
        for (int i = 1; i < lines.size(); i++) {
            String[] parts = lines.get(i).split("\t", -1);
            if (parts.length >= 2) labels.put(parts[0], parts[1]);
        }
        return labels;
    }

    private static int[][] readMatrix(CaptureRow capture) throws IOException {
        if (!Files.isRegularFile(capture.file())) return new int[0][];
        List<String> lines = Files.readAllLines(capture.file(), StandardCharsets.UTF_8);
        int[][] raw = new int[capture.height()][capture.width()];
        for (int y = 0; y < Math.min(capture.height(), lines.size()); y++) {
            String line = lines.get(y).trim();
            for (int x = 0; x < Math.min(capture.width(), line.length()); x++) {
                raw[y][x] = line.charAt(x) == '0' ? 0 : 1;
            }
        }
        return raw;
    }

    private static Path writeReport(Map<String, int[]> perLabel,
                                    Map<String, int[]> confusion,
                                    int runeCaptures,
                                    int noneCaptures,
                                    int top1,
                                    int top3,
                                    int falseAccepts,
                                    int falseRejects,
                                    double macro) throws IOException {
        Files.createDirectories(REPORTS_DIR);
        Path report = REPORTS_DIR.resolve("report-" + OffsetDateTime.now().format(STAMP) + ".tsv");
        StringBuilder out = new StringBuilder();
        out.append("label\ttotal\ttop1\ttop1Rate\ttop3\ttop3Rate\n");
        List<Map.Entry<String, int[]>> entries = new ArrayList<>(perLabel.entrySet());
        entries.sort(Comparator.comparing(Map.Entry::getKey));
        for (Map.Entry<String, int[]> entry : entries) {
            int[] stats = entry.getValue();
            out.append(entry.getKey()).append('\t')
                    .append(stats[0]).append('\t')
                    .append(stats[1]).append('\t')
                    .append(rate(stats[1], stats[0])).append('\t')
                    .append(stats[2]).append('\t')
                    .append(rate(stats[2], stats[0])).append('\n');
        }
        out.append('\n');
        out.append("labeled\t").append(runeCaptures + noneCaptures).append('\n');
        out.append("runes\t").append(runeCaptures).append('\n');
        out.append("none\t").append(noneCaptures).append('\n');
        out.append("top1\t").append(top1).append('\n');
        out.append("top3\t").append(top3).append('\n');
        out.append("macroTop1\t").append(String.format(Locale.ROOT, "%.4f", macro)).append('\n');
        out.append("falseAccepts\t").append(falseAccepts).append('\n');
        out.append("falseRejects\t").append(falseRejects).append('\n');
        out.append("confusions\n");
        confusion.entrySet().stream()
                .sorted(Map.Entry.<String, int[]>comparingByValue(
                        Comparator.comparingInt(value -> -value[0])))
                .forEach(entry -> out.append(entry.getKey()).append('\t')
                        .append(entry.getValue()[0]).append('\n'));
        Files.writeString(report, out.toString(), StandardCharsets.UTF_8);
        return report;
    }

    private static String rate(int correct, int total) {
        return total == 0 ? "0.0000"
                : String.format(Locale.ROOT, "%.4f", (double) correct / total);
    }

    private static int countPixels(int[][] raw) {
        int count = 0;
        for (int[] row : raw) {
            for (int value : row) if (value != 0) count++;
        }
        return count;
    }

    private static boolean hasForeground(int[][] raw) {
        return countPixels(raw) > 0;
    }

    private static void broadcast(ServerLevel level, String message) {
        Component component = Component.literal(message);
        for (ServerPlayer player : level.players()) {
            player.sendSystemMessage(component);
        }
    }

    private record CaptureRow(String id, Path file, int width, int height) {}
}
