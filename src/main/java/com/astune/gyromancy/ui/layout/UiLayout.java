package com.astune.gyromancy.ui.layout;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonParseException;

import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.Collections;

/** Data-driven definition for one Gyromancy screen. */
public final class UiLayout {
    private static final Gson GSON = new GsonBuilder().create();
    private static final String RESOURCE_ROOT = "assets/gyromancy/ui/layouts/";

    private final String id;
    private final int designWidth;
    private final int designHeight;
    private final Map<String, Double> metrics;
    private final Element[] elements;
    private transient Map<String, Element> elementsById;

    private UiLayout(String id, int designWidth, int designHeight,
                     Map<String, Double> metrics, Element[] elements) {
        this.id = Objects.requireNonNull(id, "id");
        this.designWidth = designWidth;
        this.designHeight = designHeight;
        this.metrics = metrics == null ? Map.of()
                : Collections.unmodifiableMap(new LinkedHashMap<>(metrics));
        this.elements = elements == null ? new Element[0] : elements.clone();
        validate();
    }

    public static UiLayout load(String id) {
        String resource = RESOURCE_ROOT + id + ".json";
        ClassLoader loader = UiLayout.class.getClassLoader();
        try (InputStream stream = loader.getResourceAsStream(resource)) {
            if (stream == null) {
                throw new IllegalStateException("Missing UI layout '" + id
                        + "' (expected " + resource + ")");
            }
            try (Reader reader = new InputStreamReader(stream, StandardCharsets.UTF_8)) {
                return parse(id, reader);
            }
        } catch (IOException | JsonParseException exception) {
            throw new IllegalStateException("Could not load UI layout '" + id + "'", exception);
        }
    }

    public static UiLayout parse(String expectedId, Reader reader) {
        try {
            LayoutData data = GSON.fromJson(reader, LayoutData.class);
            if (data == null) throw new JsonParseException("Layout is empty");
            if (data.id != null && !expectedId.equals(data.id)) {
                throw new JsonParseException("Expected layout id '" + expectedId
                        + "' but found '" + data.id + "'");
            }
            return new UiLayout(expectedId, data.designWidth, data.designHeight,
                    data.metrics, data.elements);
        } catch (JsonParseException exception) {
            throw new IllegalArgumentException("Invalid UI layout '" + expectedId
                    + "': " + exception.getMessage(), exception);
        }
    }

    private void validate() {
        if (designWidth < 1 || designHeight < 1) {
            throw invalid("designWidth and designHeight must be positive");
        }
        Map<String, Element> map = new LinkedHashMap<>();
        for (Element element : elements) {
            if (element == null || element.id == null || element.id.isBlank()) {
                throw invalid("every element must have a non-empty id");
            }
            if (element.type == null || element.type.isBlank()) {
                throw invalid("element '" + element.id + "' has no type");
            }
            if (!Double.isFinite(element.x) || !Double.isFinite(element.y)
                    || !Double.isFinite(element.width) || !Double.isFinite(element.height)
                    || element.width <= 0 || element.height <= 0) {
                throw invalid("element '" + element.id + "' must have positive dimensions");
            }
            if (map.putIfAbsent(element.id, element) != null) {
                throw invalid("duplicate element id '" + element.id + "'");
            }
            if (element.columns < 0 || element.rows < 0
                    || element.stepX < 0 || element.stepY < 0) {
                throw invalid("element '" + element.id + "' has negative grid dimensions");
            }
            if ("slot_grid".equals(element.type)
                    && (element.columns < 1 || element.rows < 1
                    || (element.columns > 1 && element.stepX < 1)
                    || (element.rows > 1 && element.stepY < 1))) {
                throw invalid("slot_grid '" + element.id
                        + "' must define positive rows, columns and grid steps");
            }
            try {
                parseAnchor(element.anchor, element.id);
            } catch (IllegalArgumentException exception) {
                throw invalid(exception.getMessage());
            }
        }
        for (Element element : elements) {
            if (element.parent != null && !map.containsKey(element.parent)) {
                throw invalid("element '" + element.id + "' references missing parent '"
                        + element.parent + "'");
            }
        }
        for (Element element : elements) {
            Map<String, Boolean> ancestors = new LinkedHashMap<>();
            Element current = element;
            while (current.parent != null) {
                if (ancestors.put(current.id, Boolean.TRUE) != null) {
                    throw invalid("parent cycle involving element '" + current.id + "'");
                }
                current = map.get(current.parent);
                if (current.id.equals(element.id)) {
                    throw invalid("parent cycle involving element '" + current.id + "'");
                }
            }
        }
        if (metrics != null) {
            for (Map.Entry<String, Double> metric : metrics.entrySet()) {
                if (metric.getKey() == null || metric.getKey().isBlank()
                        || metric.getValue() == null || !Double.isFinite(metric.getValue())) {
                    throw invalid("metrics must contain finite numeric values with names");
                }
            }
        }
        elementsById = Map.copyOf(map);
    }

