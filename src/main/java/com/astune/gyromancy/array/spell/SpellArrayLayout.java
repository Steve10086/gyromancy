package com.astune.gyromancy.array.spell;

import java.util.ArrayList;
import java.util.List;

/**
 * Pure geometry layout that maps a configured spell-array tree onto nested
 * circles in canvas coordinates.
 *
 * <p>Coordinates use the canvas surface frame: +U points right and +V points
 * up, measured in blocks relative to the root circle center. The layout is
 * constructed so the world glyph hierarchy derived from geometry matches the
 * configured tree exactly:
 * <ul>
 *     <li>every sub-circle rectangle is fully contained in its parent;</li>
 *     <li>every rune center is contained in its owning circle and in no
 *     sibling or otherwise unrelated circle;</li>
 *     <li>a child circle is always smaller than its parent.</li>
 * </ul>
 */
public final class SpellArrayLayout {
    /** Fraction of the circle radius used by the upper/lower rune bands. */
    private static final double RUNE_BAND = 0.65;
    /** Horizontal rune spread half-width as a fraction of the circle radius. */
    private static final double RUNE_SPREAD = 0.5;
    /** Maximum child-circle radius as a fraction of the parent radius. */
    private static final double CHILD_RADIUS_FRACTION = 0.30;
    /** Maximum child-row half-width as a fraction of the parent radius. */
    private static final double CHILD_ROW_HALF_FRACTION = 0.85;
    /** Gap between neighbouring child circles as a fraction of the largest diameter. */
    private static final double CHILD_GAP_FRACTION = 0.15;
    /** Smallest meaningful circle radius in blocks. */
    public static final double MIN_RADIUS = 0.05;

    private SpellArrayLayout() {}

    /** A placed node; coordinates are relative to the owning circle center. */
    public sealed interface PlacedNode {
        double centerU();

        double centerV();

        double minU();

        double maxU();

        double minV();

        double maxV();

        boolean isGroup();
    }

    public record PlacedRune(SpellArrayNodeSpec.Rune spec, double centerU, double centerV)
            implements PlacedNode {
        public double halfSize() {
            return spec.size() * 0.5;
        }

        @Override
        public double minU() {
            return centerU - halfSize();
        }

        @Override
        public double maxU() {
            return centerU + halfSize();
        }

        @Override
        public double minV() {
            return centerV - halfSize();
        }

        @Override
        public double maxV() {
            return centerV + halfSize();
        }

        @Override
        public boolean isGroup() {
            return false;
        }
    }

    public record PlacedGroup(SpellArrayNodeSpec.Group spec, double centerU, double centerV,
                              double radius, List<PlacedNode> children)
            implements PlacedNode {
        @Override
        public double minU() {
            return centerU - radius;
        }

        @Override
        public double maxU() {
            return centerU + radius;
        }

        @Override
        public double minV() {
            return centerV - radius;
        }

        @Override
        public double maxV() {
            return centerV + radius;
        }

        @Override
        public boolean isGroup() {
            return true;
        }
    }

    /** Places the configured tree under a root circle of the configured size. */
    public static PlacedGroup compute(SpellArrayConfig config) {
        SpellArrayNodeSpec.Group rootSpec = new SpellArrayNodeSpec.Group(config.children());
        return place(rootSpec, 0.0, 0.0, config.rootSize() * 0.5);
    }

