package com.astune.gyromancy.array.spell;

import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpellArrayTreeEditTest {
    @Test
    void dissolvesRootGroupAndPromotesChildrenInPlace() {
        SpellArrayNodeSpec.Rune before = rune("before");
        SpellArrayNodeSpec.Rune first = rune("first");
        SpellArrayNodeSpec.Rune second = rune("second");
        SpellArrayNodeSpec.Rune after = rune("after");
        List<SpellArrayNodeSpec> roots = List.of(before,
                new SpellArrayNodeSpec.Group(List.of(first, second)), after);

        SpellArrayTreeEdit.DissolveResult result =
                SpellArrayTreeEdit.dissolveGroup(roots, List.of(1)).orElseThrow();

        assertEquals(List.of(before, first, second, after), result.roots());
        assertEquals(List.of(1), result.selection());
    }

    @Test
    void dissolvesNestedGroupAndKeepsSurroundingChildren() {
        SpellArrayNodeSpec.Rune first = rune("first");
        SpellArrayNodeSpec.Rune nestedFirst = rune("nested_first");
        SpellArrayNodeSpec.Rune nestedSecond = rune("nested_second");
        SpellArrayNodeSpec.Rune last = rune("last");
        SpellArrayNodeSpec.Group nested = new SpellArrayNodeSpec.Group(
                List.of(nestedFirst, nestedSecond));
        SpellArrayNodeSpec.Group outer = new SpellArrayNodeSpec.Group(
                List.of(first, nested, last));

        SpellArrayTreeEdit.DissolveResult result =
                SpellArrayTreeEdit.dissolveGroup(List.of(outer), List.of(0, 1)).orElseThrow();

        SpellArrayNodeSpec.Group edited = assertInstanceOf(
                SpellArrayNodeSpec.Group.class, result.roots().getFirst());
        assertEquals(List.of(first, nestedFirst, nestedSecond, last), edited.children());
        assertEquals(List.of(0, 1), result.selection());
    }

    @Test
    void dissolvingEmptyGroupRemovesIt() {
        SpellArrayNodeSpec.Rune rune = rune("rune");
        SpellArrayTreeEdit.DissolveResult result = SpellArrayTreeEdit.dissolveGroup(
                List.of(new SpellArrayNodeSpec.Group(List.of()), rune),
                List.of(0)).orElseThrow();

        assertEquals(List.of(rune), result.roots());
        assertTrue(result.selection().isEmpty());
    }

    @Test
    void groupsNonContiguousNodesInOriginalOrder() {
        SpellArrayNodeSpec.Rune first = rune("first");
        SpellArrayNodeSpec.Rune middle = rune("middle");
        SpellArrayNodeSpec.Rune last = rune("last");
        List<SpellArrayNodeSpec> roots = List.of(first, middle, last);

        SpellArrayTreeEdit.GroupNodesResult result = SpellArrayTreeEdit.groupNodes(
                roots, List.of(List.of(2), List.of(0))).orElseThrow();

        assertEquals(List.of(0), result.groupPath());
        SpellArrayNodeSpec.Group group = assertInstanceOf(
                SpellArrayNodeSpec.Group.class, result.roots().getFirst());
        assertEquals(List.of(first, last), group.children());
        assertEquals(List.of(middle), result.roots().subList(1, result.roots().size()));
    }

    @Test
    void groupsCirclesUnderANewParentCircle() {
        SpellArrayNodeSpec.Group first = new SpellArrayNodeSpec.Group(
                List.of(rune("first")));
        SpellArrayNodeSpec.Group second = new SpellArrayNodeSpec.Group(
                List.of(rune("second")));

        SpellArrayTreeEdit.GroupNodesResult result = SpellArrayTreeEdit.groupNodes(
                List.of(first, second), List.of(List.of(0), List.of(1))).orElseThrow();

        assertEquals(List.of(0), result.groupPath());
        SpellArrayNodeSpec.Group created = assertInstanceOf(
                SpellArrayNodeSpec.Group.class, result.roots().getFirst());
        assertEquals(List.of(first, second), created.children());
    }

    @Test
    void groupsNestedNodesUnderTheirExistingParent() {
        SpellArrayNodeSpec.Rune first = rune("first");
        SpellArrayNodeSpec.Rune middle = rune("middle");
        SpellArrayNodeSpec.Rune last = rune("last");
        SpellArrayNodeSpec.Group outer = new SpellArrayNodeSpec.Group(
                List.of(first, middle, last));

        SpellArrayTreeEdit.GroupNodesResult result = SpellArrayTreeEdit.groupNodes(
                List.of(outer), List.of(List.of(0, 0), List.of(0, 2))).orElseThrow();

        assertEquals(List.of(0, 0), result.groupPath());
        SpellArrayNodeSpec.Group editedOuter = assertInstanceOf(
                SpellArrayNodeSpec.Group.class, result.roots().getFirst());
        SpellArrayNodeSpec.Group created = assertInstanceOf(
                SpellArrayNodeSpec.Group.class, editedOuter.children().getFirst());
        assertEquals(List.of(first, last), created.children());
        assertEquals(List.of(middle), editedOuter.children().subList(1,
                editedOuter.children().size()));
    }

    @Test
    void rejectsInvalidGroupSelections() {
        SpellArrayNodeSpec.Rune rune = rune("rune");
        SpellArrayNodeSpec.Group nested = new SpellArrayNodeSpec.Group(List.of(rune("nested")));
        List<SpellArrayNodeSpec> roots = List.of(rune, nested);

        assertFalse(SpellArrayTreeEdit.canGroupNodes(roots, List.of(List.of(0))));
        assertFalse(SpellArrayTreeEdit.canGroupNodes(roots,
                List.of(List.of(0), List.of(0))));
        assertTrue(SpellArrayTreeEdit.canGroupNodes(roots,
                List.of(List.of(0), List.of(1))));
        assertFalse(SpellArrayTreeEdit.canGroupNodes(roots,
                List.of(List.of(0), List.of(1, 0))));

        List<SpellArrayNodeSpec> nestedRunes = List.of(
                new SpellArrayNodeSpec.Group(List.of(rune("a"), rune("b"))));
        assertTrue(SpellArrayTreeEdit.canGroupNodes(nestedRunes,
                List.of(List.of(0, 0), List.of(0, 1))));
    }

    private static SpellArrayNodeSpec.Rune rune(String name) {
        return new SpellArrayNodeSpec.Rune(
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                SpellArrayNodeSpec.Rune.DEFAULT_SIZE,
                SpellSymbolOrientation.UP);
    }
}
