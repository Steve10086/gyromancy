package com.astune.gyromancy.element;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.ink.InkRegistry;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Fixed mana-id table. A mana id is the integer stored in a mana effect layer;
 * each id resolves to a nine-slot int row used to solve an array's elements.
 * Unknown ids fall back to {@link #FALLBACK_ID} and are reported once.
 */
public final class ManaIdTable {
    public static final int FALLBACK_ID = 0;
    /** Base mana id for Tier-2 Mana Wand (2x mana + up to 2 elemental crystals). */
    public static final int TIER2_WAND_MANA_BASE = 100;
    private static final int TIER2_ELEMENT_STRIDE = 7;

    private static final Map<Integer, int[]> ROWS = new HashMap<>();
    private static final Set<Integer> WARNED = new HashSet<>();

    static {
        // Rows follow ElementType order: wind, fire, water, earth, light, dark, space, time, mana.
        register(FALLBACK_ID, 1, 1, 1, 1, 1, 1, 1, 1, 1);
        register(InkRegistry.MANA_INK_ID, 0, 0, 0, 0, 0, 0, 0, 0, 1);
        register(InkRegistry.WATER_INK_ID, 0, 0, 1, 0, 0, 0, 0, 0, 0);
        register(InkRegistry.FIRE_INK_ID, 0, 1, 0, 0, 0, 0, 0, 0, 0);
        register(InkRegistry.EARTH_INK_ID, 0, 0, 0, 1, 0, 0, 0, 0, 0);
        register(InkRegistry.WIND_INK_ID, 1, 0, 0, 0, 0, 0, 0, 0, 0);
        register(InkRegistry.WATER_MANA_INK_ID, 0, 0, 1, 0, 0, 0, 0, 0, 1);
        register(InkRegistry.FIRE_MANA_INK_ID, 0, 1, 0, 0, 0, 0, 0, 0, 1);
        register(InkRegistry.EARTH_MANA_INK_ID, 0, 0, 0, 1, 0, 0, 0, 0, 1);
        register(InkRegistry.WIND_MANA_INK_ID, 1, 0, 0, 0, 0, 0, 0, 0, 1);
        register(InkRegistry.LIGHT_MANA_INK_ID, 0, 0, 0, 0, 1, 0, 0, 0, 1);
        register(InkRegistry.DARK_MANA_INK_ID, 0, 0, 0, 0, 0, 1, 0, 0, 1);
        register(InkRegistry.LIGHT_INK_ID, 0, 0, 0, 0, 1, 0, 0, 0, 0);
        register(InkRegistry.CREATIVE_MANA_ID, 100, 100, 100, 100, 100, 100, 100, 100, 100);
        for (int first = 0; first < TIER2_ELEMENT_STRIDE; first++) {
            for (int second = 0; second < TIER2_ELEMENT_STRIDE; second++) {
                int[] row = new int[ElementType.COUNT];
                row[ElementType.MANA.ordinal()] = 2;
                if (first > 0) row[first - 1] += 1;
                if (second > 0) row[second - 1] += 1;
                register(TIER2_WAND_MANA_BASE + first * TIER2_ELEMENT_STRIDE + second, row);
            }
        }
    }

    /** Resolves the Tier-2 Mana Wand mana id (2x mana + two optional elemental crystals). */
    public static int tier2WandManaId(ElementType first, ElementType second) {
        return TIER2_WAND_MANA_BASE
                + tier2ElementCode(first) * TIER2_ELEMENT_STRIDE
                + tier2ElementCode(second);
    }

    private static int tier2ElementCode(ElementType element) {
        if (element == null) return 0;
        return switch (element) {
            case WIND -> 1;
            case FIRE -> 2;
            case WATER -> 3;
            case EARTH -> 4;
            case LIGHT -> 5;
            case DARK -> 6;
            case SPACE, TIME, MANA -> 0;
        };
    }

    private ManaIdTable() {}

    /** Returns the fixed row for this id, or the fallback row plus a warning. */
    public static int[] rowFor(int id) {
        int[] row = ROWS.get(id);
        if (row != null) return row;
        if (WARNED.add(id)) {
            Gyromancy.LOGGER.warn("[ManaId] Unknown mana id {}; falling back to id {}",
                    id, FALLBACK_ID);
        }
        return ROWS.get(FALLBACK_ID);
    }

    /**
     * Replaces the row for an id with {@link ElementType#COUNT} values in
     * {@link ElementType} order. Mostly useful for tests and future content.
     */
    public static void register(int id, int... row) {
        if (row == null || row.length != ElementType.COUNT) {
            throw new IllegalArgumentException("A mana id row needs "
                    + ElementType.COUNT + " slots");
        }
        ROWS.put(id, row.clone());
    }

}