    private IllegalArgumentException invalid(String reason) {
        return new IllegalArgumentException("Invalid UI layout '" + id + "': " + reason);
    }

    public String id() {
        return id;
    }

    public int designWidth() {
        return designWidth;
    }

    public int designHeight() {
        return designHeight;
    }

    public Map<String, Double> metrics() {
        return metrics;
    }

    public double metric(String name) {
        Double value = metrics.get(name);
        if (value == null) throw invalid("missing metric '" + name + "'");
        return value;
    }

    public int intMetric(String name) {
        return (int) Math.round(metric(name));
    }

    public int color(String elementId, int fallback) {
        String value = element(elementId).color;
        if (value == null || value.isBlank()) return fallback;
        String digits = value.startsWith("#") ? value.substring(1) : value;
        if (digits.length() == 6) digits = "FF" + digits;
        if (digits.length() != 8) {
            throw invalid("element '" + elementId + "' has invalid color '" + value + "'");
        }
        try {
            return (int) Long.parseLong(digits, 16);
        } catch (NumberFormatException exception) {
            throw invalid("element '" + elementId + "' has invalid color '" + value + "'");
        }
    }

    public Element element(String elementId) {
        Element element = elementsById.get(elementId);
        if (element == null) throw invalid("missing element '" + elementId + "'");
        return element;
    }

    public boolean hasElement(String elementId) {
        return elementsById.containsKey(elementId);
    }

    public Map<String, Element> elements() {
        return elementsById;
    }

    /** Resolves a top-level element against the current GUI size. */
    public UiRect bounds(String elementId, int screenWidth, int screenHeight) {
        Element element = element(elementId);
        UiRect screen = new UiRect(0, 0, screenWidth, screenHeight);
        UiRect parentBounds = element.parent == null
                ? screen : bounds(element.parent, screenWidth, screenHeight);
        return resolve(element, parentBounds);
    }

    /** Resolves an element with a runtime size while keeping its declared anchor. */
    public UiRect bounds(String elementId, int screenWidth, int screenHeight,
                         int width, int height) {
        Element element = element(elementId);
        UiRect screen = new UiRect(0, 0, screenWidth, screenHeight);
        UiRect parentBounds = element.parent == null
                ? screen : bounds(element.parent, screenWidth, screenHeight);
        return resolve(element, parentBounds, width, height);
    }

    /** Resolves a child element relative to its supplied parent rectangle. */
    public UiRect bounds(String elementId, UiRect parentBounds) {
        Element element = element(elementId);
        if (element.parent == null) {
            throw invalid("element '" + elementId + "' has no parent");
        }
        return resolve(element, Objects.requireNonNull(parentBounds, "parentBounds"));
    }

    /** Resolves a child with a runtime size relative to supplied parent bounds. */
    public UiRect bounds(String elementId, UiRect parentBounds, int width, int height) {
        Element element = element(elementId);
        if (element.parent == null) {
            throw invalid("element '" + elementId + "' has no parent");
        }
        return resolve(element, Objects.requireNonNull(parentBounds, "parentBounds"),
                width, height);
    }

    /** Resolves a position in a named slot grid. */
    public UiRect gridSlot(String gridId, int index) {
        return gridSlot(gridId, index, designWidth, designHeight);
    }

    /** Resolves a slot grid in screen coordinates at the requested GUI size. */
    public UiRect gridSlot(String gridId, int index, int screenWidth, int screenHeight) {
        Element grid = element(gridId);
        if (!"slot_grid".equals(grid.type)) {
            throw invalid("element '" + gridId + "' is not a slot_grid");
        }
        if (grid.columns < 1 || grid.rows < 1 || index < 0
                || index >= grid.columns * grid.rows) {
            throw invalid("slot index " + index + " is outside grid '" + gridId + "'");
        }
        UiRect bounds = bounds(gridId, screenWidth, screenHeight);
        return slotAt(bounds, grid, index);
    }