    private static PlacedGroup place(SpellArrayNodeSpec.Group spec,
                                     double centerU,
                                     double centerV,
                                     double radius) {
        List<SpellArrayNodeSpec> specs = spec.children();
        int count = specs.size();
        PlacedNode[] slots = new PlacedNode[count];

        int groupCount = 0;
        int runeCount = 0;
        double maxIntrinsic = 0.0;
        double diameterSum = 0.0;
        for (SpellArrayNodeSpec child : specs) {
            if (child instanceof SpellArrayNodeSpec.Group group) {
                groupCount++;
                double intrinsic = intrinsicRadius(group);
                maxIntrinsic = Math.max(maxIntrinsic, intrinsic);
                diameterSum += intrinsic * 2.0;
            } else {
                runeCount++;
            }
        }

        double gapIntrinsic = groupCount > 1 ? CHILD_GAP_FRACTION * 2.0 * maxIntrinsic : 0.0;
        double rowHalfIntrinsic = (diameterSum + gapIntrinsic * Math.max(0, groupCount - 1)) / 2.0;
        double fit = 1.0;
        if (groupCount > 0) {
            if (rowHalfIntrinsic > 0.0) {
                fit = Math.min(fit, CHILD_ROW_HALF_FRACTION * radius / rowHalfIntrinsic);
            }
            if (maxIntrinsic > 0.0) {
                fit = Math.min(fit, CHILD_RADIUS_FRACTION * radius / maxIntrinsic);
            }
            fit = Math.max(0.0, fit);
        }

        double gap = gapIntrinsic * fit;
        double cursor = -rowHalfIntrinsic * fit;
        int topBandCount = (runeCount + 1) / 2;
        int runeIndex = 0;
        for (int index = 0; index < count; index++) {
            SpellArrayNodeSpec child = specs.get(index);
            if (child instanceof SpellArrayNodeSpec.Group group) {
                double intrinsic = intrinsicRadius(group);
                double childRadius = intrinsic * fit;
                double childU = cursor + childRadius;
                cursor += childRadius * 2.0 + gap;
                slots[index] = place(group, childU, 0.0, childRadius);
            } else {
                boolean top = runeIndex < topBandCount;
                int bandSize = top ? topBandCount : runeCount - topBandCount;
                int bandIndex = top ? runeIndex : runeIndex - topBandCount;
                double spread = bandSize <= 1 ? 0.0
                        : -RUNE_SPREAD * radius
                        + 2.0 * RUNE_SPREAD * radius * bandIndex / (bandSize - 1);
                double band = (top ? RUNE_BAND : -RUNE_BAND) * radius;
                slots[index] = new PlacedRune((SpellArrayNodeSpec.Rune) child, spread, band);
                runeIndex++;
            }
        }

        return new PlacedGroup(spec, centerU, centerV, radius, List.of(slots));
    }

    /**
     * Radius a subgroup asks for: its configured explicit size wins over the
     * radius its own content would require. The parent fit still shrinks the
     * result when the available space is smaller.
     */
    private static double intrinsicRadius(SpellArrayNodeSpec.Group group) {
        return Math.max(requiredRadius(group.children()), group.explicitRadius());
    }

    /** Radius a subgroup needs so its own content fits the layout invariants. */
    private static double requiredRadius(List<SpellArrayNodeSpec> children) {
        double need = MIN_RADIUS;
        double maxIntrinsic = 0.0;
        double diameterSum = 0.0;
        int groupCount = 0;
        for (SpellArrayNodeSpec child : children) {
            if (child instanceof SpellArrayNodeSpec.Group group) {
                double intrinsic = intrinsicRadius(group);
                groupCount++;
                maxIntrinsic = Math.max(maxIntrinsic, intrinsic);
                diameterSum += intrinsic * 2.0;
            } else if (child instanceof SpellArrayNodeSpec.Rune rune) {
                need = Math.max(need, rune.size() * 0.5);
            }
        }
        if (groupCount > 0) {
            double gap = CHILD_GAP_FRACTION * 2.0 * maxIntrinsic;
            double rowHalf = (diameterSum + gap * Math.max(0, groupCount - 1)) / 2.0;
            need = Math.max(need, rowHalf / CHILD_ROW_HALF_FRACTION);
            need = Math.max(need, maxIntrinsic / CHILD_RADIUS_FRACTION);
        }
        return need;
    }

    /** Flattens a placed tree into pre-order for deterministic glyph ordering. */
    public static void collectPreOrder(PlacedGroup group, List<PlacedNode> out) {
        out.add(group);
        for (PlacedNode child : group.children()) {
            if (child instanceof PlacedGroup nested) {
                collectPreOrder(nested, out);
            } else {
                out.add(child);
            }
        }
    }

    /** Convenience factory used by tests and callers that only need the spec list. */
    public static List<PlacedNode> preOrder(PlacedGroup root) {
        List<PlacedNode> out = new ArrayList<>();
        collectPreOrder(root, out);
        return List.copyOf(out);
    }
}
