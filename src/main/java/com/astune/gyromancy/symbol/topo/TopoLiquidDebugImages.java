package com.astune.gyromancy.symbol.topo;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;

/** Saves the exact input, winning warp, and winning template from one inference. */
final class TopoLiquidDebugImages {
    private static final DateTimeFormatter TIMESTAMP = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss-SSS", Locale.ROOT);

    private TopoLiquidDebugImages() {}

    static Path write(Path root, TopoNeuralDebugMatcher.Inference result,
                      String templateId, String mainline, int rawWidth, int rawHeight,
                      long inferenceMillis) throws IOException {
        Files.createDirectories(root);
        String safeId = templateId.replaceAll("[^A-Za-z0-9_-]", "_");
        Path directory = Files.createTempDirectory(root, TIMESTAMP.format(LocalDateTime.now()) + "_" + safeId + "_");
        BufferedImage input = image(result.input().pixels(), result.input().side());
        BufferedImage warped = image(result.warped(), 32);
        BufferedImage template = image(result.template(), 32);
        save(input, directory.resolve("input.png"));
        save(warped, directory.resolve("warped.png"));
        save(template, directory.resolve("template.png"));
        save(preview(input, warped, template, templateId, result), directory.resolve("preview.png"));
        String description = String.format(Locale.ROOT,
                "matched_template=%s%nmainline=%s%nraw_input=%dx%d%nmodel_input=%dx%d%n"
                + "warped_input=32x32%ntemplate=32x32%nlogit=%.8f%noverlap_dice=%.8f%n"
                + "template_view_quarter_turns=%d%ninference_ms=%d%n",
                templateId, mainline, rawWidth, rawHeight, result.input().side(), result.input().side(),
                result.scores()[result.winner()], result.overlap(), result.view(), inferenceMillis);
        Files.writeString(directory.resolve("info.txt"), description, StandardCharsets.UTF_8);
        return directory.resolve("preview.png").toAbsolutePath().normalize();
    }

    static BufferedImage image(float[] pixels, int side) {
        if (side < 1 || pixels.length != Math.multiplyExact(side, side)) throw new IllegalArgumentException("invalid image dimensions");
        BufferedImage image = new BufferedImage(side, side, BufferedImage.TYPE_INT_RGB);
        for (int y = 0; y < side; y++) for (int x = 0; x < side; x++) {
            float pixel = pixels[y * side + x];
            if (!Float.isFinite(pixel)) throw new IllegalArgumentException("non-finite pixel");
            int gray = 255 - Math.round(Math.max(0f, Math.min(1f, pixel)) * 255f);
            image.setRGB(x, y, (gray << 16) | (gray << 8) | gray);
        }
        return image;
    }

    private static void save(BufferedImage image, Path path) throws IOException {
        if (!ImageIO.write(image, "png", path.toFile())) throw new IOException("PNG writer unavailable");
    }

    private static BufferedImage preview(BufferedImage input, BufferedImage warped, BufferedImage template,
                                         String templateId, TopoNeuralDebugMatcher.Inference result) {
        int cell = 256, gap = 16, margin = 16, header = 62;
        int width = 2 * margin + 3 * cell + 2 * gap;
        BufferedImage image = new BufferedImage(width, header + cell + margin, BufferedImage.TYPE_INT_RGB);
        Graphics2D g = image.createGraphics();
        try {
            g.setColor(Color.WHITE); g.fillRect(0, 0, image.getWidth(), image.getHeight());
            g.setColor(Color.BLACK); g.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 14));
            g.drawString(String.format(Locale.ROOT, "Matched: %s   logit %.3f   overlap %.3f",
                    templateId, result.scores()[result.winner()], result.overlap()), margin, 17);
            g.drawString("Input (native)", margin, 42);
            g.drawString("Warped input", margin + cell + gap, 42);
            g.drawString("Matched template", margin + 2 * (cell + gap), 42);
            g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_NEAREST_NEIGHBOR);
            g.drawImage(input, margin, header, cell, cell, null);
            g.drawImage(warped, margin + cell + gap, header, cell, cell, null);
            g.drawImage(template, margin + 2 * (cell + gap), header, cell, cell, null);
        } finally {
            g.dispose();
        }
        return image;
    }
}
