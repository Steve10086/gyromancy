package com.astune.gyromancy.array.spell;

import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpellArrayLayoutTest {
    private static final double EPS = 1.0E-9;

    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", path);
    }

    @Test
    void deepNestingRespectsContainmentInvariants() {
        SpellArrayConfig config = new SpellArrayConfig(6.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.5, SpellSymbolOrientation.RIGHT),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("fire"), 0.5, SpellSymbolOrientation.DOWN),
                        new SpellArrayNodeSpec.Group(List.of(
                                new SpellArrayNodeSpec.Rune(id("water"), 3.0,
                                        SpellSymbolOrientation.LEFT)))))));

        verify(config);
    }

    @Test
    void tightRootStillKeepsInvariants() {
        List<SpellArrayNodeSpec> children = List.of(
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("star"), 2.0, SpellSymbolOrientation.UP),
                        new SpellArrayNodeSpec.Rune(id("fire"), 2.0, SpellSymbolOrientation.UP))),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Group(List.of(
                                new SpellArrayNodeSpec.Rune(id("water"), 1.0,
                                        SpellSymbolOrientation.DOWN))))),
                new SpellArrayNodeSpec.Group(List.of()),
                new SpellArrayNodeSpec.Rune(id("star"), 8.0, SpellSymbolOrientation.LEFT),
                new SpellArrayNodeSpec.Rune(id("fire"), 0.25, SpellSymbolOrientation.RIGHT));
        SpellArrayConfig config = new SpellArrayConfig(2.0, children);

        verify(config);
    }

    @Test
    void explicitGroupSizeIsHonoredWhenSpaceAllows() {
        SpellArrayConfig config = new SpellArrayConfig(8.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.0, SpellSymbolOrientation.UP),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("fire"), 0.5,
                                SpellSymbolOrientation.UP)), 2.0)));

        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        SpellArrayLayout.PlacedGroup child =
                (SpellArrayLayout.PlacedGroup) root.children().get(1);

        assertEquals(1.0, child.radius(), EPS);
        verify(config);
    }

    @Test
    void oversizedExplicitGroupIsShrunkButInvariantsHold() {
        SpellArrayConfig config = new SpellArrayConfig(2.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 0.5, SpellSymbolOrientation.UP),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("fire"), 0.5,
                                SpellSymbolOrientation.UP)), 8.0)));

        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        SpellArrayLayout.PlacedGroup child =
                (SpellArrayLayout.PlacedGroup) root.children().get(1);

        assertTrue(child.radius() < 4.0,
                "explicit diameter 8 must be shrunk by the parent fit");
        assertTrue(child.radius() > 0.0);
        verify(config);
    }

    @Test
    void preOrderMatchesNodeCount() {
        SpellArrayConfig config = new SpellArrayConfig(4.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.0, SpellSymbolOrientation.UP),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("fire"), 1.0, SpellSymbolOrientation.UP),
                        new SpellArrayNodeSpec.Rune(id("water"), 1.0, SpellSymbolOrientation.UP)))));

        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        List<SpellArrayLayout.PlacedNode> preOrder = SpellArrayLayout.preOrder(root);

        assertEquals(config.nodeCount() + 1, preOrder.size());
        assertTrue(preOrder.get(0) instanceof SpellArrayLayout.PlacedGroup);
    }

    private static void verify(SpellArrayConfig config) {
        SpellArrayLayout.PlacedGroup root = SpellArrayLayout.compute(config);
        assertEquals(config.rootSize() * 0.5, root.radius(), EPS);
        verifyGroup(root, 0.0, 0.0);
    }

    private static void verifyGroup(SpellArrayLayout.PlacedGroup group,
                                    double parentCenterU,
                                    double parentCenterV) {
        double centerU = parentCenterU + group.centerU();
        double centerV = parentCenterV + group.centerV();
        double minU = centerU - group.radius();
        double maxU = centerU + group.radius();
        double minV = centerV - group.radius();
        double maxV = centerV + group.radius();

        for (SpellArrayLayout.PlacedNode child : group.children()) {
            if (child instanceof SpellArrayLayout.PlacedGroup nested) {
                assertTrue(nested.radius() > 0.0,
                        "nested circle radius must stay positive under " + group.spec());
                assertTrue(nested.radius() < group.radius(),
                        "nested circle must be smaller than its parent");

                double childMinU = centerU + nested.centerU() - nested.radius();
                double childMaxU = centerU + nested.centerU() + nested.radius();
                double childMinV = centerV + nested.centerV() - nested.radius();
                double childMaxV = centerV + nested.centerV() + nested.radius();

                assertTrue(childMinU >= minU - EPS && childMaxU <= maxU + EPS,
                        "nested circle must be horizontally contained in its parent");
                assertTrue(childMinV >= minV - EPS && childMaxV <= maxV + EPS,
                        "nested circle must be vertically contained in its parent");

                verifyGroup(nested, centerU, centerV);
            } else if (child instanceof SpellArrayLayout.PlacedRune rune) {
                double runeU = centerU + rune.centerU();
                double runeV = centerV + rune.centerV();

                assertTrue(runeU >= minU - EPS && runeU <= maxU + EPS,
                        "rune center must fall inside its owning circle");
                assertTrue(runeV >= minV - EPS && runeV <= maxV + EPS,
                        "rune center must fall inside its owning circle");

                for (SpellArrayLayout.PlacedNode sibling : group.children()) {
                    if (!(sibling instanceof SpellArrayLayout.PlacedGroup other)) continue;
                    double otherMinU = centerU + other.centerU() - other.radius();
                    double otherMaxU = centerU + other.centerU() + other.radius();
                    double otherMinV = centerV + other.centerV() - other.radius();
                    double otherMaxV = centerV + other.centerV() + other.radius();
                    boolean inside = runeU > otherMinU + EPS && runeU < otherMaxU - EPS
                            && runeV > otherMinV + EPS && runeV < otherMaxV - EPS;
                    assertFalse(inside,
                            "rune center must not fall inside a non-ancestor circle");
                }
            }
        }
    }
}
