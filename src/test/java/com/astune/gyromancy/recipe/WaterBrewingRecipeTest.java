package com.astune.gyromancy.recipe;

import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class WaterBrewingRecipeTest {
    @Test
    void matchesMultipleIngredientsWithBacktrackingAndStackCounts() {
        // Ingredient 0 accepts either "iron" or "gold"; Ingredient 1 requires "iron".
        List<Set<String>> required = List.of(Set.of("iron", "gold"), Set.of("iron"));
        List<String> available = List.of("iron", "gold");

        // Greedy assignment of slot 0 ("iron") to ingredient 0 would fail ingredient 1;
        // backtracking must assign slot 1 ("gold") to ingredient 0 and slot 0 ("iron") to ingredient 1.
        Optional<int[]> assignment = WaterBrewingRecipe.Matcher.assignIngredients(
                required, available, new int[]{1, 1}, Set::contains);
        assertTrue(assignment.isPresent());
        assertArrayEquals(new int[]{1, 0}, assignment.get());

        // Single stack with count 2 can satisfy two matching ingredients.
        Optional<int[]> fromSingleStack = WaterBrewingRecipe.Matcher.assignIngredients(
                List.of(Set.of("iron"), Set.of("iron")),
                List.of("iron"),
                new int[]{2},
                Set::contains);
        assertTrue(fromSingleStack.isPresent());
        assertArrayEquals(new int[]{0, 0}, fromSingleStack.get());

        // Insufficient count fails.
        Optional<int[]> insufficient = WaterBrewingRecipe.Matcher.assignIngredients(
                List.of(Set.of("iron"), Set.of("iron")),
                List.of("iron"),
                new int[]{1},
                Set::contains);
        assertTrue(insufficient.isEmpty());
    }
}
