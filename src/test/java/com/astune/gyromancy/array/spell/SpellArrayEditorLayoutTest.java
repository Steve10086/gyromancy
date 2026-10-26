package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpellArrayEditorLayoutTest {
    @Test
    void editorLayoutProvidesEveryControlUsedByTheScreen() {
        UiLayout layout = UiLayout.load("spell_array_editor");
        assertEquals("spell_array_editor", layout.id());
        for (String key : List.of("root_minus", "root_plus", "add_rune", "add_group",
                "circle_variant", "group_selected", "dissolve_group", "move_up",
                "move_down", "remove", "rotate", "size_minus", "size_plus", "done")) {
            assertEquals("button", layout.element(key).type(), key);
        }
        for (String key : List.of("title", "root_size", "tree.title", "tree.area",
                "picker.area", "hint")) {
            assertTrue(layout.element(key).width() > 0, key);
            assertTrue(layout.element(key).height() > 0, key);
        }
        for (String metric : List.of("rowHeight", "pickerRowHeight", "indentPerDepth",
                "treeInsetX", "treeInsetY", "rowTextOffsetY", "pickerSwatchInset",
                "pickerSwatchSize", "pickerTextOffsetX")) {
            assertTrue(layout.metric(metric) > 0, metric);
        }
        assertEquals("panel", layout.element("background").type());
        assertTrue(layout.color("background", 0) != 0);
        assertEquals(new UiRect(0, 0, 320, 240),
                layout.bounds("background", 320, 240));
        UiRect tree = layout.bounds("tree.area", 320, 240);
        UiRect picker = layout.bounds("picker.area", 320, 240);
        assertEquals(tree, picker);
        assertTrue(tree.width() > 0 && tree.height() > 0);
        UiRect group = layout.bounds("group_selected", 320, 240);
        UiRect dissolve = layout.bounds("dissolve_group", 320, 240);
        assertTrue(group.bottom() <= dissolve.y(), "group and dissolve buttons overlap");
        UiRect hint = layout.bounds("hint", 320, 240);
        assertTrue(hint.x() >= 0 && hint.right() <= 320, "hint leaves the editor panel");
    }
}
