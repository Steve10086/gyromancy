package com.astune.gyromancy.ui.layout;

import com.astune.gyromancy.client.ui.UiKey;
import com.astune.gyromancy.client.ui.UiKeyRegistry;
import com.astune.gyromancy.client.ui.CanvasLayoutGeometry;
import com.astune.gyromancy.wand.WandMenu;
import org.junit.jupiter.api.Test;

import java.io.StringReader;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class UiLayoutTest {
    private static final List<String> SCREEN_LAYOUTS = List.of(
            "wand", "canvas_editor", "rune_carving", "stamp_carving");

    @Test
    void allScreenLayoutsLoadWithUniqueElementsAndBoundButtons() {
        Map<String, List<String>> requiredKeys = Map.of(
                "canvas_editor", List.of("undo", "redo", "clear", "scale_down", "scale_up",
                        "done", "rotate_ccw", "rotate_cw", "mirror_horizontal", "mirror_vertical"),
                "rune_carving", List.of("undo", "redo", "clear", "done"),
                "stamp_carving", List.of("undo", "redo", "clear", "done"));
        for (String screenId : SCREEN_LAYOUTS) {
            UiLayout layout = UiLayout.load(screenId);
            assertEquals(screenId, layout.id());
            assertTrue(layout.elements().size() > 0, screenId);
            assertEquals(layout.elements().size(),
                    layout.elements().keySet().stream().distinct().count(), screenId);
            for (UiLayout.Element element : layout.elements().values()) {
                assertTrue(element.width() > 0, screenId + ":" + element.id());
                assertTrue(element.height() > 0, screenId + ":" + element.id());
            }
            for (String key : requiredKeys.getOrDefault(screenId, List.of())) {
                assertEquals("button", layout.element(key).type(), screenId + ":" + key);
            }
        }
        UiLayout wand = UiLayout.load("wand");
        assertEquals(new UiRect(45, 36, 73, 72),
                wand.bounds("wand.preview", 176, 227));
        assertEquals(new UiRect(WandMenu.SHARD_SLOT_X, WandMenu.SHARD_SLOT_Y,
                        WandMenu.SLOT_SIZE, WandMenu.SLOT_SIZE),
                wand.bounds("wand.shard", WandMenu.SCREEN_WIDTH, WandMenu.SCREEN_HEIGHT));
        assertEquals(new UiRect(32, 32, 18, 18),
                wand.bounds("wand.canvas.0", 176, 227));
        for (int index = 0; index < 4; index++) {
            assertEquals("label", wand.element("wand.plane." + index + ".label").type());
            assertEquals("label", wand.element("wand.plane." + index + ".offset").type());
            assertEquals("slot", wand.element("wand.canvas." + index).type());
        }
    }

    @Test
    void resolvesCenterAndParentAnchorsInLogicalGuiPixels() {
        UiLayout layout = parse("""
                {
                  "designWidth": 176,
                  "designHeight": 166,
                  "elements": [
                    {"id":"title","type":"label","x":0,"y":6,"width":120,"height":10,"anchor":"top_center"},
                    {"id":"panel","type":"panel","x":0,"y":0,"width":80,"height":40},
                    {"id":"child","type":"button","parent":"panel","x":-3,"y":-4,"width":10,"height":8,"anchor":"bottom_right"}
                  ]
                }
                """);

        assertEquals(new UiRect(28, 6, 120, 10), layout.bounds("title", 176, 166));
        assertEquals(new UiRect(167, 78, 10, 8),
                layout.bounds("child", new UiRect(100, 50, 80, 40)));
    }

    @Test
    void resolvesSlotGridPositionsFromData() {
        UiLayout layout = UiLayout.load("canvas_editor");
        UiLayout.Element mainGrid = layout.element("inventory.main");
        UiLayout.Element hotbarGrid = layout.element("inventory.hotbar");
        UiRect mainOrigin = layout.gridSlot("inventory.main", 0);
        UiRect mainOffset = layout.gridSlotOffset("inventory.main", 0);
        int hotbarX = mainOrigin.x();
        int hotbarY = mainOrigin.y() + mainGrid.rows() * mainGrid.stepY();

        assertEquals(new UiRect(72, 147, 18, 18), mainOrigin);
        assertEquals(new UiRect(232, 191, 18, 18), layout.gridSlot("inventory.main", 26));
        assertEquals(new UiRect(hotbarX + 8 * mainGrid.stepX(), hotbarY,
                        (int) hotbarGrid.width(), (int) hotbarGrid.height()),
                layout.gridSlot("inventory.hotbar", 8));
        assertEquals(new UiRect(3, -63, 18, 18), mainOffset);
        assertEquals(new UiRect(mainOffset.x(), mainOffset.y() + mainGrid.rows() * mainGrid.stepY(),
                        (int) hotbarGrid.width(), (int) hotbarGrid.height()),
                layout.gridSlotOffset("inventory.hotbar", 0));
        assertThrows(IllegalArgumentException.class,
                () -> layout.gridSlot("canvas.viewport", 0));
        assertThrows(IllegalArgumentException.class,
                () -> layout.gridSlot("inventory.hotbar", 9));
    }

    @Test
    void gameGeometryPreservesLegacyScreenPlacementAtDesignAndRuntimeSizes() {
        UiLayout canvas = UiLayout.load("canvas_editor");
        CanvasLayoutGeometry canvasDefault = CanvasLayoutGeometry.resolve(
                canvas, 320, 240, 1, 1, false);
        assertEquals(new UiRect(50, 24, 128, 145), canvasDefault.viewport());
        assertEquals(new UiRect(50, 32, 128, 128), canvasDefault.canvas());
        assertEquals(new UiRect(186, 32, 84, 138), canvasDefault.toolbar());
        assertEquals(new UiRect(69, 210, 182, 22), canvasDefault.inventoryFrame());
        assertEquals(new UiRect(69, 210, 182, 22), canvasDefault.inventorySlotOrigin());
        assertEquals(new UiRect(251, 218, 6, 6), canvasDefault.inventoryToggle());
        UiRect inventoryMain = canvas.bounds("inventory.main", 320, 240);
        UiLayout.Element inventoryMainGrid = canvas.element("inventory.main");
        UiLayout.Element inventoryHotbarGrid = canvas.element("inventory.hotbar");
        assertEquals(new UiRect(72, 147, 18, 18), inventoryMain);
        assertEquals(new UiRect(inventoryMain.x(),
                        inventoryMain.y() + inventoryMainGrid.rows() * inventoryMainGrid.stepY(),
                        (int) inventoryHotbarGrid.width(), (int) inventoryHotbarGrid.height()),
                canvas.bounds("inventory.hotbar", 320, 240));
        CanvasLayoutGeometry canvasExpanded = CanvasLayoutGeometry.resolve(
                canvas, 320, 240, 1, 1, true);
        assertEquals(new UiRect(69, 144, 182, 88), canvasExpanded.inventoryFrame());
        assertEquals(new UiRect(69, 210, 182, 22), canvasExpanded.inventorySlotOrigin());
        assertEquals(new UiRect(251, 185, 6, 6), canvasExpanded.inventoryToggle());
        CanvasLayoutGeometry canvasWide = CanvasLayoutGeometry.resolve(
                canvas, 427, 240, 1, 1, false);
        assertEquals(new UiRect(82, 24, 171, 145), canvasWide.viewport());
        assertEquals(new UiRect(95, 24, 145, 145), canvasWide.canvas());
        assertEquals(new UiRect(261, 24, 84, 138), canvasWide.toolbar());

        UiLayout rune = UiLayout.load("rune_carving");
        CanvasLayoutGeometry runeDefault = CanvasLayoutGeometry.resolve(
                rune, 320, 240, 1, 1, false);
        assertEquals(new UiRect(42, 24, 128, 145), runeDefault.viewport());
        assertEquals(new UiRect(42, 32, 128, 128), runeDefault.canvas());
        assertEquals(new UiRect(178, 32, 100, 123), runeDefault.toolbar());
        assertEquals(new UiRect(251, 218, 6, 6), runeDefault.inventoryToggle());

        UiLayout stamp = UiLayout.load("stamp_carving");
        CanvasLayoutGeometry stampDefault = CanvasLayoutGeometry.resolve(
                stamp, 320, 240, 1, 1, false);
        UiRect stampToolbar = stamp.bounds("toolbar", stampDefault.viewport());
        assertEquals(new UiRect(12, 36, 204, 162), stampDefault.viewport());
        assertEquals(new UiRect(33, 36, 162, 162), stampDefault.canvas());
        assertEquals(new UiRect(stampToolbar.x(), stampDefault.canvas().y(),
                stampToolbar.width(), stampToolbar.height()), stampDefault.toolbar());
        CanvasLayoutGeometry stampWide = CanvasLayoutGeometry.resolve(
                stamp, 427, 240, 1, 1, false);
        UiRect stampWideToolbar = stamp.bounds("toolbar", stampWide.viewport());
        assertEquals(new UiRect(12, 36, 311, 162), stampWide.viewport());
        assertEquals(new UiRect(86, 36, 162, 162), stampWide.canvas());
        assertEquals(new UiRect(stampWideToolbar.x(), stampWide.canvas().y(),
                stampWideToolbar.width(), stampWideToolbar.height()), stampWide.toolbar());
    }

    @Test
    void validatesDuplicateIdsAndMissingParentsWhileParsing() {
        String duplicate = """
                {"designWidth":10,"designHeight":10,"elements":[
                  {"id":"same","type":"button","width":1,"height":1},
                  {"id":"same","type":"button","width":1,"height":1}]}
                """;
        String missingParent = """
                {"designWidth":10,"designHeight":10,"elements":[
                  {"id":"child","type":"button","parent":"absent","width":1,"height":1}]}
                """;
        String parentCycle = """
                {"designWidth":10,"designHeight":10,"elements":[
                  {"id":"first","type":"group","parent":"second","width":1,"height":1},
                  {"id":"second","type":"group","parent":"first","width":1,"height":1}]}
                """;

        IllegalArgumentException duplicateError = assertThrows(IllegalArgumentException.class,
                () -> UiLayout.parse("broken", new StringReader(duplicate)));
        assertTrue(duplicateError.getMessage().contains("broken"));
        assertTrue(duplicateError.getMessage().contains("same"));
        assertThrows(IllegalArgumentException.class,
                () -> UiLayout.parse("broken", new StringReader(missingParent)));
        IllegalArgumentException cycleError = assertThrows(IllegalArgumentException.class,
                () -> UiLayout.parse("broken", new StringReader(parentCycle)));
        assertTrue(cycleError.getMessage().contains("cycle"));
    }

    @Test
    void typedKeysResolveAndReportMissingOrMismatchedControls() {
        UiLayout layout = UiLayout.load("canvas_editor");
        UiKeyRegistry registry = new UiKeyRegistry(layout);
        UiKey<String> undo = new UiKey<>("undo", String.class, "button");
        assertEquals("command", registry.register(undo, "command"));
        assertEquals("command", registry.require(undo));
        assertThrows(IllegalStateException.class,
                () -> registry.require(new UiKey<>("redo", String.class, "button")));
        assertThrows(IllegalStateException.class,
                () -> registry.register(new UiKey<>("undo", String.class, "label"), "bad"));
        assertThrows(IllegalArgumentException.class,
                () -> registry.require(new UiKey<>("missing", String.class, "button")));
        assertThrows(IllegalStateException.class, () -> registerWrongRuntimeType(registry));
    }

    @Test
    void reportsMissingElementsAndInvalidAnchorsWithScreenAndElementId() {
        UiLayout layout = UiLayout.load("wand");
        IllegalArgumentException missing = assertThrows(IllegalArgumentException.class,
                () -> layout.element("wand.absent"));
        assertTrue(missing.getMessage().contains("wand"));
        assertTrue(missing.getMessage().contains("wand.absent"));

        String invalidAnchor = """
                {"designWidth":10,"designHeight":10,"elements":[
                  {"id":"control","type":"button","width":1,"height":1,"anchor":"middle"}]}
                """;
        IllegalArgumentException anchorError = assertThrows(IllegalArgumentException.class,
                () -> UiLayout.parse("test_screen", new StringReader(invalidAnchor)));
        assertTrue(anchorError.getMessage().contains("test_screen"));
        assertTrue(anchorError.getMessage().contains("control"));
    }

    @SuppressWarnings({"rawtypes", "unchecked"})
    private static void registerWrongRuntimeType(UiKeyRegistry registry) {
        UiKey rawKey = new UiKey("redo", Integer.class, "button");
        registry.register(rawKey, "not an integer");
    }

    private static UiLayout parse(String json) {
        return UiLayout.parse("test", new StringReader(json));
    }
}