    /**
     * Resolves a slot grid in its declared parent's local coordinate system.
     * Container menus use these offsets relative to the menu's origin, while
     * screens and the visual editor resolve the same grid in screen space.
     */
    public UiRect gridSlotOffset(String gridId, int index) {
        Element grid = element(gridId);
        if (grid.parent == null) {
            throw invalid("element '" + gridId + "' has no parent for local slot coordinates");
        }
        Element parent = element(grid.parent);
        UiRect parentLocalBounds = new UiRect(0, 0,
                (int) Math.round(parent.width), (int) Math.round(parent.height));
        UiRect bounds = bounds(gridId, parentLocalBounds);
        return slotAt(bounds, grid, index);
    }

    private UiRect slotAt(UiRect bounds, Element grid, int index) {
        if (grid.columns < 1 || grid.rows < 1 || index < 0
                || index >= grid.columns * grid.rows) {
            throw invalid("slot index " + index + " is outside grid '" + grid.id + "'");
        }
        return new UiRect(bounds.x() + index % grid.columns * grid.stepX,
                bounds.y() + index / grid.columns * grid.stepY,
                bounds.width(), bounds.height());
    }

    private UiRect resolve(Element element, UiRect parentBounds) {
        return resolve(element, parentBounds,
                (int) Math.round(element.width), (int) Math.round(element.height));
    }

    private UiRect resolve(Element element, UiRect parentBounds, int resolvedWidth,
                           int resolvedHeight) {
        if (resolvedWidth < 1 || resolvedHeight < 1) {
            throw invalid("element '" + element.id + "' must have positive dimensions");
        }
        Anchor anchor = parseAnchor(element.anchor, element.id);
        int width = resolvedWidth;
        int height = resolvedHeight;
        double anchorX = switch (anchor.horizontal) {
            case LEFT -> parentBounds.x();
            case CENTER -> parentBounds.x() + parentBounds.width() / 2.0;
            case RIGHT -> parentBounds.right();
        };
        double anchorY = switch (anchor.vertical) {
            case TOP -> parentBounds.y();
            case CENTER -> parentBounds.y() + parentBounds.height() / 2.0;
            case BOTTOM -> parentBounds.bottom();
        };
        double originX = switch (anchor.horizontal) {
            case LEFT -> 0;
            case CENTER -> width / 2.0;
            case RIGHT -> width;
        };
        double originY = switch (anchor.vertical) {
            case TOP -> 0;
            case CENTER -> height / 2.0;
            case BOTTOM -> height;
        };
        // Minecraft's legacy GUI centering uses integer division, which rounds
        // toward the upper-left for odd-sized differences. Keep JSON anchors
        // on the same logical pixel the old screens used.
        return new UiRect((int) Math.floor(anchorX + element.x - originX),
                (int) Math.floor(anchorY + element.y - originY), width, height);
    }

    private static Anchor parseAnchor(String anchor, String elementId) {
        String normalized = anchor == null ? "top_left" : anchor.toLowerCase();
        return switch (normalized) {
            case "top_left" -> new Anchor(Horizontal.LEFT, Vertical.TOP);
            case "top_center" -> new Anchor(Horizontal.CENTER, Vertical.TOP);
            case "top_right" -> new Anchor(Horizontal.RIGHT, Vertical.TOP);
            case "center_left" -> new Anchor(Horizontal.LEFT, Vertical.CENTER);
            case "center" -> new Anchor(Horizontal.CENTER, Vertical.CENTER);
            case "center_right" -> new Anchor(Horizontal.RIGHT, Vertical.CENTER);
            case "bottom_left" -> new Anchor(Horizontal.LEFT, Vertical.BOTTOM);
            case "bottom_center" -> new Anchor(Horizontal.CENTER, Vertical.BOTTOM);
            case "bottom_right" -> new Anchor(Horizontal.RIGHT, Vertical.BOTTOM);
            default -> throw new IllegalArgumentException("Unknown anchor '" + anchor
                    + "' for element '" + elementId + "'");
        };
    }

    private enum Horizontal { LEFT, CENTER, RIGHT }
    private enum Vertical { TOP, CENTER, BOTTOM }
    private record Anchor(Horizontal horizontal, Vertical vertical) { }

    public record Element(String id, String type, double x, double y,
                          double width, double height, String anchor,
                          String parent, String text, String sprite, String color,
                          int columns, int rows, int stepX, int stepY) { }

    private static final class LayoutData {
        private String id;
        private int designWidth;
        private int designHeight;
        private Map<String, Double> metrics;
        private Element[] elements;
    }
}
